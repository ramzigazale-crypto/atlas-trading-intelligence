"""Phase 1 multi-timeframe synthesis, derivation, Decision Center gates,
reviewer, R:R math, and credit accounting. Synthetic TEST data only;
provider is mocked (no network, no live Twelve Data calls).
"""

from datetime import datetime, timedelta, timezone

import httpx
import pytest

from app.services.analysis import derive_candles, synthesize
from app.services.decision import build_decision, net_rr
from conftest import make_service

NOW = datetime(2026, 12, 14, 15, 0, tzinfo=timezone.utc)
T0 = datetime(2026, 12, 14, tzinfo=timezone.utc)


def candle(t, o=100.0, h=101.0, l=99.0, c=100.5, v=1000.0, complete=True):
    return {"datetime": t, "open": o, "high": h, "low": l, "close": c,
            "volume": v, "complete": complete}


# ---------------------------------------------------------------------------
# Derivation completeness
# ---------------------------------------------------------------------------

def test_derive_complete_buckets():
    rows = [candle(T0 + timedelta(minutes=i), c=100 + i) for i in range(20)]
    result = derive_candles(rows, "1m", "5m", "crypto")
    assert len(result["candles"]) == 4
    assert result["window_complete"] is True
    first = result["candles"][0]
    assert first["open"] == 100.0 and first["close"] == 104.0
    assert first["volume"] == 5000.0 and first["complete"] is True


def test_derive_gap_excludes_bucket_and_trailing_partial_flagged():
    rows = [candle(T0 + timedelta(minutes=i)) for i in range(20)
            if i != 7]  # gap inside second 5m bucket
    rows = rows[:18]  # trailing bucket partial (15,16,17 of 15..19)
    result = derive_candles(rows, "1m", "5m", "crypto")
    assert result["incomplete_buckets_excluded"] == 1
    assert result["window_complete"] is False
    assert result["candles"][-1]["complete"] is False  # trailing, flagged
    assert result["trailing_bucket_complete"] is False


def test_derive_stock_session_final_bucket():
    # 15m stock candles 9:30-16:00 ET = 14:30-21:00 UTC (EST).
    start = datetime(2026, 12, 14, 14, 30, tzinfo=timezone.utc)
    rows = [candle(start + timedelta(minutes=15 * i)) for i in range(26)]
    result = derive_candles(rows, "15m", "1h", "stock")
    # 7 hourly buckets; last (15:30 ET) has only 2x15m but is complete
    # for the session.
    assert len(result["candles"]) == 7
    assert result["window_complete"] is True
    assert result["candles"][-1]["complete"] is True


def test_derive_invalid_ratio_rejected():
    with pytest.raises(ValueError):
        derive_candles([], "15m", "5m", "crypto")


# ---------------------------------------------------------------------------
# Synthesis: conflict / developing / confirmed
# ---------------------------------------------------------------------------

def summary(interval, bias, score, confirmations=None, **overrides):
    base = {
        "interval": interval, "source": "fetched", "derived_from": None,
        "derived_window_complete": None, "candle_count": 500,
        "data_status": "live", "data_age_seconds": 0.0, "cache_hit": False,
        "last_candle_at": NOW, "price": 100.0, "bias": bias,
        "bias_score": score, "bias_reasons": [], "trend": bias,
        "indicators": {
            "ema_20": 100.0, "ema_50": 99.0, "ema_100": 98.0,
            "ema_200": 97.0, "rsi_14": 60.0, "macd_histogram": 0.5,
            "atr_14": 1.0, "adx_14": 30.0, "atr_percentile": 50.0,
            "ema_alignment": "bullish", "relative_volume": 1.5,
            "up_volume_share_pct": 70.0, "down_volume_share_pct": 30.0,
        },
        "structure_summary": {"trend": bias, "last_event": None},
        "premium_discount": {"range_high": 110.0, "range_low": 90.0,
                             "equilibrium": 100.0, "position_pct": 30.0,
                             "location": "discount", "outside_range": False},
        "key_levels": {
            "above": [{"price": 103.0, "kind": "resistance",
                       "source": "swing_high", "timeframe": interval},
                      {"price": 105.0, "kind": "buy_side_liquidity",
                       "source": "equal_highs", "timeframe": interval},
                      {"price": 107.0, "kind": "resistance",
                       "source": "swing_high", "timeframe": interval}],
            "below": [{"price": 97.0, "kind": "support",
                       "source": "swing_low", "timeframe": interval}],
        },
        "recent_confirmations": confirmations or [],
        "_structure": {"detections": []},
        "_candles": [], "_bundle": {}, "_freshness": {},
    }
    base.update(overrides)
    return base


CONFIRMATIONS = [
    {"type": "liquidity_sweep", "direction": "bullish", "timeframe": "15m",
     "detected_at": NOW, "level": 98.0, "status": "active"},
    {"type": "bos", "direction": "bullish", "timeframe": "15m",
     "detected_at": NOW, "level": 101.0, "status": "active"},
]


def bullish_summaries(confirmations=None):
    summaries = {}
    for tf in ("1D", "4h", "1h", "30m", "15m", "5m", "1m"):
        summaries[tf] = summary(
            tf, "bullish", 70,
            confirmations if tf == "15m" else None)
    # Active bullish FVG entry zone containing price (100) on 15m,
    # plus a displacement detection for evidence/reviewer checks.
    summaries["15m"]["_structure"] = {"detections": [
        {"type": "fvg", "direction": "bullish", "timeframe": "15m",
         "level": 100.0, "zone": {"low": 99.0, "high": 101.0},
         "detected_at": NOW,
         "invalidation": {"price": 99.0, "condition": "close below"},
         "status": "active",
         "evidence": {"gap_atr_multiple": 1.0}},
        {"type": "displacement", "direction": "bullish", "timeframe": "15m",
         "level": 100.0, "zone": {"low": 99.0, "high": 101.0},
         "detected_at": NOW, "invalidation": {"price": 99.0},
         "status": "active", "evidence": {}},
    ]}
    return summaries


def make_multi(summaries, meta=None):
    return {
        "timeframes": summaries,
        "synthesis": synthesize(summaries),
        "meta": meta or {"depth": "full", "credits_spent": 4,
                         "quota_exhausted": False,
                         "missing_timeframes": []},
        "visible": summaries.get("15m"),
    }


def decide(summaries, meta=None):
    return build_decision(symbol="BTC", asset_class="crypto",
                          visible_interval="15m",
                          multi=make_multi(summaries, meta), now=NOW)


def test_synthesis_confirmed_developing_conflicting():
    confirmed = synthesize(bullish_summaries(CONFIRMATIONS))
    assert confirmed["setup_state"] == "confirmed"
    assert confirmed["overall_bias"] == "bullish"
    assert confirmed["conflicts"] == []

    developing = synthesize(bullish_summaries(confirmations=[]))
    assert developing["setup_state"] == "developing"

    summaries = bullish_summaries(CONFIRMATIONS)
    summaries["1D"] = summary("1D", "bearish", -70)
    summaries["4h"] = summary("4h", "bearish", -70)
    conflicting = synthesize(summaries)
    assert conflicting["setup_state"] == "conflicting"
    assert conflicting["conflicts"]


# ---------------------------------------------------------------------------
# Decision: clean BUY + every WAIT gate
# ---------------------------------------------------------------------------

def test_clean_setup_is_buy_with_full_report():
    report = decide(bullish_summaries(CONFIRMATIONS))
    assert report["decision"] == "BUY"
    assert report["reason_codes"] == ["SETUP_CONFIRMED"]
    assert report["wait_gates"] == []
    assert report["reviewer"]["verdict"] == "approve"
    assert report["entry_zone"]["price_in_zone"] is True
    assert report["stop_loss"] < report["entry_reference"]
    assert [t["price"] for t in report["take_profits"]] == [103.0, 105.0, 107.0]
    assert report["net_rr_tp1"] >= 1.5
    assert 0 <= report["evidence_score"] <= 100
    assert "not a win probability" in report["evidence_score_label"]
    assert sum(report["evidence_weights"].values()) == 100
    assert report["cost_assumption_pct"] == 0.10
    assert all(item["met"] for item in report["confirmation_checklist"])


def gate_codes(report):
    return {g["code"] for g in report["wait_gates"]}


def test_gate_insufficient_confirmation():
    report = decide(bullish_summaries(confirmations=[]))
    assert report["decision"] == "WAIT"
    assert "INSUFFICIENT_CONFIRMATION" in gate_codes(report)


def test_gate_tf_conflict_strong():
    summaries = bullish_summaries(CONFIRMATIONS)
    summaries["1D"] = summary("1D", "bearish", -70)
    summaries["4h"] = summary("4h", "bearish", -70)
    report = decide(summaries)
    assert report["decision"] == "WAIT"
    assert "TF_CONFLICT_STRONG" in gate_codes(report)


def test_gate_data_stale_and_quota_exhausted_stale():
    summaries = bullish_summaries(CONFIRMATIONS)
    summaries["15m"]["data_status"] = "stale"
    summaries["15m"]["source"] = "cached_stale"
    report = decide(summaries, meta={"depth": "full", "credits_spent": 0,
                                     "quota_exhausted": True,
                                     "missing_timeframes": []})
    assert "DATA_STALE" in gate_codes(report)
    assert "QUOTA_EXHAUSTED_STALE" in gate_codes(report)


def test_gate_data_missing():
    summaries = bullish_summaries(CONFIRMATIONS)
    del summaries["1D"]
    del summaries["4h"]
    report = decide(summaries)
    assert "DATA_MISSING" in gate_codes(report)


def test_gate_rr_below_threshold():
    summaries = bullish_summaries(CONFIRMATIONS)
    for tf in summaries:  # nearest target only 0.5 above entry
        summaries[tf]["key_levels"] = {
            "above": [{"price": 100.5, "kind": "resistance",
                       "source": "swing_high", "timeframe": tf}],
            "below": [],
        }
        summaries[tf]["premium_discount"] = None
    report = decide(summaries)
    assert report["decision"] == "WAIT"
    assert "RR_BELOW_THRESHOLD" in gate_codes(report)


def test_gate_price_not_in_zone():
    summaries = bullish_summaries(CONFIRMATIONS)
    for tf in summaries:
        summaries[tf]["price"] = 105.0  # 4 ATR above zone high (101)
    report = decide(summaries)
    assert "PRICE_NOT_IN_ZONE" in gate_codes(report)


def test_gate_setup_invalidated():
    summaries = bullish_summaries(CONFIRMATIONS)
    # Aligned BOS on 15m reclaimed/invalidated, nothing confirmed after.
    summaries["15m"]["structure_summary"] = {
        "trend": "bullish",
        "last_event": {"type": "bos", "direction": "bullish",
                       "level": 101.0, "detected_at": NOW,
                       "status": "invalidated", "displacement": False},
    }
    report = decide(summaries)
    assert "SETUP_INVALIDATED" in gate_codes(report)


def test_gate_regime_unclear_and_evidence_low():
    summaries = bullish_summaries(CONFIRMATIONS)
    for tf in summaries:
        summaries[tf]["indicators"] = {
            **summaries[tf]["indicators"], "adx_14": None,
            "ema_alignment": "mixed", "rsi_14": 45.0,
            "macd_histogram": -0.5, "relative_volume": None,
            "atr_percentile": None}
        summaries[tf]["trend"] = None
        summaries[tf]["premium_discount"] = {
            "range_high": 110.0, "range_low": 90.0, "equilibrium": 100.0,
            "position_pct": 80.0, "location": "premium",
            "outside_range": False}
    report = decide(summaries)
    assert "REGIME_UNCLEAR" in gate_codes(report)
    assert "EVIDENCE_TOO_LOW" in gate_codes(report)


def test_reviewer_reject_forces_wait():
    summaries = bullish_summaries(CONFIRMATIONS)
    for tf in summaries:  # long at 95% of dealing range: reviewer fail
        summaries[tf]["premium_discount"] = {
            "range_high": 110.0, "range_low": 90.0, "equilibrium": 100.0,
            "position_pct": 95.0, "location": "premium",
            "outside_range": False}
    report = decide(summaries)
    assert report["reviewer"]["verdict"] == "reject"
    assert report["decision"] == "WAIT"
    assert "REVIEWER_REJECT" in gate_codes(report)
    assert report["reviewer"]["strongest_reason_against"]


def test_reviewer_downgrade_forces_wait():
    summaries = bullish_summaries(CONFIRMATIONS)
    for tf in summaries:  # RSI extreme + extreme volatility = 2 warnings
        summaries[tf]["indicators"] = {
            **summaries[tf]["indicators"], "rsi_14": 82.0,
            "atr_percentile": 95.0}
    report = decide(summaries)
    assert report["reviewer"]["verdict"] == "downgrade"
    assert report["decision"] == "WAIT"
    assert "REVIEWER_DOWNGRADE" in gate_codes(report)


def test_neutral_bias_is_wait_no_setup():
    summaries = {tf: summary(tf, "neutral", 0)
                 for tf in ("1D", "4h", "1h", "30m", "15m", "5m", "1m")}
    report = decide(summaries)
    assert report["decision"] == "WAIT"
    assert "NO_SETUP" in gate_codes(report)
    assert report["evidence_score"] == 0


def test_net_rr_math_long_and_short_with_costs():
    # cost = 0.10% of 100 = 0.1; (10-0.1)/(5+0.1) = 1.94
    assert net_rr(100, 95, 110, "long") == 1.94
    assert net_rr(100, 105, 90, "short") == 1.94
    assert net_rr(100, 100, 110, "long") is None  # zero risk undefined


# ---------------------------------------------------------------------------
# Integration: credit accounting with mocked provider
# ---------------------------------------------------------------------------

STEP = {"1min": 60, "5min": 300, "15min": 900, "30min": 1800,
        "1h": 3600, "4h": 14400, "1day": 86400}


def interval_handler(request):
    params = dict(request.url.params)
    interval, size = params["interval"], int(params["outputsize"])
    step = STEP[interval]
    rows = []
    for i in range(size):
        t = NOW - timedelta(seconds=step * (size - 1 - i))
        drift = 0.02 * i + (2 if (i // 10) % 2 else -1)
        open_ = 100 + drift
        rows.append({
            "datetime": t.strftime("%Y-%m-%d %H:%M:%S")
            if interval != "1day" else t.strftime("%Y-%m-%d"),
            "open": str(open_), "high": str(open_ + 0.7),
            "low": str(open_ - 0.4), "close": str(open_ + 0.3),
            "volume": "1000"})
    return httpx.Response(200, json={
        "meta": {"symbol": "BTC/USD", "interval": interval},
        "values": rows, "status": "ok"})


async def test_full_analysis_cold_4_credits_repeat_0():
    service, transport, _ = make_service(interval_handler)
    result = await service.get_asset_analysis("BTC", "crypto", "15m", 250)
    assert len(transport.requests) == 4
    assert result["analysis_meta"]["credits_spent"] == 4
    assert result["analysis_meta"]["derived_timeframes"] == ["5m", "30m", "1h"]
    assert set(result["multi_timeframe"]["timeframes"]) == {
        "1m", "5m", "15m", "30m", "1h", "4h", "1D"}
    assert result["decision_report"]["decision"] in ("WAIT", "BUY", "SELL")
    assert result["signal"]["reason_code"] != "STRATEGY_NOT_VALIDATED"

    again = await service.get_asset_analysis("BTC", "crypto", "15m", 250)
    assert len(transport.requests) == 4  # repeat within TTL: 0 credits
    assert again["analysis_meta"]["credits_spent"] == 0
    assert again["cache_hit"] is True


async def test_lite_analysis_max_3_credits_and_missing_listed():
    service, transport, _ = make_service(interval_handler)
    result = await service.get_asset_analysis(
        "ETH", "crypto", "15m", 250, depth="lite")
    assert len(transport.requests) == 3
    assert result["analysis_meta"]["credits_spent"] == 3
    missing = {m["interval"] for m in result["analysis_meta"]["missing_timeframes"]}
    assert missing == {"1m", "5m"}  # never fabricated


async def test_quota_low_degrades_gracefully():
    service, transport, _ = make_service(interval_handler, per_day=2)
    result = await service.get_asset_analysis("BTC", "crypto", "15m", 250)
    assert len(transport.requests) == 2  # visible 15m + 4h only
    missing = {m["interval"]: m["reason"]
               for m in result["analysis_meta"]["missing_timeframes"]}
    assert missing["1D"] == "quota"
    assert missing["1m"] == "quota"
    assert result["decision_report"]["decision"] == "WAIT"


async def test_stale_cache_fallback_when_quota_exhausted():
    service, transport, clock = make_service(interval_handler, per_day=4)
    await service.get_asset_analysis("BTC", "crypto", "15m", 250)
    assert len(transport.requests) == 4
    clock.advance(7 * 3600)  # past every TTL, same UTC day, quota spent
    result = await service.get_asset_analysis("BTC", "crypto", "15m", 250)
    assert len(transport.requests) == 4  # no new provider calls
    assert result["data_status"] == "stale"
    codes = {g["code"] for g in result["decision_report"]["wait_gates"]}
    assert "DATA_STALE" in codes
    assert result["decision_report"]["decision"] == "WAIT"
