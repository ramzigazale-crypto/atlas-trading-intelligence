"""Phase 1 indicator series: known-value synthetic fixtures.

All data here is synthetic TEST data with hand-verifiable expectations.
"""

from datetime import datetime, timedelta, timezone

from app.services.indicators import (
    adx_series, atr, atr_series, ema_series, indicator_bundle, macd,
    macd_series, roc_series, rsi, rsi_series, vwap_series,
)

T0 = datetime(2026, 12, 14, tzinfo=timezone.utc)


def candles_from_closes(closes, volume=1000.0, step_minutes=15):
    return [{
        "datetime": T0 + timedelta(minutes=step_minutes * i),
        "open": c, "high": c + 1, "low": c - 1, "close": c,
        "volume": volume, "complete": True,
    } for i, c in enumerate(closes)]


def test_ema_series_known_values_and_warmup():
    # SMA seed (1+2+3)/3=2 at index 2, alpha=0.5: 2->3->4.
    assert ema_series([1, 2, 3, 4, 5], 3) == [None, None, 2.0, 3.0, 4.0]
    # Constant series stays constant; insufficient data is None.
    assert ema_series([10.0] * 30, 20)[-1] == 10.0
    assert ema_series([10.0] * 10, 20) == [None] * 10


def test_rsi_flat_is_50_not_100():
    assert rsi([10.0] * 30) == 50.0
    assert rsi([float(i) for i in range(40)]) == 100.0       # gain only
    assert rsi([float(40 - i) for i in range(40)]) == 0.0    # loss only
    # Alternating +1/-1: avg gain == avg loss -> 50.
    alternating = [100.0 + (i % 2) for i in range(40)]
    assert abs(rsi(alternating) - 50.0) < 5.0
    series = rsi_series([float(i) for i in range(40)])
    assert series[:14] == [None] * 14 and series[14] == 100.0


def test_atr_known_value():
    # Every candle range 2, no gaps -> true range 2 -> ATR 2.
    closes = [10.0] * 30
    assert atr([11.0] * 30, [9.0] * 30, closes) == 2.0
    series = atr_series([11.0] * 30, [9.0] * 30, closes)
    assert series[:14] == [None] * 14 and series[14] == 2.0


def test_macd_constant_and_linear():
    assert macd([10.0] * 60) == (0.0, 0.0)
    # Slope-1 line: EMA12 lags 5.5, EMA26 lags 12.5 -> MACD -> 7.0.
    values = [float(i) for i in range(300)]
    series = macd_series(values)
    assert series["macd"][24] is None and series["macd"][25] is not None
    assert series["signal"][32] is None and series["signal"][33] is not None
    assert abs(series["macd"][-1] - 7.0) < 0.01
    assert abs(series["histogram"][-1]) < 0.01


def test_vwap_session_anchor_crypto_and_reset():
    day1 = [
        {"datetime": T0, "open": 10, "high": 11, "low": 9, "close": 10,
         "volume": 100},                                   # typical 10
        {"datetime": T0 + timedelta(minutes=15), "open": 20, "high": 21,
         "low": 19, "close": 20, "volume": 300},           # typical 20
        {"datetime": T0 + timedelta(days=1), "open": 30, "high": 31,
         "low": 29, "close": 30, "volume": 50},            # new UTC day
    ]
    result = vwap_series(day1, "crypto")
    assert result[0] == 10.0
    assert result[1] == 17.5          # (10*100 + 20*300) / 400
    assert result[2] == 30.0          # anchor reset


def test_vwap_missing_volume_is_none_not_estimated():
    rows = candles_from_closes([10.0, 11.0, 12.0])
    rows[1]["volume"] = None
    result = vwap_series(rows, "crypto")
    assert result[0] is not None
    assert result[1] is None and result[2] is None  # session broken


def test_adx_trend_vs_flat():
    closes = [100.0 + i * 0.5 for i in range(80)]
    trending = adx_series([c + 1 for c in closes], [c - 1 for c in closes],
                          closes)
    assert trending[-1] is not None and trending[-1] > 25
    flat = adx_series([11.0] * 80, [9.0] * 80, [10.0] * 80)
    assert flat[-1] is None  # undefined, not faked as 0


def test_roc_known_value():
    values = [100.0] * 10 + [110.0]
    assert abs(roc_series(values, 10)[-1] - 10.0) < 1e-9


def test_bundle_series_alignment_and_snapshot():
    closes = [100.0 + i * 0.25 for i in range(260)]
    bundle = indicator_bundle(candles_from_closes(closes), "crypto", "15m")
    for name, series in bundle["series"].items():
        assert len(series) == 260, name
    assert bundle["series"]["ema_200"][198] is None
    assert bundle["series"]["ema_200"][199] is not None
    snap = bundle["snapshot"]
    assert snap["ema_100"] is not None
    assert snap["ema_alignment"] == "bullish"
    assert snap["vwap"] is not None
    assert snap["relative_volume"] == 1.0  # constant volume


def test_volume_analysis_relative_and_split():
    rows = candles_from_closes([100.0] * 25)
    for row in rows:
        row["volume"] = 100.0
        row["open"] = row["close"]  # up-close (close >= open)
    rows[-1]["volume"] = 250.0
    snap = indicator_bundle(rows, "crypto", "15m")["snapshot"]
    assert snap["relative_volume"] == 2.5
    assert snap["up_volume_share_pct"] == 100.0
    assert snap["down_volume_share_pct"] == 0.0
    assert snap["volume_trend"] in ("rising", "flat")


def test_volatility_percentile_bounds():
    # Range widens steadily -> latest ATR% near top of own history.
    rows = []
    for i in range(120):
        width = 0.5 + i * 0.05
        rows.append({"datetime": T0 + timedelta(minutes=15 * i),
                     "open": 100.0, "high": 100.0 + width,
                     "low": 100.0 - width, "close": 100.0,
                     "volume": 1000.0, "complete": True})
    snap = indicator_bundle(rows, "crypto", "15m")["snapshot"]
    assert snap["atr_percentile"] is not None
    assert snap["atr_percentile"] >= 90
    assert snap["volatility_regime"] == "extreme"
