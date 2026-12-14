"""Historical pattern intelligence (Phase 3).

Candle history lives in the SQLite store (app/db.py), populated from
every provider fetch by the market layer at no extra credit cost, and
seeded explicitly with one large pull per asset/interval
(outputsize=5000 daily = 1 credit/asset, 12 for the universe; 4h is
an optional second pull). Seeding is never automatic on page load:
it runs only via ``?seed=true`` / the seed endpoint, at BACKGROUND
priority, inside per-run + daily seed budgets and the provider minute
reserve, and is idempotent (skipped when seeded within 7 days unless
forced). Deferred reasons are explicit, like the scanner.

Analog matching (stored daily candles; 4h too when enough is stored):
current window (20 or 60 candles) vs historical windows that do not
overlap it, sampled every window//4 candles, top matches separated by
>= window//2. Similarity 0-1, documented formula:

    similarity = 0.45*path + 0.20*trend + 0.15*volatility
               + 0.10*rsi + 0.10*structure

- path: exp(-RMSE) of z-normalized closes (shape, scale-free)
- trend: exp(-|total_return_a - total_return_b| / 0.05)
- volatility: exp(-|ln(ATR%_a / ATR%_b)|), ATR% = mean true range %
- rsi: 1 - |RSI_a - RSI_b| / 100 (RSI at window end)
- structure: 1 same state, 0.3 if one is range, else 0; state from
  EMA20 vs EMA50 + price vs EMA20 (uptrend/downtrend/range)

Forward outcomes per match over 5/10/20 candles: return %, MFE %
(max high vs window-end close), MAE % (min low, signed negative).
Aggregates over the top matches are labelled *observed sample* with
the sample size always shown (median return, % positive, median
MFE/MAE). Important differences (volatility ratio, RSI regime gap,
structure/trend mismatch) are flagged per match. Seasonal comparison
shows the same calendar window in prior years when daily data exists.
Insufficient history returns an explicit state with the stored count
and seeding instructions. No certainty language anywhere: analogs are
observed history, not a forecast.
"""

from __future__ import annotations

import math
import statistics
from datetime import datetime, timedelta, timezone

from app.core.quota import BACKGROUND_RESERVE, PRIORITY_BACKGROUND
from app.core.universe import ASSETS
from app.db import AtlasDB
from app.providers.twelve_data import MarketProviderError, ProviderNotConfigured
from app.services.indicators import ema_series, rsi_series

SEED_OUTPUTSIZE = 5000
SEED_FRESH_DAYS = 7
FORWARD_HORIZONS = (5, 10, 20)
TOP_MATCHES = 10
SIMILARITY_WEIGHTS = {
    "path": 0.45, "trend": 0.20, "volatility": 0.15,
    "rsi": 0.10, "structure": 0.10,
}
CAVEAT = ("Observed historical analogs from stored candles only. "
          "Similarity is a shape/regime score, not a probability; "
          "past windows do not predict the next move. Sample sizes "
          "are shown with every aggregate.")


# ---------------------------------------------------------------------------
# Pure analog matching (unit-tested on synthetic stored history)
# ---------------------------------------------------------------------------

def _window_features(candles: list[dict], end: int, window: int,
                     rsi_values: list, ema20: list, ema50: list) -> dict:
    segment = candles[end - window + 1:end + 1]
    closes = [c["close"] for c in segment]
    mean = statistics.fmean(closes)
    std = statistics.pstdev(closes) or 1e-9
    path = [(c - mean) / std for c in closes]
    true_ranges = []
    for i in range(max(1, end - window + 1), end + 1):
        candle, prev = candles[i], candles[i - 1]
        true_ranges.append(max(
            candle["high"] - candle["low"],
            abs(candle["high"] - prev["close"]),
            abs(candle["low"] - prev["close"])) / candle["close"] * 100.0)
    atr_pct = statistics.fmean(true_ranges) if true_ranges else 0.0
    rsi_value = rsi_values[end] if end < len(rsi_values) else None
    price = closes[-1]
    e20 = ema20[end] if end < len(ema20) else None
    e50 = ema50[end] if end < len(ema50) else None
    if e20 is not None and e50 is not None and price > e20 > e50:
        structure = "uptrend"
    elif e20 is not None and e50 is not None and price < e20 < e50:
        structure = "downtrend"
    else:
        structure = "range"
    return {
        "path": path,
        "total_return_pct": round(
            100.0 * (closes[-1] - closes[0]) / closes[0], 3)
        if closes[0] else 0.0,
        "atr_pct": round(atr_pct, 4),
        "rsi": round(rsi_value, 1) if rsi_value is not None else None,
        "structure": structure,
        "end_close": price,
        "start_at": segment[0]["datetime"],
        "end_at": segment[-1]["datetime"],
    }


def similarity(current: dict, candidate: dict) -> tuple[float, dict]:
    rmse = math.sqrt(statistics.fmean(
        [(a - b) ** 2 for a, b in zip(current["path"],
                                      candidate["path"])]))
    path_sim = math.exp(-rmse)
    trend_sim = math.exp(
        -abs(current["total_return_pct"]
             - candidate["total_return_pct"]) / 5.0)
    if current["atr_pct"] > 0 and candidate["atr_pct"] > 0:
        vol_sim = math.exp(-abs(math.log(
            current["atr_pct"] / candidate["atr_pct"])))
    else:
        vol_sim = 0.5
    if current["rsi"] is not None and candidate["rsi"] is not None:
        rsi_sim = 1.0 - abs(current["rsi"] - candidate["rsi"]) / 100.0
    else:
        rsi_sim = 0.5
    if current["structure"] == candidate["structure"]:
        structure_sim = 1.0
    elif "range" in (current["structure"], candidate["structure"]):
        structure_sim = 0.3
    else:
        structure_sim = 0.0
    parts = {
        "path": round(path_sim, 3), "trend": round(trend_sim, 3),
        "volatility": round(vol_sim, 3), "rsi": round(rsi_sim, 3),
        "structure": round(structure_sim, 3),
    }
    total = sum(SIMILARITY_WEIGHTS[k] * v for k, v in parts.items())
    return round(total, 3), parts


def _forward_outcomes(candles: list[dict], end: int) -> dict:
    base = candles[end]["close"]
    outcomes = {}
    for horizon in FORWARD_HORIZONS:
        future = candles[end + 1:end + 1 + horizon]
        if len(future) < horizon or not base:
            outcomes[str(horizon)] = None
            continue
        outcomes[str(horizon)] = {
            "return_pct": round(
                100.0 * (future[-1]["close"] - base) / base, 3),
            "mfe_pct": round(
                100.0 * (max(c["high"] for c in future) - base)
                / base, 3),
            "mae_pct": round(
                100.0 * (min(c["low"] for c in future) - base)
                / base, 3),
        }
    return outcomes


def _differences(current: dict, candidate: dict) -> list[str]:
    differences = []
    if current["atr_pct"] > 0 and candidate["atr_pct"] > 0:
        ratio = candidate["atr_pct"] / current["atr_pct"]
        if ratio > 1.5 or ratio < 0.67:
            differences.append(
                f"volatility mismatch: analog ATR% "
                f"{candidate['atr_pct']} vs current "
                f"{current['atr_pct']} ({ratio:.1f}x)")
    if current["rsi"] is not None and candidate["rsi"] is not None \
            and abs(current["rsi"] - candidate["rsi"]) > 20:
        differences.append(
            f"RSI regime differs: analog {candidate['rsi']} vs "
            f"current {current['rsi']}")
    if current["structure"] != candidate["structure"]:
        differences.append(
            f"structure differs: analog {candidate['structure']} vs "
            f"current {current['structure']}")
    if (current["total_return_pct"] > 0) != \
            (candidate["total_return_pct"] > 0):
        differences.append(
            f"window trend sign differs: analog "
            f"{candidate['total_return_pct']}% vs current "
            f"{current['total_return_pct']}%")
    return differences


def _aggregate(matches: list[dict]) -> dict:
    aggregate = {}
    for horizon in FORWARD_HORIZONS:
        rows = [m["forward"][str(horizon)] for m in matches
                if m["forward"].get(str(horizon))]
        if not rows:
            aggregate[str(horizon)] = {"sample_size": 0}
            continue
        returns = [r["return_pct"] for r in rows]
        aggregate[str(horizon)] = {
            "sample_size": len(rows),
            "median_return_pct": round(statistics.median(returns), 3),
            "pct_positive": round(
                100.0 * sum(1 for r in returns if r > 0) / len(returns),
                1),
            "median_mfe_pct": round(statistics.median(
                [r["mfe_pct"] for r in rows]), 3),
            "median_mae_pct": round(statistics.median(
                [r["mae_pct"] for r in rows]), 3),
            "label": "observed sample (not a probability)",
        }
    return aggregate


def _seasonal(candles: list[dict], window: int) -> list[dict]:
    """Same calendar window in prior years (daily series)."""
    if not candles:
        return []
    latest = candles[-1]["datetime"]
    by_date = {c["datetime"].date(): i for i, c in enumerate(candles)}
    rows = []
    for years_back in range(1, 11):
        try:
            target = latest.replace(year=latest.year - years_back)
        except ValueError:  # Feb 29
            target = latest.replace(year=latest.year - years_back,
                                    day=28)
        best = None
        for offset in range(-5, 6):
            index = by_date.get((target + timedelta(days=offset)).date())
            if index is not None:
                best = index
                break
        if best is None or best - window + 1 < 0:
            continue
        start_close = candles[best - window + 1]["close"]
        end_close = candles[best]["close"]
        forward = _forward_outcomes(candles, best)["20"]
        rows.append({
            "year": target.year,
            "window_end_at": candles[best]["datetime"],
            "window_return_pct": round(
                100.0 * (end_close - start_close) / start_close, 3)
            if start_close else None,
            "forward_20": forward,
        })
    return rows


def min_history(window: int) -> int:
    """Minimum stored candles for a meaningful analog search: the
    current window plus at least ~2 windows of comparable history."""
    return window * 3


def analog_report(candles: list[dict], interval: str,
                  window: int = 60) -> dict:
    """Analog matches for one stored series (pure; no I/O)."""
    count = len(candles)
    base = {
        "interval": interval,
        "window": window,
        "stored_candles": count,
        "earliest_at": candles[0]["datetime"] if candles else None,
        "latest_at": candles[-1]["datetime"] if candles else None,
        "similarity_formula": (
            "0.45*path(z-normalized closes, exp(-RMSE)) + "
            "0.20*trend + 0.15*volatility(ATR%) + 0.10*RSI + "
            "0.10*structure"),
        "caveat": CAVEAT,
    }
    if count < min_history(window):
        return {
            **base,
            "status": "insufficient_history",
            "comparable_windows": 0,
            "matches": [],
            "aggregate": {},
            "seasonal": [],
            "note": (
                f"Only {count} stored {interval} candles; analog "
                f"matching needs >= {min_history(window)} for a "
                f"{window}-candle window. Seed history (1 credit per "
                "asset/interval) or let the store accumulate from "
                "normal analysis/scanner fetches."),
        }
    closes = [c["close"] for c in candles]
    rsi_values = rsi_series(closes)
    ema20 = ema_series(closes, 20)
    ema50 = ema_series(closes, 50)
    current_end = count - 1
    current = _window_features(candles, current_end, window,
                               rsi_values, ema20, ema50)
    current_start = current_end - window + 1
    stride = max(1, window // 4)
    candidates = []
    end = window - 1
    while end < current_start:  # never overlap the current window
        features = _window_features(candles, end, window,
                                    rsi_values, ema20, ema50)
        score, parts = similarity(current, features)
        candidates.append((score, end, features, parts))
        end += stride
    candidates.sort(key=lambda item: -item[0])
    matches: list[dict] = []
    chosen_ends: list[int] = []
    for score, end, features, parts in candidates:
        if any(abs(end - chosen) < window // 2
               for chosen in chosen_ends):
            continue
        chosen_ends.append(end)
        matches.append({
            "similarity": score,
            "similarity_parts": parts,
            "window_start_at": features["start_at"],
            "window_end_at": features["end_at"],
            "window_return_pct": features["total_return_pct"],
            "atr_pct": features["atr_pct"],
            "rsi": features["rsi"],
            "structure": features["structure"],
            "differences": _differences(current, features),
            "forward": _forward_outcomes(candles, end),
        })
        if len(matches) >= TOP_MATCHES:
            break
    return {
        **base,
        "status": "ok",
        "comparable_windows": len(candidates),
        "current_window": {
            "start_at": current["start_at"],
            "end_at": current["end_at"],
            "return_pct": current["total_return_pct"],
            "atr_pct": current["atr_pct"],
            "rsi": current["rsi"],
            "structure": current["structure"],
            "end_close": current["end_close"],
        },
        "matches": matches,
        "aggregate": _aggregate(matches),
        "seasonal": _seasonal(candles, window)
        if interval == "1D" else [],
        "note": (f"{len(matches)} closest of {len(candidates)} "
                 "comparable non-overlapping windows; aggregates are "
                 "the observed sample, not a forecast."),
    }


# ---------------------------------------------------------------------------
# Seeding + endpoint payloads
# ---------------------------------------------------------------------------

class HistoryService:
    def __init__(self, db: AtlasDB, run_budget: int = 12,
                 daily_budget: int = 24, clock=None):
        self.db = db
        self.run_budget = max(0, run_budget)
        self.daily_budget = max(0, daily_budget)
        self._clock = clock or (lambda: datetime.now(timezone.utc))

    def _seed_ledger_key(self) -> str:
        return f"seed_credits:{self._clock().strftime('%Y-%m-%d')}"

    def seed_used_today(self) -> int:
        raw = self.db.meta_get(self._seed_ledger_key())
        try:
            return int(raw) if raw else 0
        except ValueError:
            return 0

    def budget_snapshot(self) -> dict:
        used = self.seed_used_today()
        return {
            "run_budget_credits": self.run_budget,
            "daily_budget_credits": self.daily_budget,
            "daily_used_credits": used,
            "daily_remaining_credits": max(0, self.daily_budget - used),
            "seed_cost_per_asset_interval_credits": 1,
            "seed_outputsize": SEED_OUTPUTSIZE,
            "idempotent_skip_days": SEED_FRESH_DAYS,
        }

    async def seed(self, market, targets: list[tuple[str, str, str]],
                   force: bool = False) -> dict:
        """Budgeted seeding for [(symbol, asset_class, interval)].

        One provider pull (outputsize=5000, 1 credit) per target that
        is not already freshly seeded; stops with an explicit deferred
        reason on run/daily budget, minute reserve, quota, or provider
        errors. Credits counted from the quota ledger delta."""
        now = self._clock()
        info = {
            "requested": True, "performed": False, "credits_spent": 0,
            "seeded": [], "skipped": [], "deferred": [],
            "deferred_reason": None, "errors": [],
        }
        if not getattr(market.provider, "configured", True):
            info["deferred_reason"] = "provider_not_configured"
            info["deferred"] = [f"{s}:{i}" for s, _, i in targets]
            return info
        spent = 0
        for symbol, asset_class, interval in targets:
            label = f"{symbol}:{interval}"
            state = self.db.seed_state(symbol, asset_class, interval)
            if state and not force and (
                    now - state["seeded_at"]).days < SEED_FRESH_DAYS:
                info["skipped"].append({
                    "target": label,
                    "reason": f"seeded {state['seeded_at'].date()} "
                              f"(<{SEED_FRESH_DAYS} days ago); "
                              "force=true re-seeds",
                    "candles_stored": state["candles_stored"],
                })
                continue
            if spent >= self.run_budget:
                info["deferred_reason"] = "seed_run_budget_exhausted"
                info["deferred"].append(label)
                continue
            if self.seed_used_today() >= self.daily_budget:
                info["deferred_reason"] = "seed_daily_budget_exhausted"
                info["deferred"].append(label)
                continue
            snap = market.quota.snapshot()
            if snap["credits_remaining_day"] <= 0:
                info["deferred_reason"] = "quota_day_exhausted"
                info["deferred"].append(label)
                continue
            if snap["credits_remaining_minute"] <= BACKGROUND_RESERVE:
                info["deferred_reason"] = "quota_minute_reserve"
                info["deferred"].append(label)
                continue
            before = snap["credits_used_day"]
            try:
                series = await market.get_candles(
                    symbol, asset_class, interval, SEED_OUTPUTSIZE,
                    priority=PRIORITY_BACKGROUND, max_retries=0)
                stored = self.db.candle_stats(
                    symbol, asset_class, interval)["count"]
                delta = max(0, market.quota.snapshot()
                            ["credits_used_day"] - before)
                self.db.record_seed(symbol, asset_class, interval,
                                    self._clock(), stored, delta)
                info["seeded"].append({
                    "target": label,
                    "candles_returned": len(series["candles"]),
                    "candles_stored_total": stored,
                    "credits": delta,
                })
            except ProviderNotConfigured:
                info["deferred_reason"] = "provider_not_configured"
                info["deferred"].append(label)
                break
            except MarketProviderError as exc:
                info["errors"].append({
                    "target": label, "code": exc.code,
                    "message": str(exc)})
                if exc.code == "PROVIDER_RATE_LIMITED":
                    info["deferred_reason"] = "provider_rate_limited"
                    break
                continue
            except Exception as exc:  # quota exhausted etc.
                info["deferred_reason"] = getattr(
                    exc, "code", type(exc).__name__)
                info["deferred"].append(label)
                break
            finally:
                delta = max(0, market.quota.snapshot()
                            ["credits_used_day"] - before)
                spent += delta
                if delta:
                    self.db.meta_set(
                        self._seed_ledger_key(),
                        str(self.seed_used_today() + delta))
        info["credits_spent"] = spent
        info["performed"] = bool(info["seeded"])
        info["budget"] = self.budget_snapshot()
        return info

    async def seed_all(self, market, intervals: list[str],
                       force: bool = False) -> dict:
        targets = [(symbol, asset_class, interval)
                   for interval in intervals
                   for symbol, asset_class, _ in ASSETS]
        return await self.seed(market, targets, force=force)

    def patterns(self, symbol: str, asset_class: str,
                 window: int = 60, include_4h: bool = True) -> dict:
        """Cache/store-only analog payload (0 credits)."""
        symbol = symbol.upper()
        daily = self.db.get_candles(symbol, asset_class, "1D")
        report = {
            "symbol": symbol,
            "asset_class": asset_class,
            "generated_at": self._clock(),
            "window": window,
            "daily": analog_report(daily, "1D", window),
            "stored_intervals": self.db.stored_intervals(
                symbol, asset_class),
            "seed_state": {
                interval: self.db.seed_state(symbol, asset_class,
                                             interval)
                for interval in ("1D", "4h")
            },
            "seed_budget": self.budget_snapshot(),
            "credits_spent": 0,
            "credits_note": ("Store-only analog matching; 0 provider "
                             "credits. Seeding costs 1 credit per "
                             "asset/interval when explicitly requested."),
            "db": self.db.status(),
        }
        if include_4h:
            four_hour = self.db.get_candles(symbol, asset_class, "4h")
            report["four_hour"] = analog_report(four_hour, "4h", window)
        return report
