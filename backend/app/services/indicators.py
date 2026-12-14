"""Series-based technical indicators (Phase 1).

Every indicator is computed locally from provider candles (zero extra
provider credits) and returns a series aligned 1:1 with the input candles:
``None`` during warmup, never a fabricated value. A latest-value snapshot is
derived from the same series so the scalar fields and the chart series can
never disagree.

Conventions (documented because platforms differ):
- EMA(period): seeded with the SMA of the first ``period`` values, first
  output at index ``period - 1``, then ``k = 2 / (period + 1)`` smoothing.
  One shared implementation (``ema_series``) backs EMA 20/50/100/200 and
  the MACD fast/slow/signal lines.
- RSI(14): Wilder smoothing. A perfectly flat series (avg gain = avg
  loss = 0) returns 50.0 (neutral), NOT 100. Gain-only returns 100,
  loss-only returns 0.
- MACD(12, 26, 9): fast/slow are ``ema_series`` outputs; the MACD line
  starts at index 25 (first slow-EMA value); the signal line is an EMA(9)
  over the MACD line seeded with the SMA of its first 9 values, so the
  first signal/histogram value is at index 33.
- ATR(14): Wilder smoothing of true range; first value at index 14
  (mean of the first 14 true ranges, which need 15 candles).
- ADX(14): Wilder +DM/-DM/TR smoothing, DX from the smoothed directional
  indicators, ADX seeded with the SMA of the first 14 DX values. Flat
  series (zero true range) yields ``None`` — trend strength is undefined,
  not zero.
- VWAP: session-anchored. Crypto anchors to the UTC day; US stocks anchor
  to the America/New_York calendar day (the regular session; any
  pre/post-market candles in the feed join that day's anchor). If any
  candle in the current session lacks volume, VWAP for that session is
  ``None`` (unavailable, not estimated). On the 1D timeframe VWAP
  degenerates to the day's typical price and is labelled as such.
- Volume: relative volume = latest volume / mean of the prior 20 volumes
  (latest excluded). Volume trend compares the last-5 mean with the
  prior-20 mean. Up/down split sums volume of up-close vs down-close
  candles over the last 20.
- Volatility regime: ATR as % of close, percentile-ranked against its own
  history in the supplied window (needs >= 30 ATR values).
- Momentum: ROC(10) in percent.
"""

from __future__ import annotations

from datetime import timedelta, timezone
from math import isfinite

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


def _round(value: float | None, digits: int = 8) -> float | None:
    if value is None or not isfinite(value):
        return None
    return round(value, digits)


def _latest(series: list[float | None]) -> float | None:
    for value in reversed(series):
        if value is not None:
            return value
    return None


# ---------------------------------------------------------------------------
# Core series
# ---------------------------------------------------------------------------

def ema_series(values: list[float], period: int) -> list[float | None]:
    """EMA series aligned with `values`; SMA-seeded (see module docstring)."""
    out: list[float | None] = [None] * len(values)
    if period <= 0 or len(values) < period:
        return out
    alpha = 2.0 / (period + 1)
    current = sum(values[:period]) / period
    out[period - 1] = current
    for i in range(period, len(values)):
        current = values[i] * alpha + current * (1.0 - alpha)
        out[i] = current
    return out


def rsi_series(values: list[float], period: int = 14) -> list[float | None]:
    """Wilder RSI series. Flat series -> 50.0 (documented fix; was 100)."""
    out: list[float | None] = [None] * len(values)
    if len(values) <= period:
        return out
    gains = [max(values[i] - values[i - 1], 0.0) for i in range(1, len(values))]
    losses = [max(values[i - 1] - values[i], 0.0) for i in range(1, len(values))]
    avg_gain = sum(gains[:period]) / period
    avg_loss = sum(losses[:period]) / period

    def _rsi(gain: float, loss: float) -> float:
        if loss == 0.0:
            return 50.0 if gain == 0.0 else 100.0
        if gain == 0.0:
            return 0.0
        return 100.0 - 100.0 / (1.0 + gain / loss)

    out[period] = _rsi(avg_gain, avg_loss)
    for i in range(period, len(gains)):
        avg_gain = (avg_gain * (period - 1) + gains[i]) / period
        avg_loss = (avg_loss * (period - 1) + losses[i]) / period
        out[i + 1] = _rsi(avg_gain, avg_loss)
    return out


def true_ranges(highs: list[float], lows: list[float],
                closes: list[float]) -> list[float | None]:
    out: list[float | None] = [None] * len(closes)
    for i in range(1, len(closes)):
        out[i] = max(highs[i] - lows[i],
                     abs(highs[i] - closes[i - 1]),
                     abs(lows[i] - closes[i - 1]))
    return out


def atr_series(highs: list[float], lows: list[float], closes: list[float],
               period: int = 14) -> list[float | None]:
    """Wilder ATR series; first value at index `period`."""
    out: list[float | None] = [None] * len(closes)
    trs = true_ranges(highs, lows, closes)
    if len(closes) <= period:
        return out
    current = sum(tr for tr in trs[1:period + 1] if tr is not None) / period
    out[period] = current
    for i in range(period + 1, len(closes)):
        current = (current * (period - 1) + (trs[i] or 0.0)) / period
        out[i] = current
    return out


def macd_series(values: list[float], fast: int = 12, slow: int = 26,
                signal: int = 9) -> dict[str, list[float | None]]:
    """MACD line/signal/histogram derived from the shared EMA series."""
    fast_ema = ema_series(values, fast)
    slow_ema = ema_series(values, slow)
    line: list[float | None] = [
        (f - s) if (f is not None and s is not None) else None
        for f, s in zip(fast_ema, slow_ema)
    ]
    # Signal = EMA(signal) over the defined MACD values, re-aligned.
    defined = [v for v in line if v is not None]
    signal_defined = ema_series(defined, signal)
    signal_line: list[float | None] = [None] * len(values)
    histogram: list[float | None] = [None] * len(values)
    offset = len(values) - len(defined)
    for j, sig in enumerate(signal_defined):
        if sig is not None:
            signal_line[offset + j] = sig
            histogram[offset + j] = defined[j] - sig
    return {"macd": line, "signal": signal_line, "histogram": histogram}


def adx_series(highs: list[float], lows: list[float], closes: list[float],
               period: int = 14) -> list[float | None]:
    """Wilder ADX series. Genuine ADX (not a proxy); None when undefined."""
    n = len(closes)
    out: list[float | None] = [None] * n
    if n < 2 * period + 1:
        return out
    trs = true_ranges(highs, lows, closes)
    plus_dm = [0.0] * n
    minus_dm = [0.0] * n
    for i in range(1, n):
        up = highs[i] - highs[i - 1]
        down = lows[i - 1] - lows[i]
        plus_dm[i] = up if (up > down and up > 0) else 0.0
        minus_dm[i] = down if (down > up and down > 0) else 0.0

    # Wilder smoothing seeded with the sum of the first `period` values
    # (indices 1..period), first DX at index `period`.
    smooth_tr = sum(trs[1:period + 1])  # type: ignore[arg-type]
    smooth_plus = sum(plus_dm[1:period + 1])
    smooth_minus = sum(minus_dm[1:period + 1])
    dx_values: list[tuple[int, float]] = []

    def _dx() -> float | None:
        if smooth_tr == 0:
            return None
        plus_di = 100.0 * smooth_plus / smooth_tr
        minus_di = 100.0 * smooth_minus / smooth_tr
        total = plus_di + minus_di
        if total == 0:
            return None
        return 100.0 * abs(plus_di - minus_di) / total

    dx = _dx()
    if dx is not None:
        dx_values.append((period, dx))
    for i in range(period + 1, n):
        smooth_tr = smooth_tr - smooth_tr / period + (trs[i] or 0.0)
        smooth_plus = smooth_plus - smooth_plus / period + plus_dm[i]
        smooth_minus = smooth_minus - smooth_minus / period + minus_dm[i]
        dx = _dx()
        if dx is not None:
            dx_values.append((i, dx))

    if len(dx_values) < period:
        return out
    current = sum(v for _, v in dx_values[:period]) / period
    out[dx_values[period - 1][0]] = current
    for idx, value in dx_values[period:]:
        current = (current * (period - 1) + value) / period
        out[idx] = current
    return out


def _session_key(moment, asset_class: str):
    """Anchor date for VWAP: UTC day (crypto) / ET day (stocks)."""
    if asset_class == "stock":
        return moment.astimezone(_ET).date()
    return moment.astimezone(timezone.utc).date()


def vwap_series(candles: list[dict], asset_class: str = "crypto") -> list[float | None]:
    """Session-anchored VWAP. None where the session lacks usable volume."""
    out: list[float | None] = [None] * len(candles)
    current_key = None
    cum_pv = 0.0
    cum_volume = 0.0
    session_broken = False
    for i, candle in enumerate(candles):
        moment = candle.get("datetime")
        if moment is None:
            session_broken = True
            continue
        key = _session_key(moment, asset_class)
        if key != current_key:
            current_key = key
            cum_pv = 0.0
            cum_volume = 0.0
            session_broken = False
        volume = candle.get("volume")
        if volume is None or volume < 0:
            session_broken = True
        if session_broken:
            continue
        typical = (candle["high"] + candle["low"] + candle["close"]) / 3.0
        cum_pv += typical * volume
        cum_volume += volume
        if cum_volume > 0:
            out[i] = cum_pv / cum_volume
    return out


def roc_series(values: list[float], period: int = 10) -> list[float | None]:
    out: list[float | None] = [None] * len(values)
    for i in range(period, len(values)):
        base = values[i - period]
        if base:
            out[i] = (values[i] / base - 1.0) * 100.0
    return out


# ---------------------------------------------------------------------------
# Scalar compatibility wrappers (pre-Phase-1 API, same semantics)
# ---------------------------------------------------------------------------

def ema(values: list[float], period: int) -> float | None:
    return _round(_latest(ema_series(values, period)))


def rsi(values: list[float], period: int = 14) -> float | None:
    return _round(_latest(rsi_series(values, period)), 4)


def atr(highs: list[float], lows: list[float], closes: list[float],
        period: int = 14) -> float | None:
    return _round(_latest(atr_series(highs, lows, closes, period)))


def macd(values: list[float]):
    series = macd_series(values)
    line, signal = _latest(series["macd"]), _latest(series["signal"])
    if line is None or signal is None:
        return None, None
    return _round(line), _round(signal)


# ---------------------------------------------------------------------------
# Snapshot + full series bundle
# ---------------------------------------------------------------------------

def _volume_analysis(candles: list[dict]) -> dict:
    volumes = [c.get("volume") for c in candles]
    result = {
        "relative_volume": None,
        "volume_trend": None,          # "rising" | "falling" | "flat"
        "volume_trend_ratio": None,    # last-5 mean / prior-20 mean
        "up_volume_share_pct": None,   # last 20 candles
        "down_volume_share_pct": None,
    }
    if len(volumes) < 21 or any(v is None for v in volumes[-21:]):
        return result
    prior20 = volumes[-21:-1]
    avg20 = sum(prior20) / 20.0
    if avg20 > 0:
        result["relative_volume"] = _round(volumes[-1] / avg20, 4)
        last5 = sum(volumes[-5:]) / 5.0
        ratio = last5 / avg20
        result["volume_trend_ratio"] = _round(ratio, 4)
        result["volume_trend"] = (
            "rising" if ratio >= 1.15 else "falling" if ratio <= 0.85 else "flat")
    up = down = 0.0
    for candle in candles[-20:]:
        if candle["close"] >= candle["open"]:
            up += candle.get("volume") or 0.0
        else:
            down += candle.get("volume") or 0.0
    total = up + down
    if total > 0:
        result["up_volume_share_pct"] = _round(100.0 * up / total, 2)
        result["down_volume_share_pct"] = _round(100.0 * down / total, 2)
    return result


def _trend_strength(closes, ema20, ema50, ema100, ema200, adx, atr_value) -> dict:
    """EMA alignment + EMA20 slope (ATR-normalised) + genuine ADX."""
    latest = {
        "ema_20": _latest(ema20), "ema_50": _latest(ema50),
        "ema_100": _latest(ema100), "ema_200": _latest(ema200),
    }
    alignment = None
    present = [v for v in latest.values() if v is not None]
    if len(present) >= 2:
        ordered = [latest[k] for k in ("ema_20", "ema_50", "ema_100", "ema_200")
                   if latest[k] is not None]
        if all(a > b for a, b in zip(ordered, ordered[1:])):
            alignment = "bullish"
        elif all(a < b for a, b in zip(ordered, ordered[1:])):
            alignment = "bearish"
        else:
            alignment = "mixed"
    slope_atr = None
    defined20 = [v for v in ema20 if v is not None]
    if len(defined20) >= 6 and atr_value:
        slope_atr = _round((defined20[-1] - defined20[-6]) / 5.0 / atr_value, 4)
    adx_value = _latest(adx)
    if adx_value is None:
        strength = None
    elif adx_value >= 40:
        strength = "very_strong"
    elif adx_value >= 25:
        strength = "strong"
    elif adx_value >= 20:
        strength = "developing"
    else:
        strength = "weak_or_ranging"
    return {
        "ema_alignment": alignment,
        "ema20_slope_atr_per_candle": slope_atr,
        "adx_14": _round(adx_value, 2),
        "trend_strength": strength,
    }


def _volatility_regime(closes, atr_values) -> dict:
    atr_pct_series = [
        (a / c * 100.0) if (a is not None and c) else None
        for a, c in zip(atr_values, closes)
    ]
    history = [v for v in atr_pct_series if v is not None]
    latest = history[-1] if history else None
    percentile = None
    regime = None
    if latest is not None and len(history) >= 30:
        window = history[-250:]
        percentile = _round(
            100.0 * sum(1 for v in window if v <= latest) / len(window), 1)
        if percentile >= 90:
            regime = "extreme"
        elif percentile >= 75:
            regime = "elevated"
        elif percentile <= 25:
            regime = "low"
        else:
            regime = "normal"
    return {
        "atr_pct": _round(latest, 4),
        "atr_percentile": percentile,
        "volatility_regime": regime,
    }


def indicator_bundle(candles: list[dict], asset_class: str = "crypto",
                     interval: str = "15m") -> dict:
    """Full series bundle + latest snapshot for one candle series."""
    closes = [c["close"] for c in candles]
    highs = [c["high"] for c in candles]
    lows = [c["low"] for c in candles]

    ema20 = ema_series(closes, 20)
    ema50 = ema_series(closes, 50)
    ema100 = ema_series(closes, 100)
    ema200 = ema_series(closes, 200)
    rsi_values = rsi_series(closes, 14)
    macd_values = macd_series(closes)
    atr_values = atr_series(highs, lows, closes, 14)
    adx_values = adx_series(highs, lows, closes, 14)
    vwap_values = vwap_series(candles, asset_class)
    roc10 = roc_series(closes, 10)

    atr_latest = _latest(atr_values)
    snapshot = {
        # Pre-Phase-1 scalar fields (unchanged names/semantics).
        "ema_20": _round(_latest(ema20)),
        "ema_50": _round(_latest(ema50)),
        "ema_200": _round(_latest(ema200)),
        "rsi_14": _round(_latest(rsi_values), 4),
        "macd": _round(_latest(macd_values["macd"])),
        "macd_signal": _round(_latest(macd_values["signal"])),
        "atr_14": _round(atr_latest),
        # Phase 1 additions.
        "ema_100": _round(_latest(ema100)),
        "macd_histogram": _round(_latest(macd_values["histogram"])),
        "vwap": _round(_latest(vwap_values)),
        "vwap_note": (
            "1D VWAP degenerates to the daily typical price."
            if interval == "1D" else
            "Session-anchored VWAP (UTC day crypto / US session stocks)."
            if _latest(vwap_values) is not None else
            "VWAP unavailable: session volume missing."
        ),
        "roc_10_pct": _round(_latest(roc10), 4),
        **_volume_analysis(candles),
        **_trend_strength(closes, ema20, ema50, ema100, ema200,
                          adx_values, atr_latest),
        **_volatility_regime(closes, atr_values),
    }
    series = {
        "ema_20": [_round(v) for v in ema20],
        "ema_50": [_round(v) for v in ema50],
        "ema_100": [_round(v) for v in ema100],
        "ema_200": [_round(v) for v in ema200],
        "rsi_14": [_round(v, 4) for v in rsi_values],
        "macd": [_round(v) for v in macd_values["macd"]],
        "macd_signal": [_round(v) for v in macd_values["signal"]],
        "macd_histogram": [_round(v) for v in macd_values["histogram"]],
        "atr_14": [_round(v) for v in atr_values],
        "adx_14": [_round(v, 2) for v in adx_values],
        "vwap": [_round(v) for v in vwap_values],
        "roc_10_pct": [_round(v, 4) for v in roc10],
    }
    return {"snapshot": snapshot, "series": series,
            "timestamps": [c.get("datetime") for c in candles]}


def calculate_indicators(candles: list[dict], asset_class: str = "crypto",
                         interval: str = "15m") -> dict:
    """Latest indicator snapshot (superset of the pre-Phase-1 fields)."""
    return indicator_bundle(candles, asset_class, interval)["snapshot"]
