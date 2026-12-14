"""Phase 1 structure/SMC detectors: labelled synthetic fixtures.

Each fixture is constructed to meet (or deliberately not meet) the
documented rule in services/structure.py. Synthetic TEST data only.
"""

from datetime import datetime, timedelta, timezone

from app.services.structure import detect_structure, swing_points

T0 = datetime(2026, 12, 14, tzinfo=timezone.utc)


def path(closes, start=0):
    """Candles from a close path with unique turning-point wicks."""
    rows = []
    prev = closes[0]
    for i, close in enumerate(closes):
        open_ = close - 0.2 if close >= prev else close + 0.2
        rows.append({
            "datetime": T0 + timedelta(minutes=15 * (start + i)),
            "open": open_, "high": max(open_, close) + 0.3,
            "low": min(open_, close) - 0.3, "close": close,
            "volume": 1000.0, "complete": True,
        })
        prev = close
    return rows


def extra(candles, open_, high, low, close):
    candles.append({
        "datetime": T0 + timedelta(minutes=15 * len(candles)),
        "open": open_, "high": high, "low": low, "close": close,
        "volume": 1000.0, "complete": True,
    })
    return candles


def by_type(result, type_):
    return [d for d in result["detections"] if d["type"] == type_]


def test_swing_points_fractal():
    candles = path([100, 101, 102, 103, 102, 101, 102, 103])
    swings = swing_points(candles, strength=2)
    kinds = {(s["index"], s["kind"]) for s in swings}
    assert (3, "high") in kinds
    assert (5, "low") in kinds


def test_bos_in_uptrend():
    candles = path([100, 101, 102, 103, 102, 101.5, 102.5, 103.5, 104.5,
                    103.5, 103, 104, 105, 106, 107])
    result = detect_structure(candles, "15m")
    bos = by_type(result, "bos")
    assert bos and bos[0]["direction"] == "bullish"
    assert result["summary"]["trend"] == "bullish"
    # Detection contract: level, invalidation, timeframe, evidence.
    assert bos[0]["invalidation"]["price"] == bos[0]["level"]
    assert bos[0]["timeframe"] == "15m"
    assert "broken_swing_price" in bos[0]["evidence"]


def test_choch_after_downtrend():
    candles = path([110, 109, 108, 107, 108, 108.5, 107.5, 106.5, 105.5,
                    106.5, 107, 108, 109, 110])
    result = detect_structure(candles, "15m")
    choch = by_type(result, "choch")
    assert choch and choch[0]["direction"] == "bullish"
    assert choch[0]["evidence"]["prior_trend"] == "bearish"


def test_equal_highs_and_liquidity_sweep_vs_breakout():
    base = [100, 102, 104, 106, 108, 109.7, 108, 106, 108, 109.7,
            108, 106, 107, 108]
    # Sweep: wick above equal highs (110.0), close back below.
    candles = path(base)
    extra(candles, 108, 111, 107.8, 109)
    extra(candles, 109, 109.4, 107, 107.5)
    result = detect_structure(candles, "15m")
    equal = by_type(result, "equal_highs")
    assert equal and equal[0]["level"] == 110.0
    assert equal[0]["evidence"]["swing_count"] == 2
    sweeps = by_type(result, "liquidity_sweep")
    assert sweeps and sweeps[0]["direction"] == "bearish"
    pools = [d for d in by_type(result, "liquidity_pool")
             if d["level"] == 110.0]
    assert pools and pools[0]["status"] == "swept"

    # Breakout: displacement close above the level and holds -> no sweep.
    candles = path(base)
    extra(candles, 108, 112.2, 107.8, 112)
    extra(candles, 112, 113, 111.5, 112.8)
    result = detect_structure(candles, "15m")
    assert not [d for d in by_type(result, "liquidity_sweep")
                if d["level"] == 110.0]
    pools = [d for d in by_type(result, "liquidity_pool")
             if d["level"] == 110.0]
    assert pools and pools[0]["status"] == "broken"


def test_fvg_and_mitigation():
    # Calm base (ATR ~1), then impulse leaving a bullish gap, then a
    # return into the gap = mitigation.
    candles = path([100.0 + (0.2 if i % 2 else -0.2) for i in range(24)])
    extra(candles, 100, 100.5, 99.5, 100.2)          # candle 1: high 100.5
    extra(candles, 100.2, 103.4, 100.0, 103.2)       # displacement middle
    extra(candles, 103.2, 103.6, 101.5, 102.8)       # candle 3: low 101.5
    result = detect_structure(candles, "15m")
    fvgs = [d for d in by_type(result, "fvg") if d["direction"] == "bullish"]
    assert fvgs, "expected bullish FVG"
    fvg = fvgs[0]
    assert fvg["zone"] == {"low": 100.5, "high": 101.5}
    assert fvg["status"] == "active"

    extra(candles, 102.8, 102.9, 101.2, 101.8)       # trades into gap
    result = detect_structure(candles, "15m")
    fvg = [d for d in by_type(result, "fvg")
           if d["zone"] == {"low": 100.5, "high": 101.5}][0]
    assert fvg["status"] == "mitigated"
    assert fvg["evidence"]["mitigated_at"] is not None

    extra(candles, 101.8, 101.9, 99.8, 100.1)        # close through far side
    result = detect_structure(candles, "15m")
    fvg = [d for d in by_type(result, "fvg")
           if d["zone"] == {"low": 100.5, "high": 101.5}][0]
    assert fvg["status"] == "invalidated"


def test_order_block_requires_displacement_bos():
    base = [100, 102, 104, 106, 108, 109.7, 108, 106, 108, 109.7,
            108, 106, 107, 108]
    candles = path(base)
    extra(candles, 108, 112.2, 107.8, 112)   # displacement BOS candle
    extra(candles, 112, 113, 111.5, 112.8)
    result = detect_structure(candles, "15m")
    blocks = by_type(result, "order_block")
    assert blocks and blocks[0]["direction"] == "bullish"
    assert blocks[0]["evidence"]["linked_event"] in ("bos", "choch")
    assert blocks[0]["zone"]["low"] < blocks[0]["zone"]["high"]


def test_displacement_rule():
    candles = path([100.0 + (0.2 if i % 2 else -0.2) for i in range(24)])
    extra(candles, 100, 103.4, 99.9, 103.2)  # big body, range >> ATR
    result = detect_structure(candles, "15m")
    disp = by_type(result, "displacement")
    assert disp and disp[0]["direction"] == "bullish"
    assert disp[0]["evidence"]["body_ratio"] >= 0.6
    assert disp[0]["evidence"]["range_atr_multiple"] >= 1.5


def test_premium_discount():
    candles = path([95, 100, 105, 110, 105, 100, 95, 90, 95, 100,
                    98, 96, 95])
    result = detect_structure(candles, "15m")
    pd = result["premium_discount"]
    assert pd is not None
    assert pd["location"] == "discount"
    assert pd["position_pct"] < 47.5
    assert pd["equilibrium"] == (pd["range_high"] + pd["range_low"]) / 2


def test_ordinary_drift_produces_no_smc_labels():
    # Gentle monotonic drift: no swings, no displacement, no FVG/OB/sweep.
    candles = path([100 + i * 0.1 for i in range(40)])
    result = detect_structure(candles, "15m")
    types = {d["type"] for d in result["detections"]}
    assert not types & {"fvg", "order_block", "liquidity_sweep",
                        "displacement", "inducement", "bos", "choch"}


def test_incomplete_trailing_candle_excluded():
    candles = path([100, 101, 102, 103, 102, 101.5, 102.5, 103.5, 104.5,
                    103.5, 103, 104, 105, 106, 107])
    candles[-1]["complete"] = False
    result = detect_structure(candles, "15m")
    assert result["_closed_count"] == len(candles) - 1


def test_key_levels_nearest_above_below():
    base = [100, 102, 104, 106, 108, 109.7, 108, 106, 108, 109.7,
            108, 106, 107, 108]
    result = detect_structure(path(base), "15m", current_price=108)
    above = result["key_levels"]["above"]
    below = result["key_levels"]["below"]
    assert above and above[0]["price"] == 110.0  # buy-side liquidity
    assert below and below[0]["price"] < 108
    assert result["summary"]["nearest_buy_side_liquidity"] == 110.0
