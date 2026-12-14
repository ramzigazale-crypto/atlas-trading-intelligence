"""Market data service: ALL provider access goes through cache + quota.

Freshness is judged against the expected latest candle for the interval
and asset class (crypto trades 24/7; US stocks have sessions), never by a
fixed seconds-from-open threshold. Cached data is labelled with its age
and is never presented as live.
"""

from __future__ import annotations

import time
from datetime import datetime, timedelta, timezone

from app.core.cache import OUTPUTSIZE_BUCKETS, MarketCache, outputsize_bucket
from app.core.config import settings
from app.core.quota import PRIORITY_INTERACTIVE, QuotaManager
from app.db import AtlasDB
from app.providers.twelve_data import ProviderNotConfigured, TwelveDataProvider
from app.services.analysis import build_multi_timeframe, public_timeframe_summary
from app.services.decision import build_decision
from app.services.history import HistoryService
from app.services.news import NewsService, apply_news_gate, news_risk_for, parse_feed_config
from app.services.scanner import ScannerService
from app.services.structure import public_detections
from app.services.tracker import DecisionTracker

INTERVAL_MAP = {
    "1m": "1min", "5m": "5min", "15m": "15min", "30m": "30min",
    "1h": "1h", "4h": "4h", "1D": "1day",
}
INTERVAL_SECONDS = {
    "1m": 60, "5m": 300, "15m": 900, "30m": 1800,
    "1h": 3600, "4h": 14400, "1D": 86400,
}

try:
    from zoneinfo import ZoneInfo

    _ET = ZoneInfo("America/New_York")
except Exception:  # pragma: no cover - tzdata missing; EST approximation
    from datetime import tzinfo

    class _FixedET(tzinfo):
        def utcoffset(self, dt):
            return timedelta(hours=-5)

        def tzname(self, dt):
            return "EST"

        def dst(self, dt):
            return timedelta(0)

    _ET = _FixedET()


def provider_symbol(symbol: str, asset_class: str) -> str:
    symbol = symbol.upper().strip()
    if asset_class == "crypto" and "/" not in symbol:
        return f"{symbol}/USD"
    return symbol


# ---------------------------------------------------------------------------
# Session / freshness logic
# ---------------------------------------------------------------------------

def _previous_weekday(day):
    day = day - timedelta(days=1)
    while day.weekday() >= 5:
        day = day - timedelta(days=1)
    return day


def stock_session(now: datetime) -> tuple[datetime, datetime, bool]:
    """(session_open_utc, session_close_utc, market_open_now) for the most
    recent US equity session relative to `now`. Holidays are not modelled:
    on a holiday the expected candle will be ahead of reality and data is
    honestly labelled delayed/stale rather than live."""
    now_et = now.astimezone(_ET)
    today = now_et.date()
    open_today = datetime(today.year, today.month, today.day, 9, 30, tzinfo=_ET)
    if today.weekday() < 5 and now_et >= open_today:
        session_day = today
    elif today.weekday() < 5:
        session_day = _previous_weekday(today)
    else:
        session_day = _previous_weekday(today + timedelta(days=1))
    session_open = datetime(session_day.year, session_day.month, session_day.day, 9, 30, tzinfo=_ET)
    session_close = datetime(session_day.year, session_day.month, session_day.day, 16, 0, tzinfo=_ET)
    is_open = session_open <= now_et < session_close
    return (session_open.astimezone(timezone.utc),
            session_close.astimezone(timezone.utc), is_open)


def expected_latest_candle_open(now: datetime, interval: str, asset_class: str) -> tuple[datetime, bool]:
    """(expected open time of the newest candle, market_open_now)."""
    step = INTERVAL_SECONDS[interval]
    if asset_class == "crypto":
        epoch = int(now.timestamp())
        return datetime.fromtimestamp(epoch - (epoch % step), tz=timezone.utc), True

    session_open, session_close, is_open = stock_session(now)
    if interval == "1D":
        day = session_open.astimezone(_ET).date()
        return datetime(day.year, day.month, day.day, tzinfo=timezone.utc), is_open
    if is_open:
        elapsed = (now - session_open).total_seconds()
        offset = int(elapsed // step) * step
        expected = session_open + timedelta(seconds=offset)
        last_open = session_close - timedelta(seconds=step)
        return min(expected, last_open), True
    # Market closed: newest candle is the last one of the last session.
    return session_close - timedelta(seconds=step), False


def classify_candle_freshness(candles: list[dict], interval: str, asset_class: str,
                              now: datetime) -> dict:
    if not candles:
        return {"data_status": "unavailable", "data_age_seconds": None,
                "expected_latest_candle_at": None,
                "freshness_note": "No candles returned by provider."}
    latest_open = candles[-1]["datetime"]
    expected, market_open = expected_latest_candle_open(now, interval, asset_class)
    step = INTERVAL_SECONDS[interval]
    lag = (expected - latest_open).total_seconds()
    age = max(0.0, (now - latest_open).total_seconds())

    if lag <= step * 0.5:
        status = "live"
    elif lag <= step * 1.5:
        status = "delayed"
    else:
        status = "stale"

    # Daily stock candle for today may not be published yet intraday;
    # yesterday's daily is delayed, not stale.
    if interval == "1D" and asset_class == "stock" and status == "stale":
        prev_day = _previous_weekday(expected.date())
        if latest_open.date() >= prev_day:
            status = "delayed"

    note = None
    if asset_class == "stock" and not market_open and status == "live":
        status = "delayed"
        note = "Market closed — showing latest available session data."
    elif status == "delayed":
        note = "Latest candle is behind the expected interval close."
    elif status == "stale":
        note = "Latest candle is well behind the expected interval close."
    return {"data_status": status, "data_age_seconds": age,
            "expected_latest_candle_at": expected, "freshness_note": note}


def classify_quote_freshness(timestamp: datetime, asset_class: str, now: datetime) -> dict:
    age = max(0.0, (now - timestamp).total_seconds())
    if age <= settings.market_data_max_age_seconds:
        status, note = "live", None
    elif age <= 3600:
        status, note = "delayed", "Quote is older than the live threshold."
    else:
        status, note = "stale", "Quote is over an hour old."
    if asset_class == "stock":
        _, session_close, is_open = stock_session(now)
        if not is_open and timestamp >= session_close - timedelta(hours=1) and status == "stale":
            status = "delayed"
            note = "Market closed — last session quote."
        elif not is_open and status == "live":
            status = "delayed"
            note = "Market closed — latest available quote."
    return {"data_status": status, "data_age_seconds": age,
            "expected_latest_candle_at": None, "freshness_note": note}


# ---------------------------------------------------------------------------
# Service
# ---------------------------------------------------------------------------

class MarketService:
    def __init__(self, provider=None, cache: MarketCache | None = None,
                 quota: QuotaManager | None = None, clock=None,
                 scanner_daily_budget: int | None = None,
                 scanner_run_budget: int | None = None,
                 scanner_state_path: str | None = None,
                 db: AtlasDB | None = None,
                 db_path: str | None = None,
                 news_service: NewsService | None = None):
        self.provider = provider or TwelveDataProvider()
        self.cache = cache or MarketCache()
        self.quota = quota or QuotaManager(
            per_minute=settings.quota_credits_per_minute,
            per_day=settings.quota_credits_per_day,
            state_path=settings.quota_state_path,
            max_wait_seconds=settings.quota_max_wait_seconds,
        )
        self._clock = clock or (lambda: datetime.now(timezone.utc))
        # Phase 3 memory layer: SQLite candle store + decision
        # tracker + history analogs + free-RSS news. All degrade
        # gracefully (ephemeral disk, feeds down) without breaking
        # market-data requests.
        self.db = db or AtlasDB(
            settings.atlas_db_path if db_path is None else db_path)
        self.tracker = DecisionTracker(
            self.db,
            dedupe_window_hours=settings.tracker_dedupe_window_hours,
            clock=self._clock)
        self.history = HistoryService(
            self.db,
            run_budget=settings.history_seed_run_budget_credits,
            daily_budget=settings.history_seed_daily_budget_credits,
            clock=self._clock)
        self.news = news_service or NewsService(
            feeds=parse_feed_config(settings.news_feeds),
            ttl_seconds=settings.news_cache_ttl_seconds,
            timeout_seconds=settings.news_timeout_seconds,
            gate_window_hours=settings.news_gate_window_hours,
            manual_events_json=settings.atlas_manual_events_json,
            clock=self._clock)
        # Phase 2 budgeted scanner (cache-only by default).
        self.scanner = ScannerService(
            self,
            daily_budget=(settings.scanner_daily_budget_credits
                          if scanner_daily_budget is None
                          else scanner_daily_budget),
            run_budget=(settings.scanner_run_budget_credits
                        if scanner_run_budget is None
                        else scanner_run_budget),
            state_path=(settings.scanner_state_path
                        if scanner_state_path is None
                        else scanner_state_path),
            clock=self._clock,
            on_decision=lambda symbol, asset_class, decision, source,
            primary_tf, now: self.tracker.record(
                symbol=symbol, asset_class=asset_class,
                decision=decision, source=source,
                primary_timeframe=primary_tf, now=now),
            news_risk_fn=lambda symbol, now: news_risk_for(
                symbol, self.news.cached_items(), now,
                self.news.gate_window_hours),
        )

    def _require_configured(self) -> None:
        # Fail before spending a quota credit on a request that cannot run.
        if not getattr(self.provider, "configured", True):
            raise ProviderNotConfigured("Twelve Data API key is not configured.")

    def _cache_lookup(self, symbol: str, asset_class: str, interval: str,
                      outputsize: int, allow_stale: bool = False):
        """Fresh (or optionally expired) cache hit, reusing any larger
        cached bucket: a cached 2000-candle 15m series serves a
        250-candle request at zero credits."""
        bucket = outputsize_bucket(outputsize)
        for candidate in OUTPUTSIZE_BUCKETS:
            if candidate < bucket:
                continue
            key = MarketCache.candle_key(symbol, asset_class, interval, candidate)
            hit = self.cache.peek(key) if allow_stale else self.cache.get(key)
            if hit is not None:
                return hit
        return None

    def cached_candles(self, symbol: str, asset_class: str, interval: str,
                       outputsize: int, allow_stale: bool = False) -> dict | None:
        """Zero-credit cache-only series (None on miss). With
        allow_stale=True an expired entry is returned for explicit
        stale-labelled fallback; it is never presented as live."""
        symbol = symbol.upper()
        hit = self._cache_lookup(symbol, asset_class, interval, outputsize,
                                 allow_stale=allow_stale)
        if hit is None:
            return None
        result = hit.value
        candles = result["candles"][-outputsize:]
        now = self._clock()
        freshness = classify_candle_freshness(candles, interval, asset_class, now)
        return {
            "symbol": symbol, "asset_class": asset_class, "interval": interval,
            "candles": candles, "provider": self.provider.name,
            "gaps": result.get("gaps", []),
            "duplicates_removed": result.get("duplicates_removed", 0),
            "skipped_rows": result.get("skipped_rows", 0),
            **freshness,
            "last_updated_at": datetime.fromtimestamp(hit.stored_at,
                                                      tz=timezone.utc),
            "cache_hit": True,
            "cache_age_seconds": hit.age_seconds,
            "quota": self.quota.snapshot(),
        }

    async def get_candles(self, symbol: str, asset_class: str, interval: str,
                          outputsize: int, priority: str = PRIORITY_INTERACTIVE,
                          max_retries: int | None = None) -> dict:
        symbol = symbol.upper()
        bucket = outputsize_bucket(outputsize)
        hit = self._cache_lookup(symbol, asset_class, interval, outputsize)
        cache_hit = hit is not None
        if hit is not None:
            result, stored_at, cache_age = hit.value, hit.stored_at, hit.age_seconds
        else:
            self._require_configured()
            resolved = provider_symbol(symbol, asset_class)

            async def fetch():
                return await self.provider.candles(resolved, INTERVAL_MAP[interval], bucket)

            result = await self.quota.execute(
                f"candles:{symbol}:{asset_class}:{interval}:{bucket}", fetch,
                priority, max_retries=max_retries)
            self.cache.put_candles(symbol, asset_class, interval, outputsize, result)
            # Phase 3: persist fetched candles to the history store
            # (no extra credits) and score open tracker decisions for
            # this symbol from the newly stored candles. Best-effort:
            # DB failure must never break a market-data response.
            try:
                self.db.upsert_candles(symbol, asset_class, interval,
                                       result["candles"])
                self.tracker.score_open(symbol=symbol)
            except Exception:
                pass
            stored_at, cache_age = time.time(), 0.0

        now = self._clock()
        candles = result["candles"][-outputsize:]
        freshness = classify_candle_freshness(candles, interval, asset_class, now)
        # A cache hit can never upgrade freshness; if the series itself is
        # current but served from cache, say so via cache fields + note.
        if cache_hit and freshness["data_status"] == "live":
            freshness["freshness_note"] = (
                f"Served from cache ({int(cache_age)}s old); newest candle is current.")
        return {
            "symbol": symbol,
            "asset_class": asset_class,
            "interval": interval,
            "candles": candles,
            "provider": self.provider.name,
            "gaps": result.get("gaps", []),
            "duplicates_removed": result.get("duplicates_removed", 0),
            "skipped_rows": result.get("skipped_rows", 0),
            **freshness,
            "last_updated_at": datetime.fromtimestamp(stored_at, tz=timezone.utc),
            "cache_hit": cache_hit,
            "cache_age_seconds": cache_age if cache_hit else 0.0,
            "quota": self.quota.snapshot(),
        }

    async def get_quote(self, symbol: str, asset_class: str,
                        priority: str = PRIORITY_INTERACTIVE) -> dict:
        symbol = symbol.upper()
        key = MarketCache.quote_key(symbol, asset_class)
        hit = self.cache.get(key)
        cache_hit = hit is not None
        if hit is not None:
            data, stored_at, cache_age = hit.value, hit.stored_at, hit.age_seconds
        else:
            self._require_configured()
            resolved = provider_symbol(symbol, asset_class)

            async def fetch():
                return await self.provider.quote(resolved)

            data = await self.quota.execute(
                f"quote:{symbol}:{asset_class}", fetch, priority)
            self.cache.put_quote(symbol, asset_class, data)
            stored_at, cache_age = time.time(), 0.0

        freshness = classify_quote_freshness(data["timestamp"], asset_class, self._clock())
        return {
            "symbol": symbol,
            "asset_class": asset_class,
            **data,
            **freshness,
            "provider": self.provider.name,
            "last_updated_at": datetime.fromtimestamp(stored_at, tz=timezone.utc),
            "cache_hit": cache_hit,
            "cache_age_seconds": cache_age if cache_hit else 0.0,
            "quota": self.quota.snapshot(),
        }

    async def get_asset_analysis(self, symbol: str, asset_class: str, interval: str,
                                 outputsize: int,
                                 priority: str = PRIORITY_INTERACTIVE,
                                 depth: str = "full") -> dict:
        """Combined analysis: visible candles + indicator series +
        multi-timeframe synthesis + structure + Decision Center report.

        depth=full cold = 4 provider credits (1m/15m/4h/1D fetched,
        5m/30m/1h derived), 0 on cache hit. depth=lite = visible source
        + 4h + 1D (max 3 cold). WAIT comes from explicit decision
        gates with reason codes (Phase 1; the old hard-coded
        STRATEGY_NOT_VALIDATED path is gone)."""
        symbol = symbol.upper()
        now = self._clock()

        async def fetch_candles(tf: str, size: int) -> dict:
            return await self.get_candles(symbol, asset_class, tf, size, priority)

        def cached_candles(tf: str, size: int, allow_stale: bool = False):
            return self.cached_candles(symbol, asset_class, tf, size,
                                       allow_stale=allow_stale)

        multi = await build_multi_timeframe(
            fetch_candles=fetch_candles,
            cached_candles=cached_candles,
            quota_snapshot=self.quota.snapshot,
            classify_freshness=classify_candle_freshness,
            asset_class=asset_class,
            visible_interval=interval,
            depth=depth,
            priority=priority,
            now=now,
        )
        visible = multi["visible"]
        if visible is None:  # visible source raised already if unusable
            raise RuntimeError("Visible timeframe analysis unavailable")
        decision = build_decision(
            symbol=symbol, asset_class=asset_class,
            visible_interval=interval, multi=multi, now=now)
        # Phase 3 news gate: cached/fresh free RSS (0 provider
        # credits, per-feed TTL). High-impact macro/direct news in
        # the gate window forces WAIT; direction/evidence unchanged.
        try:
            news_payload = await self.news.get_news()
            apply_news_gate(decision, news_risk_for(
                symbol, news_payload["items"], now,
                self.news.gate_window_hours))
        except Exception:
            decision.setdefault("news_risk", {
                "level": "none", "items": [],
                "note": "News check unavailable; no gate applied."})
        # Record every generated analysis decision (tracker dedupes).
        try:
            self.tracker.record(
                symbol=symbol, asset_class=asset_class,
                decision=decision, source="analysis",
                primary_timeframe=interval, now=now)
        except Exception:
            pass

        candles = visible["_candles"][-outputsize:]
        bundle = visible["_bundle"]
        series = {name: values[-outputsize:]
                  for name, values in bundle["series"].items()}
        freshness = visible["_freshness"]
        entry_zone = decision.get("entry_zone")
        return {
            "symbol": symbol,
            "asset_class": asset_class,
            "interval": interval,
            "candles": candles,
            "candle_count": len(candles),
            "provider": self.provider.name,
            "gaps": freshness.get("gaps", []),
            "duplicates_removed": freshness.get("duplicates_removed", 0),
            "skipped_rows": freshness.get("skipped_rows", 0),
            "data_status": visible["data_status"],
            "data_age_seconds": visible["data_age_seconds"],
            "last_updated_at": freshness.get("last_updated_at"),
            "expected_latest_candle_at":
                freshness.get("expected_latest_candle_at"),
            "freshness_note": freshness.get("freshness_note"),
            "cache_hit": visible["cache_hit"],
            "cache_age_seconds": freshness.get("cache_age_seconds"),
            "indicators": visible["indicators"],
            "indicator_series": {
                "timestamps": [c["datetime"] for c in candles],
                "series": series,
            },
            "signal": {
                "decision": decision["decision"],
                # Evidence score is not a calibrated confidence; keep
                # confidence null rather than relabelling it.
                "confidence": None,
                "reason_code": decision["reason_codes"][0],
                "explanation": decision["explanation"],
                "entry_zone": ([entry_zone["low"], entry_zone["high"]]
                               if entry_zone else None),
                "stop_loss": decision["stop_loss"],
                "take_profits": [t["price"]
                                 for t in decision["take_profits"]] or None,
            },
            "decision_report": decision,
            "multi_timeframe": {
                "timeframes": {
                    tf: public_timeframe_summary(summary)
                    for tf, summary in multi["timeframes"].items()
                },
                "synthesis": multi["synthesis"],
            },
            "structure": public_detections(visible["_structure"]["detections"]),
            "analysis_meta": multi["meta"],
            "disclaimer": ("Research only; not financial advice. Decision "
                           "support with watch zones and confirmation "
                           "requirements. No automated execution."),
            "quota": self.quota.snapshot(),
        }

    def cached_price(self, symbol: str, asset_class: str) -> dict | None:
        return self.cache.latest_cached_price(symbol, asset_class)

    async def get_opportunities(self, refresh: bool = False) -> dict:
        """Ranked scanner results. Cache-only (0 credits) unless
        refresh=True triggers the budgeted background-priority
        rotation (bounded by scanner run/daily budgets)."""
        try:
            await self.news.get_news()  # warm RSS cache for flags
        except Exception:
            pass
        return await self.scanner.opportunities(refresh=refresh)

    async def get_overview(self, refresh: bool = False) -> dict:
        """Market overview + AI outlook + watchlist + top opportunities
        + real RSS news/events in one cache-first payload (0 provider
        credits unless refresh=True runs the budgeted scanner)."""
        news_events = None
        try:
            news_events = await self.news.get_news()
        except Exception:
            news_events = self.news.cached_news()
        return await self.scanner.overview(refresh=refresh,
                                           news_events=news_events)

    # -- Phase 3 endpoints -------------------------------------------------
    async def get_history_patterns(self, symbol: str, asset_class: str,
                                   window: int = 60,
                                   seed: bool = False,
                                   seed_4h: bool = False,
                                   force: bool = False) -> dict:
        """Stored-candle analogs (0 credits); seed=True first runs the
        budgeted seeding pull for this asset (1 credit for daily,
        +1 for 4h when seed_4h), idempotent within 7 days."""
        seed_info = None
        credits = 0
        if seed:
            targets = [(symbol.upper(), asset_class, "1D")]
            if seed_4h:
                targets.append((symbol.upper(), asset_class, "4h"))
            seed_info = await self.history.seed(self, targets,
                                                force=force)
            credits = seed_info["credits_spent"]
        report = self.history.patterns(symbol, asset_class,
                                       window=window)
        report["seed"] = seed_info
        report["credits_spent"] = credits
        if seed:
            report["credits_note"] = (
                f"Seeding spent {credits} credit(s) (1 per "
                "asset/interval pull, budgeted + idempotent); analog "
                "matching itself is store-only.")
        report["quota"] = self.quota.snapshot()
        return report

    async def seed_history(self, intervals: list[str],
                           force: bool = False) -> dict:
        """Seed daily (and optionally 4h) history for the universe:
        1 credit per asset/interval, budgeted + idempotent."""
        info = await self.history.seed_all(self, intervals, force=force)
        info["quota"] = self.quota.snapshot()
        return info

    def get_performance(self) -> dict:
        """Simulated tracker performance; scoring from stored candles
        only (0 credits)."""
        report = self.tracker.performance()
        report["quota"] = self.quota.snapshot()
        return report

    async def get_news(self, refresh: bool = False) -> dict:
        """Free public RSS news + honest calendar state (0 credits)."""
        return await self.news.get_news(refresh=refresh)

    async def aclose(self) -> None:
        aclose = getattr(self.provider, "aclose", None)
        if aclose is not None:
            await aclose()
        await self.news.aclose()


# Module-level instance used by the API; tests construct their own.
service = MarketService()
provider = service.provider


async def get_quote(symbol: str, asset_class: str):
    return await service.get_quote(symbol, asset_class)


async def get_candles(symbol: str, asset_class: str, interval: str, outputsize: int):
    return await service.get_candles(symbol, asset_class, interval, outputsize)
