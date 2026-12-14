"""Indicator basics (existing calculations, now covered)."""

from app.services.indicators import calculate_indicators, ema, rsi


def candles(closes):
    return [{"open": c, "high": c + 1, "low": c - 1, "close": c} for c in closes]


def test_ema_of_constant_series():
    assert ema([10.0] * 30, 20) == 10.0
    assert ema([10.0] * 10, 20) is None


def test_rsi_rising_series_is_high():
    values = [float(i) for i in range(1, 40)]
    assert rsi(values) == 100.0


def test_calculate_indicators_shape():
    result = calculate_indicators(candles([100.0 + i * 0.5 for i in range(60)]))
    # Pre-Phase-1 fields preserved; Phase 1 fields are a superset.
    assert {"ema_20", "ema_50", "ema_200", "rsi_14",
            "macd", "macd_signal", "atr_14"} <= set(result)
    assert {"ema_100", "macd_histogram", "vwap", "adx_14",
            "relative_volume", "volatility_regime"} <= set(result)
    assert result["ema_20"] is not None
    assert result["ema_200"] is None  # insufficient data, not fabricated
