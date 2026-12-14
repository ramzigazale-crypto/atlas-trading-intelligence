"""Decision tracker + performance analytics (Phase 3).

Every generated Decision Center report (asset analysis + scanner) is
recorded in SQLite. All records are **simulated** — ATLAS never
executes; actual-trade fields exist in the schema but stay empty and
are reported separately (none recorded).

Dedupe rule: same symbol + decision + setup_type + entry zone (rounded
to 4 significant decimals of zone width) re-generated within the
dedupe window (default 4h) while still open updates
``last_seen_at``/``seen_count`` instead of inserting a duplicate. A
closed setup that re-forms inserts a new row.

Outcome scoring (simulated setup outcome, scored only from real
stored candles strictly after the decision time — no lookahead, no
extra provider credits; runs when new candles are stored and on
performance requests):

- Activation: the setup is pending until a stored candle's range
  intersects the entry zone. Entry reference = zone midpoint (or
  current price when generated in-zone, as stored). If the zone is
  never touched within the horizon the outcome is
  ``expired_no_entry`` (realized R null; excluded from directional
  accuracy).
- Exit: first of TP1 hit (``target``), SL hit (``stop``), or horizon
  expiry (``expired``, exit at the last horizon candle close). If SL
  and TP1 are both inside one candle, SL is assumed first
  (conservative). TP2/TP3 hit flags are would-have-hit over the full
  horizon window (post-TP1-exit hypothetical, labelled as such).
- Horizon (candles of the scoring interval): 1m 1440, 5m 288,
  15m 96, 30m 96, 1h 72, 4h 60, 1D 20. Scoring interval = the
  decision's primary timeframe, else the finest stored interval.
- MFE/MAE in R and % over the activated period until exit; realized
  R after the same 0.10% round-trip cost assumption as the Decision
  Center: R = (directional move - cost) / (risk + cost).
- Closed outcomes are never rewritten (SQL guard in db.update_outcome).
- Decisions with no direction/entry zone/stop/target (e.g. neutral
  WAIT) are recorded as ``not_scored`` immediately.

Performance definitions:
- Directional accuracy = share of closed, activated, directional
  decisions (target/stop/expired) with realized R > 0. Sample size
  is always shown; <20 closed overall (or <10 in a group) carries an
  insufficient-sample warning. No profitability claims are made —
  these are simulated setup outcomes after a stated cost assumption,
  not traded results.
"""

from __future__ import annotations

import json
import statistics
from datetime import datetime, timezone

from app.db import AtlasDB
from app.services.decision import ROUND_TRIP_COST_PCT

HORIZON_CANDLES = {
    "1m": 1440, "5m": 288, "15m": 96, "30m": 96,
    "1h": 72, "4h": 60, "1D": 20,
}
SCORING_FALLBACK_ORDER = ["15m", "1h", "4h", "1D", "30m", "5m", "1m"]
CLOSED_OUTCOMES = ("target", "stop", "expired")
MIN_SAMPLE_OVERALL = 20
MIN_SAMPLE_GROUP = 10


def _zone_key(zone: dict | None) -> str:
    if not zone:
        return "nozone"
    low, high = zone.get("low"), zone.get("high")
    if low is None or high is None:
        return "nozone"
    width = max(abs(high - low), abs(low) * 1e-6, 1e-9)
    return f"{round(low / width)}:{round(high / width)}"


def dedupe_key(symbol: str, decision: dict) -> str:
    return "|".join([
        symbol.upper(), decision.get("decision", "WAIT"),
        decision.get("setup_type", "none"),
        _zone_key(decision.get("entry_zone")),
    ])


class DecisionTracker:
    def __init__(self, db: AtlasDB, dedupe_window_hours: float = 4.0,
                 clock=None):
        self.db = db
        self.dedupe_window_seconds = dedupe_window_hours * 3600.0
        self._clock = clock or (lambda: datetime.now(timezone.utc))

    def record(self, *, symbol: str, asset_class: str, decision: dict,
               source: str, primary_timeframe: str | None,
               now: datetime | None = None) -> dict:
        now = now or self._clock()
        zone = decision.get("entry_zone") or {}
        targets = decision.get("take_profits") or []
        direction = decision.get("direction")
        scorable = bool(direction and zone and decision.get("stop_loss")
                        and targets
                        and decision.get("entry_reference"))
        freshness = decision.get("data_freshness") or {}
        record = {
            "dedupe_key": dedupe_key(symbol, decision),
            "symbol": symbol.upper(),
            "asset_class": asset_class,
            "decision": decision.get("decision", "WAIT"),
            "direction": direction,
            "setup_type": decision.get("setup_type", "none"),
            "setup_state": decision.get("setup_state"),
            "market_regime": decision.get("market_regime"),
            "source": source,
            "simulated": 1,
            "created_at": int(now.timestamp()),
            "last_seen_at": int(now.timestamp()),
            "seen_count": 1,
            "primary_timeframe": primary_timeframe,
            "timeframes": json.dumps(
                decision.get("relevant_timeframes") or []),
            "entry_low": zone.get("low"),
            "entry_high": zone.get("high"),
            "entry_reference": decision.get("entry_reference"),
            "stop_loss": decision.get("stop_loss"),
            "tp1": targets[0]["price"] if len(targets) > 0 else None,
            "tp2": targets[1]["price"] if len(targets) > 1 else None,
            "tp3": targets[2]["price"] if len(targets) > 2 else None,
            "planned_net_rr_tp1": decision.get("net_rr_tp1"),
            "evidence_score": decision.get("evidence_score"),
            "evidence_summary": "; ".join(
                (decision.get("evidence_for") or [])[:4]
                + [f"against: {item}" for item in
                   (decision.get("evidence_against") or [])[:2]]),
            "reviewer_verdict": (decision.get("reviewer") or {}).get(
                "verdict"),
            "data_freshness": json.dumps({
                tf: info.get("data_status")
                for tf, info in freshness.items()}),
            "outcome": "open" if scorable else "not_scored",
        }
        return self.db.record_decision(
            record, self.dedupe_window_seconds, now)

    # -- scoring ---------------------------------------------------------
    def _scoring_candles(self, decision: dict) -> tuple[str | None, list]:
        primary = decision.get("primary_timeframe")
        candidates = ([primary] if primary else []) + [
            tf for tf in SCORING_FALLBACK_ORDER if tf != primary]
        for interval in candidates:
            candles = self.db.get_candles(
                decision["symbol"], decision["asset_class"], interval,
                after=decision["created_at"])
            if candles:
                return interval, candles
        return None, []

    def score_decision(self, decision: dict) -> dict | None:
        """Score one open decision from stored candles. Returns the
        outcome fields written, or None if still open / no candles."""
        if decision.get("outcome") != "open":
            return None
        interval, candles = self._scoring_candles(decision)
        if not candles:
            return None
        horizon = HORIZON_CANDLES.get(interval, 96)
        window = candles[:horizon]
        direction = decision["direction"]
        long = direction == "long"
        entry = decision["entry_reference"]
        stop = decision["stop_loss"]
        risk = abs(entry - stop)
        if risk <= 0:
            return None
        cost = entry * ROUND_TRIP_COST_PCT / 100.0
        zone_low, zone_high = decision["entry_low"], decision["entry_high"]

        def favourable(candle):
            return candle["high"] if long else candle["low"]

        def adverse(candle):
            return candle["low"] if long else candle["high"]

        def move(price):
            return (price - entry) if long else (entry - price)

        def hit(price, target):
            return price >= target if long else price <= target

        activated_at = None
        outcome = exit_price = closed_at = None
        mfe = mae = 0.0  # favourable/adverse move in price terms
        candles_scored = 0
        for candle in window:
            candles_scored += 1
            if activated_at is None:
                if candle["low"] <= zone_high \
                        and candle["high"] >= zone_low:
                    activated_at = candle["datetime"]
                else:
                    continue
            mfe = max(mfe, move(favourable(candle)))
            mae = min(mae, move(adverse(candle)))
            sl_hit = (adverse(candle) <= stop if long
                      else adverse(candle) >= stop)
            tp1_hit = hit(favourable(candle), decision["tp1"])
            if sl_hit:  # conservative: SL first within the same candle
                outcome, exit_price = "stop", stop
                closed_at = candle["datetime"]
                break
            if tp1_hit:
                outcome, exit_price = "target", decision["tp1"]
                closed_at = candle["datetime"]
                break
        if outcome is None:
            if len(candles) < horizon:
                return None  # horizon not reached; still open
            closed_at = window[-1]["datetime"]
            candles_scored = len(window)
            if activated_at is None:
                fields = {
                    "outcome": "expired_no_entry",
                    "closed_at": closed_at,
                    "scoring_interval": interval,
                    "candles_scored": candles_scored,
                    "subsequent_return_pct": round(
                        100.0 * move(window[-1]["close"]) / entry, 3),
                    "tp1_hit": False, "tp2_hit": False,
                    "tp3_hit": False, "sl_hit": False,
                    "realized_r": None,
                }
                self.db.update_outcome(decision["id"], fields)
                return fields
            outcome, exit_price = "expired", window[-1]["close"]

        # TP2/TP3 would-have-hit over the full horizon (labelled).
        tp_flags = {}
        for name in ("tp1", "tp2", "tp3"):
            target = decision.get(name)
            tp_flags[f"{name}_hit"] = bool(
                target is not None and activated_at is not None and any(
                    hit(favourable(c), target) for c in window
                    if c["datetime"] >= activated_at))
        fields = {
            "outcome": outcome,
            "activated_at": activated_at,
            "closed_at": closed_at,
            "scoring_interval": interval,
            "candles_scored": candles_scored,
            "subsequent_return_pct": round(
                100.0 * move(exit_price) / entry, 3),
            "mfe_r": round(mfe / risk, 3),
            "mae_r": round(mae / risk, 3),
            "mfe_pct": round(100.0 * mfe / entry, 3),
            "mae_pct": round(100.0 * mae / entry, 3),
            **tp_flags,
            "sl_hit": outcome == "stop",
            "realized_r": round((move(exit_price) - cost)
                                / (risk + cost), 3),
        }
        self.db.update_outcome(decision["id"], fields)
        return fields

    def score_open(self, symbol: str | None = None) -> int:
        scored = 0
        for decision in self.db.list_decisions(symbol=symbol,
                                               outcome="open"):
            if self.score_decision(decision) is not None:
                scored += 1
        return scored

    # -- performance -------------------------------------------------------
    def performance(self, recent_limit: int = 25) -> dict:
        self.score_open()
        decisions = self.db.list_decisions()
        summary = _aggregate(decisions)
        warnings = []
        if summary["closed"] == 0:
            warnings.append(
                "No closed simulated decisions yet — performance "
                "starts at zero and needs recorded decisions plus "
                "subsequent stored candles to score.")
        elif summary["closed"] < MIN_SAMPLE_OVERALL:
            warnings.append(
                f"Only {summary['closed']} closed simulated "
                f"decision(s) (<{MIN_SAMPLE_OVERALL}): sample too "
                "small to read anything into these numbers.")
        return {
            "generated_at": self._clock(),
            "simulated": True,
            "actual": {
                "recorded": 0,
                "note": ("No actual trades are recorded or executed; "
                         "actual-trade fields exist in the schema but "
                         "stay empty. All figures are simulated setup "
                         "outcomes."),
            },
            "cost_assumption_pct": ROUND_TRIP_COST_PCT,
            "definitions": {
                "directional_accuracy": (
                    "Share of closed, activated, directional simulated "
                    "decisions (target/stop/expired) with realized "
                    "R > 0 after the cost assumption."),
                "realized_r": (
                    "(directional exit move - cost) / (risk + cost); "
                    "exit = TP1, SL (assumed first if both in one "
                    "candle), or horizon close."),
                "horizons": HORIZON_CANDLES,
                "dedupe": (
                    "Same symbol+decision+setup+entry zone within "
                    f"{self.dedupe_window_seconds / 3600:g}h updates "
                    "last_seen instead of duplicating."),
            },
            "summary": summary,
            "by_decision": _breakdown(decisions, "decision"),
            "by_asset": _breakdown(decisions, "symbol"),
            "by_timeframe": _breakdown(decisions, "primary_timeframe"),
            "by_setup": _breakdown(decisions, "setup_type"),
            "recent_decisions": [
                _public_decision(d) for d in decisions[:recent_limit]],
            "warnings": warnings,
            "credits_spent": 0,
            "credits_note": ("Scoring uses stored candles only; "
                             "0 provider credits."),
            "db": self.db.status(),
        }


def _mean(values: list[float]) -> float | None:
    return round(statistics.fmean(values), 3) if values else None


def _rate(numerator: int, denominator: int) -> float | None:
    return round(100.0 * numerator / denominator, 1) \
        if denominator else None


def _aggregate(decisions: list[dict]) -> dict:
    closed = [d for d in decisions if d["outcome"] in CLOSED_OUTCOMES]
    activated_closed = [d for d in closed
                        if d.get("realized_r") is not None]
    return {
        "total_recorded": len(decisions),
        "open": sum(1 for d in decisions if d["outcome"] == "open"),
        "closed": len(closed),
        "not_scored": sum(1 for d in decisions
                          if d["outcome"] == "not_scored"),
        "expired_no_entry": sum(
            1 for d in decisions
            if d["outcome"] == "expired_no_entry"),
        "target": sum(1 for d in closed if d["outcome"] == "target"),
        "stop": sum(1 for d in closed if d["outcome"] == "stop"),
        "expired": sum(1 for d in closed if d["outcome"] == "expired"),
        "directional_accuracy_pct": _rate(
            sum(1 for d in activated_closed if d["realized_r"] > 0),
            len(activated_closed)),
        "directional_sample": len(activated_closed),
        "avg_realized_r": _mean(
            [d["realized_r"] for d in activated_closed]),
        "median_realized_r": (
            round(statistics.median(
                [d["realized_r"] for d in activated_closed]), 3)
            if activated_closed else None),
        "avg_planned_net_rr_tp1": _mean(
            [d["planned_net_rr_tp1"] for d in decisions
             if d.get("planned_net_rr_tp1") is not None]),
        "avg_mfe_r": _mean([d["mfe_r"] for d in closed
                            if d.get("mfe_r") is not None]),
        "avg_mae_r": _mean([d["mae_r"] for d in closed
                            if d.get("mae_r") is not None]),
        "tp1_hit_rate_pct": _rate(
            sum(1 for d in closed if d.get("tp1_hit")), len(closed)),
        "tp2_hit_rate_pct": _rate(
            sum(1 for d in closed if d.get("tp2_hit")), len(closed)),
        "tp3_hit_rate_pct": _rate(
            sum(1 for d in closed if d.get("tp3_hit")), len(closed)),
        "sl_hit_rate_pct": _rate(
            sum(1 for d in closed if d.get("sl_hit")), len(closed)),
        "insufficient_sample": len(closed) < MIN_SAMPLE_OVERALL,
    }


def _breakdown(decisions: list[dict], field: str) -> list[dict]:
    groups: dict[str, list[dict]] = {}
    for decision in decisions:
        key = decision.get(field) or "unknown"
        groups.setdefault(str(key), []).append(decision)
    rows = []
    for key in sorted(groups):
        aggregate = _aggregate(groups[key])
        aggregate["insufficient_sample"] = \
            aggregate["closed"] < MIN_SAMPLE_GROUP
        rows.append({field: key, **aggregate})
    return rows


def _public_decision(d: dict) -> dict:
    return {
        "id": d["id"], "symbol": d["symbol"],
        "asset_class": d["asset_class"], "decision": d["decision"],
        "direction": d["direction"], "setup_type": d["setup_type"],
        "source": d["source"], "simulated": True,
        "created_at": d["created_at"], "last_seen_at": d["last_seen_at"],
        "seen_count": d["seen_count"],
        "primary_timeframe": d["primary_timeframe"],
        "timeframes": d["timeframes"],
        "entry_zone": ({"low": d["entry_low"], "high": d["entry_high"]}
                       if d["entry_low"] is not None else None),
        "entry_reference": d["entry_reference"],
        "stop_loss": d["stop_loss"],
        "take_profits": [d["tp1"], d["tp2"], d["tp3"]],
        "planned_net_rr_tp1": d["planned_net_rr_tp1"],
        "evidence_score": d["evidence_score"],
        "evidence_summary": d["evidence_summary"],
        "reviewer_verdict": d["reviewer_verdict"],
        "outcome": d["outcome"],
        "activated_at": d["activated_at"],
        "closed_at": d["closed_at"],
        "scoring_interval": d["scoring_interval"],
        "subsequent_return_pct": d["subsequent_return_pct"],
        "mfe_r": d["mfe_r"], "mae_r": d["mae_r"],
        "mfe_pct": d["mfe_pct"], "mae_pct": d["mae_pct"],
        "tp1_hit": d["tp1_hit"], "tp2_hit": d["tp2_hit"],
        "tp3_hit": d["tp3_hit"], "sl_hit": d["sl_hit"],
        "realized_r": d["realized_r"],
    }
