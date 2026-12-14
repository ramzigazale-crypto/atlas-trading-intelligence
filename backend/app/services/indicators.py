from math import isfinite

def ema(values: list[float], period: int) -> float | None:
    if len(values) < period:
        return None
    alpha = 2 / (period + 1)
    current = sum(values[:period]) / period
    for value in values[period:]:
        current = value * alpha + current * (1 - alpha)
    return round(current, 8) if isfinite(current) else None

def rsi(values: list[float], period: int = 14) -> float | None:
    if len(values) <= period:
        return None
    gains, losses = [], []
    for previous, current in zip(values[:-1], values[1:]):
        change = current - previous
        gains.append(max(change, 0))
        losses.append(max(-change, 0))
    avg_gain = sum(gains[:period]) / period
    avg_loss = sum(losses[:period]) / period
    for gain, loss in zip(gains[period:], losses[period:]):
        avg_gain = (avg_gain * (period - 1) + gain) / period
        avg_loss = (avg_loss * (period - 1) + loss) / period
    if avg_loss == 0:
        return 100.0
    return round(100 - (100 / (1 + avg_gain / avg_loss)), 4)

def atr(highs: list[float], lows: list[float], closes: list[float], period: int = 14) -> float | None:
    if len(closes) <= period:
        return None
    true_ranges = []
    for i in range(1, len(closes)):
        true_ranges.append(max(
            highs[i] - lows[i],
            abs(highs[i] - closes[i - 1]),
            abs(lows[i] - closes[i - 1]),
        ))
    if len(true_ranges) < period:
        return None
    value = sum(true_ranges[:period]) / period
    for tr in true_ranges[period:]:
        value = (value * (period - 1) + tr) / period
    return round(value, 8)

def macd(values: list[float]):
    if len(values) < 35:
        return None, None
    # Build the MACD series so the signal line is calculated over actual historical MACD values.
    fast_alpha, slow_alpha = 2 / 13, 2 / 27
    fast = sum(values[:12]) / 12
    slow = sum(values[:26]) / 26
    series = []
    for i, value in enumerate(values):
        if i >= 12:
            fast = value * fast_alpha + fast * (1 - fast_alpha)
        if i >= 26:
            slow = value * slow_alpha + slow * (1 - slow_alpha)
            series.append(fast - slow)
    if len(series) < 9:
        return None, None
    signal = sum(series[:9]) / 9
    alpha = 2 / 10
    for value in series[9:]:
        signal = value * alpha + signal * (1 - alpha)
    return round(series[-1], 8), round(signal, 8)

def calculate_indicators(candles: list[dict]):
    closes = [c["close"] for c in candles]
    highs = [c["high"] for c in candles]
    lows = [c["low"] for c in candles]
    macd_value, signal_value = macd(closes)
    return {
        "ema_20": ema(closes, 20),
        "ema_50": ema(closes, 50),
        "ema_200": ema(closes, 200),
        "rsi_14": rsi(closes),
        "macd": macd_value,
        "macd_signal": signal_value,
        "atr_14": atr(highs, lows, closes),
    }
