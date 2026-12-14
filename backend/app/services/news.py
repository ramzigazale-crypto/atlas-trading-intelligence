"""News & macro (Phase 3): free public RSS only, no API key, no fakes.

Sources: official public RSS feeds by default (Federal Reserve, SEC,
BLS). These defaults are documented as *unverified-offline*: the code
was written and tested against synthetic RSS fixtures with a mock
transport, never against the live feeds. Every feed is fetched with a
timeout, cached per-feed (default 45 min), and failures are labelled
(unavailable / stale) — headlines are never fabricated. Override with
NEWS_FEEDS (comma-separated ``Name|https://…`` or bare URLs), or set
NEWS_FEEDS=off to disable. News fetching costs **0 Twelve Data
credits** (it is not the market-data provider).

Economic calendar: no reliable free calendar source is bundled, so
events are honestly ``unavailable`` with an explanation, unless the
operator configures manual events via ATLAS_MANUAL_EVENTS_JSON (a JSON
list of {title, starts_at, assets, source}); those are labelled
manual/configured. Earnings / central-bank items appear only when
they arrive in fetched feed content.

Classification heuristic (documented, deliberately simple):
- confirmed: item from an official source (federalreserve.gov,
  sec.gov, bls.gov, treasury.gov, ecb.europa.eu,
  bankofengland.co.uk, or a feed name containing "Federal Reserve" /
  "SEC" / "BLS" / "Treasury" / "ECB" / "Bank of England").
- speculation: title/summary contains rumour/opinion keywords
  (rumour/rumor, reportedly, speculation, unconfirmed, sources say,
  analysts say/expect, forecast, could, may, might).
- unverified: everything else (default; never upgraded silently).

Affected assets: keyword mapping to the 12-asset universe plus macro
tags (fed/rates/inflation/jobs/gdp/tariff…). Relevance 0-100 =
direct-asset 40 + macro tag 30 + high-impact keyword 20 + official
source 10 (capped). High-impact = high-impact keyword (FOMC, rate
decision, CPI, payrolls, GDP, tariff, enforcement/charges, earnings…)
with relevance >= 50.

Decision gating: a high-impact item published within the gate window
(default 2h) that directly names the asset or carries a macro tag
adds a NEWS_RISK_HIGH WAIT gate + ``news_risk`` block to the decision
report and a flag on scanner opportunities. News never tilts
direction and never changes the evidence score.
"""

from __future__ import annotations

import asyncio
import json
import re
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from urllib.parse import urlparse

import httpx

from app.core.universe import ASSETS

DEFAULT_FEEDS = [
    ("Federal Reserve",
     "https://www.federalreserve.gov/feeds/press_all.xml"),
    ("SEC Press Releases",
     "https://www.sec.gov/news/pressreleases.rss"),
    ("BLS Latest Releases",
     "https://www.bls.gov/feed/bls_latest.rss"),
]

OFFICIAL_DOMAINS = (
    "federalreserve.gov", "sec.gov", "bls.gov", "treasury.gov",
    "ecb.europa.eu", "bankofengland.co.uk",
)
OFFICIAL_NAME_HINTS = (
    "federal reserve", "sec", "bls", "treasury", "ecb",
    "bank of england", "bureau of labor",
)

ASSET_KEYWORDS: dict[str, tuple[str, ...]] = {
    "BTC": ("bitcoin", "btc"),
    "ETH": ("ethereum", "ether", "eth"),
    "SOL": ("solana", "sol"),
    "XRP": ("xrp", "ripple"),
    "AAPL": ("apple", "aapl", "iphone"),
    "NVDA": ("nvidia", "nvda"),
    "TSLA": ("tesla", "tsla"),
    "MSFT": ("microsoft", "msft"),
    "AMZN": ("amazon", "amzn"),
    "META": ("meta platforms", "facebook", "meta"),
    "QQQ": ("qqq", "nasdaq-100", "nasdaq 100"),
    "GOOGL": ("alphabet", "google", "googl", "goog"),
}

MACRO_KEYWORDS: dict[str, tuple[str, ...]] = {
    "central_bank": ("federal reserve", "fomc", "ecb",
                     "bank of england", "central bank"),
    "rates": ("interest rate", "rate decision", "rate hike",
              "rate cut", "monetary policy"),
    "inflation": ("inflation", "cpi", "ppi", "consumer price",
                  "producer price", "pce"),
    "jobs": ("payroll", "jobs report", "unemployment",
             "jobless claims", "employment situation"),
    "growth": ("gdp", "gross domestic product", "recession"),
    "trade_policy": ("tariff", "trade war", "export control",
                     "sanctions"),
    "regulation": ("sec charges", "enforcement", "regulation",
                   "antitrust"),
    "crypto_market": ("cryptocurrency", "crypto market",
                      "digital asset", "stablecoin"),
    "equities_market": ("stock market", "s&p 500", "dow jones",
                        "nasdaq composite", "wall street"),
}

HIGH_IMPACT_KEYWORDS = (
    "fomc", "rate decision", "interest rate decision", "cpi",
    "consumer price index", "payroll", "jobs report",
    "employment situation", "gdp", "tariff", "charges",
    "enforcement action", "earnings", "guidance", "bankruptcy",
    "halt", "emergency",
)

SPECULATION_KEYWORDS = (
    "rumour", "rumor", "reportedly", "speculation", "speculative",
    "unconfirmed", "sources say", "analysts say", "analysts expect",
    "forecast", "could ", " may ", " might ",
)

GATE_CODE = "NEWS_RISK_HIGH"


def parse_feed_config(raw: str) -> list[tuple[str, str]] | None:
    """NEWS_FEEDS parsing. None = use defaults; [] = disabled."""
    raw = (raw or "").strip()
    if not raw:
        return None
    if raw.lower() in ("off", "none", "disabled"):
        return []
    feeds = []
    for entry in raw.split(","):
        entry = entry.strip()
        if not entry:
            continue
        if "|" in entry:
            name, url = entry.split("|", 1)
            feeds.append((name.strip() or url.strip(), url.strip()))
        else:
            feeds.append((urlparse(entry).netloc or entry, entry))
    return feeds


def _local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1].lower()


def _child_text(element, names: tuple[str, ...]) -> str | None:
    for child in element:
        if _local(child.tag) in names:
            text = (child.text or "").strip()
            if text:
                return text
            href = child.attrib.get("href")
            if href:
                return href.strip()
    return None


def _parse_date(raw: str | None) -> datetime | None:
    if not raw:
        return None
    raw = raw.strip()
    try:
        parsed = parsedate_to_datetime(raw)
        if parsed is not None:
            return (parsed if parsed.tzinfo
                    else parsed.replace(tzinfo=timezone.utc))
    except (TypeError, ValueError):
        pass
    try:
        parsed = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        return (parsed if parsed.tzinfo
                else parsed.replace(tzinfo=timezone.utc))
    except ValueError:
        return None


def parse_feed_xml(xml_text: str, source_name: str,
                   source_url: str) -> list[dict]:
    """Parse RSS 2.0 or Atom into raw items. Raises ValueError on
    malformed XML so the caller can label the feed unavailable."""
    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError as exc:
        raise ValueError(f"malformed feed XML: {exc}") from exc
    items = []
    for element in root.iter():
        if _local(element.tag) not in ("item", "entry"):
            continue
        title = _child_text(element, ("title",))
        if not title:
            continue
        link = _child_text(element, ("link", "guid", "id"))
        published = _parse_date(_child_text(
            element, ("pubdate", "published", "updated", "date")))
        summary = _child_text(element, ("description", "summary",
                                        "content"))
        if summary:
            summary = re.sub(r"<[^>]+>", " ", summary)
            summary = re.sub(r"\s+", " ", summary).strip()[:500]
        items.append({
            "title": re.sub(r"\s+", " ", title).strip(),
            "url": link,
            "published_at": published,
            "summary": summary,
            "source": source_name,
            "source_url": source_url,
        })
    return items


def _contains(text: str, keyword: str) -> bool:
    # Phrases match as substrings; single words match on word
    # boundaries (optional plural s) so e.g. "ether" does not fire
    # inside "whether" and "meta" does not fire inside "metadata".
    if " " in keyword:
        return keyword in text
    return re.search(rf"\b{re.escape(keyword)}s?\b", text) is not None


def is_official(source_name: str, source_url: str) -> bool:
    domain = urlparse(source_url or "").netloc.lower()
    if any(domain == d or domain.endswith("." + d)
           for d in OFFICIAL_DOMAINS):
        return True
    name = (source_name or "").lower()
    return any(_contains(name, hint) for hint in OFFICIAL_NAME_HINTS)


def classify_item(item: dict) -> dict:
    """Add affected assets, macro tags, classification, relevance,
    high-impact flag. Pure function (unit-tested on fixtures)."""
    text = f"{item.get('title', '')} {item.get('summary') or ''}".lower()
    affected = [symbol for symbol, keywords in ASSET_KEYWORDS.items()
                if any(_contains(text, kw) for kw in keywords)]
    macro_tags = [tag for tag, keywords in MACRO_KEYWORDS.items()
                  if any(_contains(text, kw) for kw in keywords)]
    official = is_official(item.get("source", ""),
                           item.get("source_url", ""))
    if official:
        classification = "confirmed"
        class_reason = "official source"
    elif any(kw in f" {text} " for kw in SPECULATION_KEYWORDS):
        classification = "speculation"
        class_reason = "rumour/opinion keywords present"
    else:
        classification = "unverified"
        class_reason = "no official source; not confirmed"
    high_impact_keyword = any(_contains(text, kw)
                              for kw in HIGH_IMPACT_KEYWORDS)
    relevance = min(100,
                    (40 if affected else 0)
                    + (30 if macro_tags else 0)
                    + (20 if high_impact_keyword else 0)
                    + (10 if official else 0))
    return {
        **item,
        "affected_assets": affected,
        "macro_tags": macro_tags,
        "classification": classification,
        "classification_reason": class_reason,
        "relevance_score": relevance,
        "high_impact": bool(high_impact_keyword and relevance >= 50),
    }


def news_risk_for(symbol: str, items: list[dict], now: datetime,
                  gate_window_hours: float = 2.0) -> dict:
    """Gate assessment for one asset from classified items."""
    symbol = symbol.upper()
    hits = []
    for item in items:
        if not item.get("high_impact"):
            continue
        published = item.get("published_at")
        if published is None:
            continue
        age_hours = (now - published).total_seconds() / 3600.0
        if age_hours < -0.25 or age_hours > gate_window_hours:
            continue
        if symbol in item.get("affected_assets", []) \
                or item.get("macro_tags"):
            hits.append({
                "title": item["title"],
                "source": item["source"],
                "published_at": published,
                "classification": item["classification"],
                "affected_assets": item["affected_assets"],
                "macro_tags": item["macro_tags"],
                "age_hours": round(max(0.0, age_hours), 2),
            })
    return {
        "level": "high" if hits else "none",
        "gate_window_hours": gate_window_hours,
        "items": hits,
        "note": (
            f"{len(hits)} high-impact item(s) within "
            f"{gate_window_hours}h affecting {symbol} (direct or "
            "macro): WAIT gate applies; direction/evidence unchanged."
            if hits else
            "No high-impact news within the gate window for this asset."),
    }


def apply_news_gate(decision: dict, risk: dict) -> dict:
    """Attach news_risk to a decision report; force WAIT when high.
    Never tilts direction or evidence score."""
    decision["news_risk"] = risk
    if risk.get("level") != "high":
        return decision
    detail = risk["note"] + " Headlines: " + "; ".join(
        f"[{h['source']}] {h['title']}" for h in risk["items"][:3])
    if not any(g["code"] == GATE_CODE
               for g in decision.get("wait_gates", [])):
        decision.setdefault("wait_gates", []).append(
            {"code": GATE_CODE, "detail": detail})
    decision["decision"] = "WAIT"
    codes = [g["code"] for g in decision["wait_gates"]]
    decision["reason_codes"] = codes
    decision["explanation"] = (
        f"WAIT: {decision.get('directional_bias')} bias, setup "
        f"{decision.get('setup_type')}, regime "
        f"{decision.get('market_regime')}, evidence score "
        f"{decision.get('evidence_score')}/100. WAIT gates: "
        + "; ".join(codes) + ".")
    checklist = decision.get("confirmation_checklist", [])
    if not any(c.get("key") == "news_clear" for c in checklist):
        checklist.append({
            "key": "news_clear",
            "label": "No high-impact news in gate window",
            "met": False,
            "detail": detail,
        })
        decision["confirmation_requirements"] = [
            c["label"] for c in checklist if not c["met"]]
    return decision


def manual_events(raw_json: str) -> dict:
    """Configured calendar events; honest unavailable otherwise."""
    raw = (raw_json or "").strip()
    if not raw:
        return {
            "status": "unavailable",
            "items": [],
            "note": ("No reliable free economic-calendar source is "
                     "bundled, so no events are shown rather than "
                     "fabricated. Configure ATLAS_MANUAL_EVENTS_JSON "
                     "to list manually verified events."),
        }
    try:
        parsed = json.loads(raw)
        if not isinstance(parsed, list):
            raise ValueError("expected a JSON list")
        items = []
        for entry in parsed:
            starts = _parse_date(str(entry.get("starts_at", "")))
            if not entry.get("title") or starts is None:
                continue
            assets = [str(a).upper() for a in entry.get("assets", [])
                      if str(a).upper()
                      in {s for s, _, _ in ASSETS}]
            items.append({
                "title": str(entry["title"]),
                "starts_at": starts,
                "affected_assets": assets,
                "source": str(entry.get("source", "manual")),
                "classification": "manual",
            })
        items.sort(key=lambda e: e["starts_at"])
        return {
            "status": "manual",
            "items": items,
            "note": ("Manually configured events "
                     "(ATLAS_MANUAL_EVENTS_JSON); verify against the "
                     "official source before acting."),
        }
    except (ValueError, AttributeError) as exc:
        return {
            "status": "unavailable",
            "items": [],
            "note": f"ATLAS_MANUAL_EVENTS_JSON could not be parsed "
                    f"({exc}); no events shown.",
        }


class NewsService:
    """Per-feed cached RSS fetcher. Transport/clock injectable so
    tests never touch the network."""

    def __init__(self, feeds: list[tuple[str, str]] | None = None,
                 ttl_seconds: int = 2700, timeout_seconds: float = 6.0,
                 gate_window_hours: float = 2.0,
                 manual_events_json: str = "",
                 transport: httpx.AsyncBaseTransport | None = None,
                 clock=None):
        self.feeds = DEFAULT_FEEDS if feeds is None else feeds
        self.ttl_seconds = ttl_seconds
        self.timeout_seconds = timeout_seconds
        self.gate_window_hours = gate_window_hours
        self.manual_events_json = manual_events_json
        self._transport = transport
        self._clock = clock or (lambda: datetime.now(timezone.utc))
        # url -> {items, fetched_at (epoch), status, error}
        self._cache: dict[str, dict] = {}
        self._client: httpx.AsyncClient | None = None

    def _get_client(self) -> httpx.AsyncClient:
        if self._client is None or self._client.is_closed:
            self._client = httpx.AsyncClient(
                timeout=self.timeout_seconds,
                transport=self._transport,
                follow_redirects=True,
                headers={"User-Agent": "ATLAS-Trading-Intelligence/0.5 "
                                       "(personal research; RSS reader)"},
            )
        return self._client

    async def aclose(self) -> None:
        if self._client is not None and not self._client.is_closed:
            await self._client.aclose()
        self._client = None

    async def _fetch_feed(self, name: str, url: str,
                          refresh: bool) -> dict:
        now_epoch = self._clock().timestamp()
        cached = self._cache.get(url)
        if cached and not refresh \
                and now_epoch - cached["fetched_at"] < self.ttl_seconds:
            return {**cached, "cache_hit": True}
        try:
            response = await self._get_client().get(url)
            if response.status_code != 200:
                raise ValueError(f"HTTP {response.status_code}")
            raw_items = parse_feed_xml(response.text, name, url)
            items = [classify_item(item) for item in raw_items]
            entry = {
                "name": name, "url": url, "items": items,
                "fetched_at": now_epoch, "status": "ok", "error": None,
                "cache_hit": False,
            }
        except Exception as exc:  # feed down: labelled, never fabricated
            if cached and cached.get("items"):
                entry = {**cached, "status": "stale",
                         "error": f"{type(exc).__name__}: {exc}",
                         "cache_hit": True}
            else:
                entry = {
                    "name": name, "url": url, "items": [],
                    "fetched_at": now_epoch, "status": "unavailable",
                    "error": f"{type(exc).__name__}: {exc}",
                    "cache_hit": False,
                }
        self._cache[url] = entry
        return entry

    def _payload(self, feed_entries: list[dict], fetched: bool) -> dict:
        now = self._clock()
        items = []
        for entry in feed_entries:
            items.extend(entry["items"])
        # Dedupe identical title+source, newest first (undated last).
        seen, unique = set(), []
        for item in items:
            key = (item["source"], item["title"])
            if key not in seen:
                seen.add(key)
                unique.append(item)
        unique.sort(
            key=lambda i: (i["published_at"] is not None,
                           i["published_at"] or now),
            reverse=True)
        feeds_status = []
        for entry in feed_entries:
            age = max(0.0, now.timestamp() - entry["fetched_at"])
            feeds_status.append({
                "name": entry["name"], "url": entry["url"],
                "status": entry["status"], "error": entry["error"],
                "item_count": len(entry["items"]),
                "fetched_at": datetime.fromtimestamp(
                    entry["fetched_at"], tz=timezone.utc),
                "age_seconds": round(age, 1),
                "cache_hit": entry.get("cache_hit", False),
                "stale": entry["status"] == "stale"
                or age > self.ttl_seconds,
            })
        if not self.feeds:
            status = "disabled"
            note = ("News fetching disabled (NEWS_FEEDS=off or no feeds "
                    "configured); no headlines are shown.")
        elif not fetched and not feed_entries:
            status = "not_fetched"
            note = ("News not fetched yet this session; open News & "
                    "Events or GET /api/v1/news to load free RSS feeds "
                    "(0 provider credits).")
        elif unique:
            status = "ok"
            note = ("Free public RSS; classification is a documented "
                    "heuristic (official=confirmed, rumour keywords="
                    "speculation, else unverified).")
        else:
            status = "unavailable"
            note = ("All configured feeds failed or returned no items; "
                    "nothing is fabricated. Check feed status below.")
        return {
            "generated_at": now,
            "status": status,
            "note": note,
            "items": unique[:50],
            "feeds": feeds_status,
            "events": manual_events(self.manual_events_json),
            "credits_spent": 0,
            "credits_note": "RSS fetching costs 0 Twelve Data credits.",
            "gate_window_hours": self.gate_window_hours,
            "cache_ttl_seconds": self.ttl_seconds,
        }

    async def get_news(self, refresh: bool = False) -> dict:
        if not self.feeds:
            return self._payload([], fetched=True)
        entries = await asyncio.gather(*(
            self._fetch_feed(name, url, refresh)
            for name, url in self.feeds))
        return self._payload(list(entries), fetched=True)

    def cached_news(self) -> dict:
        """Sync cache-only view (0 network): for overview/scanner
        flags. Explicit not_fetched state before the first fetch."""
        entries = [self._cache[url] for _, url in self.feeds
                   if url in self._cache]
        return self._payload(entries, fetched=bool(entries))

    def cached_items(self) -> list[dict]:
        items = []
        for entry in self._cache.values():
            items.extend(entry["items"])
        return items
