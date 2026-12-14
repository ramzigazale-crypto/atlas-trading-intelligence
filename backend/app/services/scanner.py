"""Budgeted cache-only scanner + market overview aggregation (Phase 2).

Quota design (Twelve Data free: 8 credits/min, 800/day; ATLAS budget
7/min): the scanner reads cached candles only by default — **0 provider
credits**. An explicit refresh (``?refresh=true``) may fetch stale or
missing core timeframes (15m x1000, 4h x500, 1D x500 — "lite depth";
30m/1h are derived from 15m locally) at BACKGROUND priority, bounded by
both a per-run cap (default 12 credits = 4 assets) and a daily scanner
budget (default 240 credits/day, persisted best-effort). Refresh checks
the minute window before every fetch and stops rather than queueing
when only the interactive reserve slots remain, so the per-minute cap
is never breached and interactive use always keeps headroom. Scanner
fetches use ``max_retries=0``: one attempt = at most one credit, so
retries cannot breach the budget caps. When budget/quota is exhausted
the last scan is served with its age and an explicit deferred reason —
never fabricated values.

Status derivation (from the Phase 1 synthesis + decision gates):
- CONFIRMED SETUP: decision BUY/SELL (all WAIT gates passed and the
  independent reviewer approved — build_decision only emits BUY/SELL
  then).
- INVALIDATED: SETUP_INVALIDATED gate (price beyond structural stop,
  or the aligned structure break was reclaimed with no later
  confirmation).
- WAITING FOR CONFIRMATION: directional setup with an entry zone,
  price within 1 ATR of the zone, evidence >= 45 and net R:R to TP1
  >= 1.2 (or unknown), but confirmation/gates still pending.
- DEVELOPING: directional bias/structure forming (setup identified or
  |overall score| >= 15) with evidence >= 20, but price not in zone,
  evidence still building, or data stale.
- NO OPPORTUNITY: everything else, including insufficient cached data
  (labelled via data_state/missing_timeframes, never hidden).

Ranking: status tier first (CONFIRMED > WAITING > DEVELOPING >
INVALIDATED > NO OPPORTUNITY), then rank_score = evidence_score
+ 5 * min(net R:R TP1, 4) - freshness penalty (stale 20, delayed 5,
insufficient 30), then symbol. Evidence score is not a probability.

No alerts/push: statuses are reported with status_changed_at and a
bounded in-memory change log (resets on restart, like the cache).
"""

from __future__ import annotations

import json
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path

from app.core.cache import CANDLE_TTL_SECONDS
from app.core.quota import BACKGROUND_RESERVE, PRIORITY_BACKGROUND, QuotaExhaustedError
from app.core.universe import ASSETS
from app.providers.twelve_data import MarketProviderError, ProviderNotConfigured
from app.services.analysis import analyze_timeframe, derive_candles, synthesize
from app.services.decision import SCORE_LABEL, build_decision
from app.services.news import apply_news_gate

CORE_FETCH = {"15m": 1000, "4h": 500, "1D": 500}
CORE_TIMEFRAMES = ["15m", "4h", "1D"]
STATUS_CONFIRMED = "CONFIRMED SETUP"
STATUS_WAITING = "WAITING FOR CONFIRMATION"
STATUS_DEVELOPING = "DEVELOPING"
STATUS_INVALIDATED = "INVALIDATED"
STATUS_NONE = "NO OPPORTUNITY"
_STATUS_TIER = {
    STATUS_CONFIRMED: 0, STATUS_WAITING: 1, STATUS_DEVELOPING: 2,
    STATUS_INVALIDATED: 3, STATUS_NONE: 4,
}
SCAN_MEMO_SECONDS = 60.0
MAX_STATUS_CHANGES = 50

try:
    from zoneinfo import ZoneInfo

    _ET = ZoneInfo("America/New_York")
except Exception:  # pragma: no cover - tzdata missing; EST approximation
    _ET = timezone(timedelta(hours=-5))


# ---------------------------------------------------------------------------
# Pure helpers (unit-tested with synthetic fixtures)
# ---------------------------------------------------------------------------

def derive_status(decision: dict, synthesis: dict,
                  data_state: str = "live") -> tuple[str, str]:
    """Scanner status + human reason from a Phase 1 decision report."""
    gates = {g["code"] for g in decision.get("wait_gates", [])}
    reviewer = (decision.get("reviewer") or {}).get("verdict")
    if decision.get("decision") in ("BUY", "SELL") and not gates \
            and reviewer == "approve":
        return STATUS_CONFIRMED, (
            "All WAIT gates passed and independent reviewer approved; "
            "decision is " + decision["decision"] + ".")
    if "SETUP_INVALIDATED" in gates:
        detail = next((g["detail"] for g in decision["wait_gates"]
                       if g["code"] == "SETUP_INVALIDATED"), "")
        return STATUS_INVALIDATED, f"Recent setup invalidated: {detail}"
    direction = decision.get("direction")
    setup_type = decision.get("setup_type") or "none"
    evidence = decision.get("evidence_score") or 0
    zone = decision.get("entry_zone")
    net_rr = decision.get("net_rr_tp1")
    if data_state in ("stale", "insufficient"):
        # Stale/missing data can never present as waiting/confirmed.
        if direction and evidence >= 20:
            return STATUS_DEVELOPING, (
                f"Directional structure present but data is {data_state}; "
                "refresh required before any confirmation can count.")
        return STATUS_NONE, (
            f"Insufficient/stale cached data ({data_state}); "
            "no opportunity can be assessed.")
    if direction and setup_type != "none" and zone \
            and (zone.get("distance_atr") or 99) <= 1.0 \
            and evidence >= 45 \
            and (net_rr is None or net_rr >= 1.2):
        pending = ", ".join(decision.get("confirmation_requirements") or []) \
            or "confirmation event"
        return STATUS_WAITING, (
            "Setup and entry zone identified, price near zone; waiting "
            f"for: {pending}.")
    overall = abs(synthesis.get("overall_score") or 0)
    if direction and evidence >= 20 and (setup_type != "none" or overall >= 15):
        if zone and (zone.get("distance_atr") or 0) > 1.0:
            reason = (f"Bias/structure forming; price "
                      f"{zone['distance_atr']} ATR from entry zone.")
        else:
            reason = "Bias/structure forming; evidence still building."
        return STATUS_DEVELOPING, reason
    if not direction:
        return STATUS_NONE, "No directional multi-timeframe bias."
    return STATUS_NONE, (
        f"Evidence score {evidence}/100 too low / no qualifying setup.")


def rank_score(item: dict) -> float:
    """Documented ranking score (see module docstring)."""
    penalty = {"stale": 20, "delayed": 5, "insufficient": 30}.get(
        item.get("data_state"), 0)
    rr = item.get("net_rr_tp1")
    rr_term = 5.0 * min(rr, 4.0) if rr is not None else 0.0
    return round((item.get("evidence_score") or 0) + rr_term - penalty, 2)


def rank_opportunities(items: list[dict]) -> list[dict]:
    ranked = sorted(
        items,
        key=lambda i: (_STATUS_TIER.get(i["status"], 9),
                       -rank_score(i), i["symbol"]))
    for position, item in enumerate(ranked, start=1):
        item["rank"] = position
        item["rank_score"] = rank_score(item)
    return ranked


def percent_change(candles_15m: list[dict] | None,
                   candles_1d: list[dict] | None,
                   asset_class: str) -> dict:
    """Labelled % change from cached candles only.

    Crypto: 24h ending at the latest cached 15m candle (base = last
    candle at/before latest-24h, within 2h tolerance). Stocks: latest
    session vs previous session close (or vs session open when no prior
    session is cached). Falls back to daily close vs previous daily
    close, labelled as such. Null + reason when history is insufficient
    — never estimated."""
    if asset_class == "crypto":
        if candles_15m and len(candles_15m) >= 2:
            latest = candles_15m[-1]
            target = latest["datetime"] - timedelta(hours=24)
            base = None
            for candle in candles_15m:
                if candle["datetime"] <= target:
                    base = candle
                else:
                    break
            if base is not None and base["close"] \
                    and (target - base["datetime"]) <= timedelta(hours=2):
                return {
                    "percent_change": round(
                        100.0 * (latest["close"] - base["close"])
                        / base["close"], 2),
                    "percent_change_window": "24h (cached 15m candles)",
                    "percent_change_base_at": base["datetime"],
                }
        return {"percent_change": None,
                "percent_change_window":
                    "24h unavailable (insufficient cached history)",
                "percent_change_base_at": None}
    # Stocks: session change from cached 15m candles.
    if candles_15m:
        latest = candles_15m[-1]
        latest_day = latest["datetime"].astimezone(_ET).date()
        session = [c for c in candles_15m
                   if c["datetime"].astimezone(_ET).date() == latest_day]
        prior = [c for c in candles_15m
                 if c["datetime"].astimezone(_ET).date() < latest_day]
        if session and prior and prior[-1]["close"]:
            base = prior[-1]
            return {
                "percent_change": round(
                    100.0 * (latest["close"] - base["close"]) / base["close"], 2),
                "percent_change_window":
                    "session (vs previous session close, cached 15m)",
                "percent_change_base_at": base["datetime"],
            }
        if session and session[0]["open"]:
            return {
                "percent_change": round(
                    100.0 * (latest["close"] - session[0]["open"])
                    / session[0]["open"], 2),
                "percent_change_window":
                    "session (vs session open; no prior session cached)",
                "percent_change_base_at": session[0]["datetime"],
            }
    if candles_1d and len(candles_1d) >= 2 and candles_1d[-2]["close"]:
        latest, base = candles_1d[-1], candles_1d[-2]
        return {
            "percent_change": round(
                100.0 * (latest["close"] - base["close"]) / base["close"], 2),
            "percent_change_window": "day (daily close vs previous close)",
            "percent_change_base_at": base["datetime"],
        }
    return {"percent_change": None,
            "percent_change_window":
                "session change unavailable (insufficient cached history)",
            "percent_change_base_at": None}


def breadth(items: list[dict]) -> dict:
    """Directional breadth over scanned assets with usable data."""
    available = [i for i in items if i.get("data_state") != "insufficient"]
    bullish = sum(1 for i in available if i.get("bias") == "bullish")
    bearish = sum(1 for i in available if i.get("bias") == "bearish")
    neutral = len(available) - bullish - bearish
    score = (round(100.0 * (bullish - bearish) / len(available), 1)
             if available else None)
    label = ("unavailable" if score is None else
             "bullish" if score >= 20 else
             "bearish" if score <= -20 else "mixed/neutral")
    return {
        "available": len(available), "total": len(items),
        "bullish": bullish, "bearish": bearish, "neutral": neutral,
        "missing": len(items) - len(available),
        "breadth_score": score, "breadth_label": label,
    }


# ---------------------------------------------------------------------------
# Scanner budget ledger (best-effort persistence, like the quota ledger)
# ---------------------------------------------------------------------------

class ScannerBudget:
    def __init__(self, daily_budget: int = 240, run_budget: int = 12,
                 state_path: str | Path | None = None, clock=None):
        self.daily_budget = max(0, daily_budget)
        self.run_budget = max(0, run_budget)
        self.state_path = Path(state_path) if state_path else None
        self._clock = clock or (lambda: datetime.now(timezone.utc))
        self._day = self._today()
        self.used_today = 0
        self.rotation = 0
        self.last_run_spent: int | None = None
        self._load()

    def _today(self) -> str:
        return self._clock().strftime("%Y-%m-%d")

    def _roll_day(self) -> None:
        today = self._today()
        if today != self._day:
            self._day = today
            self.used_today = 0

    def _load(self) -> None:
        if not self.state_path:
            return
        try:
            data = json.loads(self.state_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return
        if not isinstance(data, dict):
            return
        if data.get("day") == self._today():
            self.used_today = int(data.get("used_today") or 0)
        rotation = data.get("rotation")
        self.rotation = int(rotation) % len(ASSETS) \
            if isinstance(rotation, int) else 0

    def save(self) -> None:
        if not self.state_path:
            return
        try:
            self.state_path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.state_path.with_suffix(".tmp")
            tmp.write_text(json.dumps({
                "day": self._day, "used_today": self.used_today,
                "rotation": self.rotation,
            }), encoding="utf-8")
            os.replace(tmp, self.state_path)
        except OSError:
            pass  # ephemeral/read-only disk must never break requests

    def snapshot(self) -> dict:
        self._roll_day()
        return {
            "daily_budget_credits": self.daily_budget,
            "daily_used_credits": self.used_today,
            "daily_remaining_credits":
                max(0, self.daily_budget - self.used_today),
            "run_budget_credits": self.run_budget,
            "last_run_spent_credits": self.last_run_spent,
            "rotation_index": self.rotation,
            "budget_exhausted": self.used_today >= self.daily_budget,
        }


# ---------------------------------------------------------------------------
# Scanner service
# ---------------------------------------------------------------------------

class ScannerService:
    """Cache-only scan over the 12-asset universe + budgeted refresh."""

    def __init__(self, market, daily_budget: int = 240, run_budget: int = 12,
                 state_path: str | Path | None = None, clock=None,
                 on_decision=None, news_risk_fn=None):
        self.market = market
        # Phase 3 hooks (optional; scanner stays usable standalone):
        # on_decision records generated decisions in the tracker,
        # news_risk_fn returns the cached-RSS gate assessment.
        self._on_decision = on_decision
        self._news_risk_fn = news_risk_fn
        self._clock = clock or market._clock
        self.budget = ScannerBudget(daily_budget, run_budget, state_path,
                                    clock=self._clock)
        self._last_scan: dict | None = None
        self._last_signature: tuple | None = None
        self._status_state: dict[str, dict] = {}
        self._status_changes: list[dict] = []

    # -- cache inspection -------------------------------------------------
    def _cached_core(self, symbol: str, asset_class: str, tf: str,
                     allow_stale: bool) -> dict | None:
        """Largest cached series for a core TF, reusing smaller buckets
        cached by lite-depth interactive analysis (e.g. 15m x500) as
        well as the scanner's own fetch depth."""
        for size in sorted({CORE_FETCH[tf], 500, 250, 100}, reverse=True):
            hit = self.market.cached_candles(symbol, asset_class, tf, size,
                                             allow_stale=allow_stale)
            if hit is not None and len(hit["candles"]) >= 50:
                return hit
        return None

    def _core_series(self, symbol: str, asset_class: str) -> dict:
        """Cached core series per TF (stale entries included, labelled)."""
        series = {}
        for tf in CORE_FETCH:
            hit = self._cached_core(symbol, asset_class, tf, allow_stale=True)
            if hit is not None:
                series[tf] = hit
        return series

    def _signature(self) -> tuple:
        parts = []
        for symbol, asset_class, _ in ASSETS:
            for tf in CORE_FETCH:
                hit = self._cached_core(symbol, asset_class, tf,
                                        allow_stale=True)
                parts.append(hit["last_updated_at"].timestamp()
                             if hit else None)
        return tuple(parts)

    def _needs_refresh(self, symbol: str, asset_class: str) -> list[str]:
        """Core TFs worth a budgeted fetch: cache expired/missing AND a
        newer candle is expected than the cached latest (so a closed
        stock market does not burn credits re-fetching the same bar)."""
        from app.services.market import expected_latest_candle_open

        now = self._clock()
        needs = []
        for tf in CORE_FETCH:
            fresh = self._cached_core(symbol, asset_class, tf,
                                      allow_stale=False)
            if fresh is not None:
                continue
            stale = self._cached_core(symbol, asset_class, tf,
                                      allow_stale=True)
            if stale is None or not stale["candles"]:
                needs.append(tf)
                continue
            expected, _ = expected_latest_candle_open(now, tf, asset_class)
            if stale["candles"][-1]["datetime"] < expected:
                needs.append(tf)
        return needs

    # -- budgeted refresh ---------------------------------------------------
    async def _refresh_rotation(self) -> dict:
        """Fetch stale/missing core TFs within run + daily budgets.

        Stops (deferred, explicit reason) on budget exhaustion, minute
        reserve, day quota, provider 429, or missing provider key.
        Returns refresh metadata; credits counted from the quota ledger
        delta so cache hits count 0 and failed attempts count 1."""
        self.budget._roll_day()
        info = {
            "requested": True, "performed": False, "credits_spent": 0,
            "fetched": [], "deferred_reason": None, "errors": [],
            "assets_attempted": [],
        }
        if not getattr(self.market.provider, "configured", True):
            info["deferred_reason"] = "provider_not_configured"
            self.budget.last_run_spent = 0
            return info
        candidates = []
        for index, (symbol, asset_class, _) in enumerate(ASSETS):
            needs = self._needs_refresh(symbol, asset_class)
            if needs:
                # Rotation distance breaks ties so a small run budget
                # rotates through the universe across runs.
                distance = (index - self.budget.rotation) % len(ASSETS)
                candidates.append((distance, index, symbol, asset_class, needs))
        candidates.sort()
        spent = 0
        last_attempted_index = None
        for _, index, symbol, asset_class, needs in candidates:
            for tf in needs:
                if spent >= self.budget.run_budget:
                    info["deferred_reason"] = "run_budget_exhausted"
                    break
                if self.budget.used_today >= self.budget.daily_budget:
                    info["deferred_reason"] = "scanner_daily_budget_exhausted"
                    break
                snap = self.market.quota.snapshot()
                if snap["credits_remaining_day"] <= 0:
                    info["deferred_reason"] = "quota_day_exhausted"
                    break
                if snap["credits_remaining_minute"] <= BACKGROUND_RESERVE:
                    # Only interactive reserve slots remain; defer to a
                    # later minute instead of queueing/breaching.
                    info["deferred_reason"] = "quota_minute_reserve"
                    break
                before = snap["credits_used_day"]
                last_attempted_index = index
                if symbol not in info["assets_attempted"]:
                    info["assets_attempted"].append(symbol)
                try:
                    series = await self.market.get_candles(
                        symbol, asset_class, tf, CORE_FETCH[tf],
                        priority=PRIORITY_BACKGROUND, max_retries=0)
                    if not series.get("cache_hit"):
                        info["fetched"].append(f"{symbol}:{tf}")
                except ProviderNotConfigured:
                    info["deferred_reason"] = "provider_not_configured"
                    break
                except QuotaExhaustedError as exc:
                    info["deferred_reason"] = f"quota_{exc.scope}_exhausted"
                    break
                except MarketProviderError as exc:
                    info["errors"].append(
                        {"symbol": symbol, "interval": tf,
                         "code": exc.code, "message": str(exc)})
                    if exc.code == "PROVIDER_RATE_LIMITED":
                        info["deferred_reason"] = "provider_rate_limited"
                        break
                    continue
                finally:
                    delta = max(0, self.market.quota.snapshot()
                                ["credits_used_day"] - before)
                    spent += delta
                    self.budget.used_today += delta
            if info["deferred_reason"]:
                break
        info["credits_spent"] = spent
        info["performed"] = bool(info["fetched"])
        self.budget.last_run_spent = spent
        if last_attempted_index is not None:
            self.budget.rotation = (last_attempted_index + 1) % len(ASSETS)
        self.budget.save()
        return info

    # -- per-asset scan -------------------------------------------------------
    def _scan_asset(self, symbol: str, asset_class: str, display: str,
                    now: datetime) -> dict:
        series_by_tf = self._core_series(symbol, asset_class)
        summaries: dict[str, dict] = {}
        for tf, series in series_by_tf.items():
            cache_age = series.get("cache_age_seconds") or 0.0
            source = ("cached_stale" if cache_age > CANDLE_TTL_SECONDS[tf]
                      else "cached")
            freshness = {
                "data_status": series.get("data_status"),
                "data_age_seconds": series.get("data_age_seconds"),
                "cache_hit": True,
                "cache_age_seconds": cache_age,
                "freshness_note": series.get("freshness_note"),
                "last_updated_at": series.get("last_updated_at"),
            }
            summaries[tf] = analyze_timeframe(
                tf, series["candles"], asset_class, source, freshness)
        if "15m" in series_by_tf:
            for target in ("30m", "1h"):
                info = derive_candles(series_by_tf["15m"]["candles"],
                                      "15m", target, asset_class)
                if info["candles"]:
                    from app.services.market import classify_candle_freshness
                    freshness = classify_candle_freshness(
                        info["candles"], target, asset_class, now)
                    freshness = {**freshness, "cache_hit": True,
                                 "cache_age_seconds":
                                     series_by_tf["15m"].get(
                                         "cache_age_seconds")}
                    summaries[target] = analyze_timeframe(
                        target, info["candles"], asset_class, "derived",
                        freshness, info)
        synthesis = synthesize(summaries)
        quota_snap = self.market.quota.snapshot()
        multi = {
            "timeframes": summaries, "synthesis": synthesis,
            "meta": {"quota_exhausted":
                     quota_snap["credits_remaining_day"] <= 0},
            "visible": summaries.get("15m"),
        }
        decision = build_decision(symbol=symbol, asset_class=asset_class,
                                  visible_interval="15m", multi=multi,
                                  now=now)
        if self._news_risk_fn is not None:
            # Cached RSS only (scan stays synchronous, 0 credits):
            # high-impact news forces WAIT, never tilts direction.
            apply_news_gate(decision, self._news_risk_fn(symbol, now))
        missing = [tf for tf in CORE_TIMEFRAMES if tf not in series_by_tf]
        core_statuses = [summaries[tf]["data_status"]
                         for tf in CORE_TIMEFRAMES if tf in summaries]
        if missing or "15m" not in summaries \
                or summaries["15m"]["candle_count"] < 50:
            data_state = "insufficient"
        elif any(s in ("stale", "unavailable") for s in core_statuses):
            data_state = "stale"
        elif any(s == "delayed" for s in core_statuses):
            data_state = "delayed"
        else:
            data_state = "live"
        status, status_reason = derive_status(decision, synthesis, data_state)
        if self._on_decision is not None and data_state != "insufficient":
            # Record every generated scanner decision (tracker dedupes
            # repeats). Insufficient-data placeholders are not real
            # decisions and are not recorded.
            self._on_decision(symbol, asset_class, decision,
                              "scanner", "15m", now)
        cached_price = self.market.cached_price(symbol, asset_class)
        change = percent_change(
            series_by_tf.get("15m", {}).get("candles"),
            series_by_tf.get("1D", {}).get("candles"), asset_class)
        ref = summaries.get("1h") or summaries.get("15m") or {}
        ref_indicators = ref.get("indicators", {})
        structure_ref = summaries.get("4h") or summaries.get("15m") or {}
        structure_summary = structure_ref.get("structure_summary", {})
        key_levels = structure_ref.get("key_levels", {})
        cache_ages = [s.get("cache_age_seconds") or 0.0
                      for s in series_by_tf.values()]
        last_candle_at = (summaries["15m"]["last_candle_at"]
                          if "15m" in summaries else None)
        tp1 = decision["take_profits"][0] if decision["take_profits"] else None
        return {
            "symbol": symbol, "asset_class": asset_class,
            "display_name": display,
            "status": status, "status_reason": status_reason,
            "decision": decision["decision"],
            "direction": decision["direction"],
            "bias": decision["directional_bias"],
            "bias_score": synthesis["overall_score"],
            "htf_bias": synthesis["htf"]["bias"],
            "htf_score": synthesis["htf"]["score"],
            "setup_type": decision["setup_type"],
            "setup_state": decision["setup_state"],
            "market_regime": decision["market_regime"],
            "timeframes": decision["relevant_timeframes"],
            "evidence_score": decision["evidence_score"],
            "evidence_score_label": SCORE_LABEL,
            "net_rr_tp1": decision["net_rr_tp1"],
            "entry_zone": decision["entry_zone"],
            "stop_loss": decision["stop_loss"],
            "take_profit_1": tp1,
            "price": (cached_price["price"] if cached_price
                      else decision["current_price"]),
            "price_source": (cached_price["source"] if cached_price
                             else "candles:15m" if "15m" in summaries
                             else None),
            "price_age_seconds": (cached_price["age_seconds"]
                                  if cached_price else None),
            **change,
            "data_state": data_state,
            "data_statuses": {tf: summaries[tf]["data_status"]
                              for tf in summaries},
            "cache_age_seconds": max(cache_ages) if cache_ages else None,
            "last_candle_at": last_candle_at,
            "last_scanned_at": now,
            "missing_timeframes": missing,
            "wait_gate_codes": [g["code"] for g in decision["wait_gates"]],
            "reviewer_verdict": decision["reviewer"]["verdict"],
            "atr_pct": ref_indicators.get("atr_pct"),
            "atr_percentile": ref_indicators.get("atr_percentile"),
            "adx_14": ref_indicators.get("adx_14"),
            "rsi_14": ref_indicators.get("rsi_14"),
            "liquidity": {
                "timeframe": structure_ref.get("interval"),
                "nearest_buy_side":
                    structure_summary.get("nearest_buy_side_liquidity"),
                "nearest_sell_side":
                    structure_summary.get("nearest_sell_side_liquidity"),
            },
            "key_levels": {
                "timeframe": structure_ref.get("interval"),
                "above": (key_levels.get("above") or [])[:3],
                "below": (key_levels.get("below") or [])[:3],
            },
            "conflicts": synthesis["conflicts"],
            "news_risk": decision.get("news_risk") or {},
        }

    # -- scan orchestration ---------------------------------------------------
    async def scan(self, refresh: bool = False) -> dict:
        now = self._clock()
        refresh_info = {"requested": False, "performed": False,
                        "credits_spent": 0, "fetched": [],
                        "deferred_reason": None, "errors": [],
                        "assets_attempted": []}
        if refresh:
            refresh_info = await self._refresh_rotation()
            now = self._clock()
        signature = self._signature()
        if not refresh and self._last_scan is not None \
                and signature == self._last_signature \
                and (now - self._last_scan["last_scanned_at"]
                     ).total_seconds() < SCAN_MEMO_SECONDS:
            memo = dict(self._last_scan)
            memo["generated_at"] = now
            memo["scan_age_seconds"] = round(
                (now - memo["last_scanned_at"]).total_seconds(), 1)
            memo["credits_spent"] = 0
            memo["cache_only"] = True
            memo["refresh"] = refresh_info
            memo["quota"] = self.market.quota.snapshot()
            memo["scanner_budget"] = self.budget.snapshot()
            return memo
        items = [self._scan_asset(symbol, asset_class, display, now)
                 for symbol, asset_class, display in ASSETS]
        # Status-change tracking (in-memory; no alerts are sent).
        for item in items:
            previous = self._status_state.get(item["symbol"])
            if previous is None:
                item["previous_status"] = None
                item["status_changed_at"] = now
            elif previous["status"] != item["status"]:
                item["previous_status"] = previous["status"]
                item["status_changed_at"] = now
                self._status_changes.append({
                    "symbol": item["symbol"],
                    "from_status": previous["status"],
                    "to_status": item["status"],
                    "changed_at": now,
                })
                self._status_changes = \
                    self._status_changes[-MAX_STATUS_CHANGES:]
            else:
                item["previous_status"] = previous.get("previous_status")
                item["status_changed_at"] = previous["changed_at"]
            self._status_state[item["symbol"]] = {
                "status": item["status"],
                "previous_status": item["previous_status"],
                "changed_at": item["status_changed_at"],
            }
        ranked = rank_opportunities(items)
        result = {
            "generated_at": now,
            "last_scanned_at": now,
            "scan_age_seconds": 0.0,
            "cache_only": not refresh,
            "credits_spent": refresh_info["credits_spent"],
            "opportunities": ranked,
            "refresh": refresh_info,
            "scanner_budget": self.budget.snapshot(),
            "quota": self.market.quota.snapshot(),
            "status_changes": list(reversed(self._status_changes)),
            "ranking_note": (
                "Status tier first (CONFIRMED > WAITING > DEVELOPING > "
                "INVALIDATED > NO OPPORTUNITY), then evidence score + "
                "5*min(net R:R TP1,4) - freshness penalty. Evidence "
                "score is not a win probability."),
        }
        self._last_scan = result
        self._last_signature = signature
        return result

    async def opportunities(self, refresh: bool = False) -> dict:
        return await self.scan(refresh=refresh)

    async def overview(self, refresh: bool = False,
                       news_events: dict | None = None) -> dict:
        scan = await self.scan(refresh=refresh)
        return build_overview(scan, self._clock(), news_events)


# ---------------------------------------------------------------------------
# Market overview + AI outlook (real cached data only)
# ---------------------------------------------------------------------------

def _mean(values: list[float]) -> float | None:
    return round(sum(values) / len(values), 2) if values else None


def build_overview(scan: dict, now: datetime,
                   news_events: dict | None = None) -> dict:
    """Aggregate a scan into overview + outlook + watchlist + top
    opportunities. Every number derives from cached candles via the
    scan; proxies are labelled; insufficient data is explicit."""
    items = scan["opportunities"]
    by_symbol = {i["symbol"]: i for i in items}
    crypto = [i for i in items if i["asset_class"] == "crypto"]
    stocks = [i for i in items if i["asset_class"] == "stock"]
    available = [i for i in items if i["data_state"] != "insufficient"]
    crypto_breadth = breadth(crypto)
    stock_breadth = breadth(stocks)
    btc = by_symbol.get("BTC", {})
    qqq = by_symbol.get("QQQ", {})

    atr_pcts = [i["atr_pct"] for i in available if i.get("atr_pct") is not None]
    atr_percentiles = [i["atr_percentile"] for i in available
                       if i.get("atr_percentile") is not None]
    avg_atr_pct = _mean(atr_pcts)
    avg_atr_percentile = _mean(atr_percentiles)
    if avg_atr_percentile is None:
        volatility_regime = None
    elif avg_atr_percentile >= 90:
        volatility_regime = "extreme"
    elif avg_atr_percentile >= 75:
        volatility_regime = "elevated"
    elif avg_atr_percentile <= 25:
        volatility_regime = "low"
    else:
        volatility_regime = "normal"

    market_overview = {
        "crypto_sentiment_proxy": {
            "label": ("Derived breadth proxy (4 crypto biases + BTC HTF "
                      "trend) — not external sentiment data"),
            **crypto_breadth,
            "btc_htf_bias": btc.get("htf_bias"),
            "btc_bias": btc.get("bias"),
        },
        "stock_direction": {
            "label": ("Breadth of 8 tracked stocks; QQQ trend is the "
                      "index proxy"),
            **stock_breadth,
            "qqq_htf_bias": qqq.get("htf_bias"),
            "qqq_bias": qqq.get("bias"),
        },
        "major_index_proxy": {
            "label": ("QQQ (Invesco QQQ) as index proxy — SPX/DJI are not "
                      "in the tracked universe and are not shown"),
            "symbol": "QQQ",
            "price": qqq.get("price"),
            "percent_change": qqq.get("percent_change"),
            "percent_change_window": qqq.get("percent_change_window"),
            "data_state": qqq.get("data_state"),
        },
        "volatility": {
            "label": ("Average ATR% (1h/15m) and average ATR percentile "
                      "across assets with cached data; regime from the "
                      "percentile"),
            "avg_atr_pct": avg_atr_pct,
            "avg_atr_percentile": avg_atr_percentile,
            "regime": volatility_regime,
            "assets_included": len(atr_percentiles),
        },
        "assets_with_data": len(available),
        "assets_total": len(items),
    }

    # Outlook needs a minimum breadth sample; below it, say so plainly.
    sufficient = (len(available) >= 6 and crypto_breadth["available"] >= 2
                  and stock_breadth["available"] >= 4)
    missing_assets = [i["symbol"] for i in items
                      if i["data_state"] == "insufficient"]
    if not sufficient:
        ai_outlook = {
            "state": "insufficient_data",
            "overall_bias": "unavailable",
            "bias_score": None,
            "trend_strength": None,
            "momentum": None,
            "structure_summary": None,
            "liquidity_conditions": None,
            "key_support_resistance": None,
            "reasons": [
                f"Only {len(available)}/12 assets have cached core data "
                f"(crypto {crypto_breadth['available']}/4, stocks "
                f"{stock_breadth['available']}/8); outlook requires "
                ">=6 assets incl. >=2 crypto and >=4 stocks.",
            ],
        }
    else:
        overall_scores = [i["bias_score"] for i in available
                          if i.get("bias_score") is not None]
        htf_scores = [i["htf_score"] for i in available
                      if i.get("htf_score") is not None]
        weighted = None
        if overall_scores and htf_scores:
            weighted = round(0.6 * _mean(overall_scores)
                             + 0.4 * _mean(htf_scores), 1)
        elif overall_scores:
            weighted = _mean(overall_scores)
        bias = ("unavailable" if weighted is None else
                "bullish" if weighted >= 15 else
                "bearish" if weighted <= -15 else "neutral")
        adx_values = [i["adx_14"] for i in available
                      if i.get("adx_14") is not None]
        avg_adx = _mean(adx_values)
        trend_strength = (
            None if avg_adx is None else
            "very_strong" if avg_adx >= 40 else
            "strong" if avg_adx >= 25 else
            "developing" if avg_adx >= 20 else "weak_or_ranging")
        rsi_values = [i["rsi_14"] for i in available
                      if i.get("rsi_14") is not None]
        avg_rsi = _mean(rsi_values)
        momentum = (
            None if avg_rsi is None else
            "bullish" if avg_rsi >= 55 else
            "bearish" if avg_rsi <= 45 else "neutral")
        setup_counts: dict[str, int] = {}
        for item in available:
            setup_counts[item["setup_state"]] = \
                setup_counts.get(item["setup_state"], 0) + 1
        conflict_count = sum(1 for i in available if i.get("conflicts"))
        reasons = [
            f"Weighted breadth+HTF score {weighted} "
            "(0.6*mean overall bias score + 0.4*mean HTF score).",
            f"Crypto breadth {crypto_breadth['bullish']} bullish / "
            f"{crypto_breadth['bearish']} bearish / "
            f"{crypto_breadth['neutral']} neutral of "
            f"{crypto_breadth['available']} with data.",
            f"Stock breadth {stock_breadth['bullish']} bullish / "
            f"{stock_breadth['bearish']} bearish / "
            f"{stock_breadth['neutral']} neutral of "
            f"{stock_breadth['available']} with data.",
            f"BTC HTF bias {btc.get('htf_bias')}; QQQ HTF bias "
            f"{qqq.get('htf_bias')} (index proxy).",
        ]
        if avg_adx is not None:
            reasons.append(f"Mean ADX {avg_adx} ({trend_strength}).")
        if avg_rsi is not None:
            reasons.append(f"Mean RSI {avg_rsi} (momentum {momentum}).")
        if volatility_regime:
            reasons.append(
                f"Volatility regime {volatility_regime} "
                f"(avg ATR percentile {avg_atr_percentile}).")
        if conflict_count:
            reasons.append(
                f"{conflict_count} asset(s) have timeframe conflicts — "
                "WAIT discipline applies there.")
        ai_outlook = {
            "state": "ok",
            "overall_bias": bias,
            "bias_score": weighted,
            "bias_score_note": ("Weighted breadth+HTF score in [-100,100]; "
                                "an evidence aggregate, not a probability."),
            "trend_strength": {"avg_adx": avg_adx, "label": trend_strength},
            "momentum": {"avg_rsi": avg_rsi, "label": momentum},
            "structure_summary": {
                "setup_states": setup_counts,
                "assets_with_tf_conflicts": conflict_count,
                "confirmed_setups": sum(
                    1 for i in items if i["status"] == STATUS_CONFIRMED),
                "waiting_for_confirmation": sum(
                    1 for i in items if i["status"] == STATUS_WAITING),
                "developing": sum(
                    1 for i in items if i["status"] == STATUS_DEVELOPING),
            },
            "liquidity_conditions": {
                "label": "Nearest cached liquidity pools on BTC/QQQ",
                "BTC": btc.get("liquidity"),
                "QQQ": qqq.get("liquidity"),
            },
            "key_support_resistance": {
                "label": "Nearest cached key levels on BTC/QQQ",
                "BTC": btc.get("key_levels"),
                "QQQ": qqq.get("key_levels"),
            },
            "reasons": reasons,
        }

    top = [i for i in items
           if i["data_state"] != "insufficient"
           and i["status"] in (STATUS_CONFIRMED, STATUS_WAITING,
                               STATUS_DEVELOPING)][:5]
    watchlist_order = {symbol: index for index, (symbol, _, _) in
                       enumerate(ASSETS)}
    watchlist = sorted(items, key=lambda i: watchlist_order[i["symbol"]])
    return {
        "generated_at": now,
        "last_scanned_at": scan["last_scanned_at"],
        "scan_age_seconds": scan["scan_age_seconds"],
        "cache_only": scan["cache_only"],
        "credits_spent": scan["credits_spent"],
        "insufficient_data": not sufficient,
        "missing_assets": missing_assets,
        "how_to_warm_cache": (
            "Use the budgeted scanner refresh (GET "
            "/api/v1/opportunities?refresh=true or the dashboard Refresh "
            "scanner button): it fetches stale/missing 15m/4h/1D series "
            "at background priority within the scanner run/daily "
            "budgets. Opening an asset analysis also warms its cache."
            if not sufficient else None),
        "market_overview": market_overview,
        "ai_outlook": ai_outlook,
        "top_opportunities": top,
        "watchlist": watchlist,
        "news_events": news_events or {
            "status": "not_fetched",
            "items": [],
            "feeds": [],
            "events": {"status": "unavailable", "items": [],
                       "note": "Calendar unavailable (no free source "
                               "bundled); nothing is fabricated."},
            "note": ("News not fetched yet this session; GET "
                     "/api/v1/news loads free public RSS "
                     "(0 provider credits)."),
        },
        "scanner": {
            "budget": scan["scanner_budget"],
            "refresh": scan["refresh"],
            "status_changes": scan["status_changes"],
            "ranking_note": scan["ranking_note"],
        },
        "quota": scan["quota"],
    }
