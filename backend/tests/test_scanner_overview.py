"""Phase 2 tests: scanner status derivation, ranking, budget
enforcement, overview breadth/outlook math, insufficient-data state,
endpoint credit counting, watchlist % change windows.

All market data is synthetic TEST data through a mocked provider —
no network, no live Twelve Data calls."""

from datetime import datetime, timedelta, timezone

import httpx
import pytest
from fastapi.testclient import TestClient

from app import main
from app.core.config import settings
from app.core.universe import ASSETS
from app.services.scanner import (
    STATUS_CONFIRMED, STATUS_DEVELOPING, STATUS_INVALIDATED, STATUS_NONE,
    STATUS_WAITING, ScannerService, breadth, build_overview, derive_status,
    percent_change, rank_opportunities,
)
from conftest import candle_rows, make_service, time_series_handler

NOW = datetime(2026, 12, 14, 15, 0, tzinfo=timezone.utc)  # Monday 10:00 EST
ROWS = candle_rows(NOW, 60, 900)


def decision(**overrides):
    base = {
        "decision": "WAIT", "direction": "long", "setup_type": "bos_continuation",
        "evidence_score": 70, "net_rr_tp1": 2.0,
        "entry_zone": {"low": 99.0, "high": 100.0, "distance_atr": 0.2,
                       "price_in_zone": True, "source": "test"},
        "wait_gates": [{"code": "INSUFFICIENT_CONFIRMATION",
                        "detail": "needs confirmation"}],
        "confirmation_requirements": ["Recent aligned LTF confirmation event"],
        "reviewer": {"verdict": "approve"},
    }
    base.update(overrides)
    return base


SYNTHESIS = {"overall_score": 40.0}

# ---------------------------------------------------------------------------
# Status derivation: all five statuses
# ---------------------------------------------------------------------------

def test_status_confirmed_requires_buy_sell_gates_and_reviewer():
    status, _ = derive_status(
        decision(decision="BUY", wait_gates=[]), SYNTHESIS)
    assert status == STATUS_CONFIRMED
    # BUY with a gate present (defensive) is never confirmed.
    status, _ = derive_status(decision(decision="BUY"), SYNTHESIS)
    assert status != STATUS_CONFIRMED
    # Reviewer downgrade blocks confirmation.
    status, _ = derive_status(
        decision(decision="SELL", wait_gates=[],
                 reviewer={"verdict": "downgrade"}), SYNTHESIS)
    assert status != STATUS_CONFIRMED


def test_status_waiting_for_confirmation():
    status, reason = derive_status(decision(), SYNTHESIS)
    assert status == STATUS_WAITING
    assert "waiting for" in reason


def test_status_developing_price_not_in_zone_or_evidence_building():
    far_zone = {"low": 90.0, "high": 91.0, "distance_atr": 2.5,
                "price_in_zone": False, "source": "test"}
    status, reason = derive_status(decision(entry_zone=far_zone), SYNTHESIS)
    assert status == STATUS_DEVELOPING
    assert "ATR from entry zone" in reason
    # In zone but evidence still building (< 45) -> developing.
    status, _ = derive_status(decision(evidence_score=30), SYNTHESIS)
    assert status == STATUS_DEVELOPING


def test_status_invalidated():
    gates = [{"code": "SETUP_INVALIDATED",
              "detail": "Price already beyond structural invalidation/stop"}]
    status, reason = derive_status(decision(wait_gates=gates), SYNTHESIS)
    assert status == STATUS_INVALIDATED
    assert "invalidated" in reason


def test_status_no_opportunity_and_stale_caps():
    status, _ = derive_status(
        decision(direction=None, setup_type="none", evidence_score=0),
        {"overall_score": 0.0})
    assert status == STATUS_NONE
    status, _ = derive_status(decision(evidence_score=10), SYNTHESIS)
    assert status == STATUS_NONE
    # Stale data caps at DEVELOPING even for a waiting-quality setup.
    status, reason = derive_status(decision(), SYNTHESIS, data_state="stale")
    assert status == STATUS_DEVELOPING
    assert "stale" in reason
    status, _ = derive_status(
        decision(direction=None, evidence_score=0), SYNTHESIS,
        data_state="insufficient")
    assert status == STATUS_NONE


def test_ranking_status_tier_then_evidence_rr_freshness():
    def item(symbol, status, evidence, rr=None, data_state="live"):
        return {"symbol": symbol, "status": status,
                "evidence_score": evidence, "net_rr_tp1": rr,
                "data_state": data_state}
    ranked = rank_opportunities([
        item("AAA", STATUS_NONE, 90, 4.0),
        item("BBB", STATUS_DEVELOPING, 80, 1.0),
        item("CCC", STATUS_CONFIRMED, 55, 1.5),
        item("DDD", STATUS_WAITING, 60, 2.0),
        item("EEE", STATUS_DEVELOPING, 80, 1.0, data_state="stale"),
        item("FFF", STATUS_INVALIDATED, 95, 4.0),
    ])
    assert [i["symbol"] for i in ranked] == \
        ["CCC", "DDD", "BBB", "EEE", "FFF", "AAA"]
    assert [i["rank"] for i in ranked] == [1, 2, 3, 4, 5, 6]
    # rank_score = evidence + 5*min(rr,4) - freshness penalty
    assert ranked[2]["rank_score"] == 85.0
    assert ranked[3]["rank_score"] == 65.0  # stale penalty 20


# ---------------------------------------------------------------------------
# Watchlist % change windows
# ---------------------------------------------------------------------------

def _candles(end, count, step_seconds, base=100.0, drift=0.1):
    rows = []
    for i in range(count):
        price = base + i * drift
        rows.append({
            "datetime": end - timedelta(seconds=step_seconds * (count - 1 - i)),
            "open": price, "high": price + 1, "low": price - 1,
            "close": price + 0.5, "volume": 1000.0, "complete": True,
        })
    return rows


def test_percent_change_crypto_24h_window():
    candles = _candles(NOW, 200, 900)  # 15m x200 covers >24h
    result = percent_change(candles, None, "crypto")
    # Latest close 120.4; base = candle exactly 24h earlier (96 bars back).
    base_close = candles[-97]["close"]
    expected = round(100.0 * (candles[-1]["close"] - base_close) / base_close, 2)
    assert result["percent_change"] == expected
    assert "24h" in result["percent_change_window"]


def test_percent_change_crypto_insufficient_history_is_null():
    result = percent_change(_candles(NOW, 20, 900), None, "crypto")
    assert result["percent_change"] is None
    assert "unavailable" in result["percent_change_window"]


def test_percent_change_stock_session_vs_previous_close():
    # Friday session candles + Monday session candles (15m).
    friday_close = datetime(2026, 12, 11, 20, 45, tzinfo=timezone.utc)
    friday = _candles(friday_close, 26, 900, base=100.0)   # ends 15:45 EST
    monday = _candles(NOW, 3, 900, base=110.0)             # 09:30-10:00 EST
    result = percent_change(friday + monday, None, "stock")
    base_close = friday[-1]["close"]
    expected = round(
        100.0 * (monday[-1]["close"] - base_close) / base_close, 2)
    assert result["percent_change"] == expected
    assert "previous session close" in result["percent_change_window"]


def test_percent_change_stock_daily_fallback_and_null():
    daily = _candles(datetime(2026, 12, 14, tzinfo=timezone.utc), 5, 86400)
    result = percent_change(None, daily, "stock")
    assert result["percent_change"] is not None
    assert "daily close" in result["percent_change_window"]
    assert percent_change(None, None, "stock")["percent_change"] is None


# ---------------------------------------------------------------------------
# Overview breadth / outlook math + insufficient data
# ---------------------------------------------------------------------------

def _scan_item(symbol, asset_class, bias, score, htf_score, **overrides):
    item = {
        "symbol": symbol, "asset_class": asset_class,
        "display_name": symbol, "status": STATUS_DEVELOPING,
        "status_reason": "test", "decision": "WAIT", "direction": "long",
        "bias": bias, "bias_score": score, "htf_bias": bias,
        "htf_score": htf_score, "setup_type": "bos_continuation",
        "setup_state": "developing", "market_regime": "trending_up",
        "timeframes": ["15m", "4h", "1D"], "evidence_score": 60,
        "evidence_score_label": "Evidence score — not a win probability",
        "net_rr_tp1": 2.0, "entry_zone": None, "stop_loss": None,
        "take_profit_1": None, "price": 100.0, "price_source": "candles:15m",
        "price_age_seconds": 60.0, "percent_change": 1.5,
        "percent_change_window": "24h (cached 15m candles)",
        "percent_change_base_at": NOW - timedelta(hours=24),
        "data_state": "live", "data_statuses": {}, "cache_age_seconds": 60.0,
        "last_candle_at": NOW, "last_scanned_at": NOW,
        "missing_timeframes": [], "wait_gate_codes": [],
        "reviewer_verdict": "approve", "atr_pct": 0.5,
        "atr_percentile": 80.0, "adx_14": 30.0, "rsi_14": 60.0,
        "liquidity": {"timeframe": "4h", "nearest_buy_side": 110.0,
                      "nearest_sell_side": 90.0},
        "key_levels": {"timeframe": "4h", "above": [], "below": []},
        "conflicts": [], "rank": 1, "rank_score": 70.0,
        "previous_status": None, "status_changed_at": NOW,
    }
    item.update(overrides)
    return item


def _scan(items):
    return {
        "generated_at": NOW, "last_scanned_at": NOW, "scan_age_seconds": 0.0,
        "cache_only": True, "credits_spent": 0, "opportunities": items,
        "refresh": {"requested": False}, "scanner_budget": {},
        "quota": {}, "status_changes": [], "ranking_note": "test",
    }


def test_breadth_math():
    items = [_scan_item("BTC", "crypto", "bullish", 50, 50),
             _scan_item("ETH", "crypto", "bullish", 40, 40),
             _scan_item("SOL", "crypto", "bearish", -40, -40),
             _scan_item("XRP", "crypto", "neutral", 0, 0,
                        data_state="insufficient")]
    result = breadth(items)
    assert result["available"] == 3 and result["missing"] == 1
    assert result["bullish"] == 2 and result["bearish"] == 1
    assert result["breadth_score"] == pytest.approx(33.3)
    assert result["breadth_label"] == "bullish"


def test_overview_outlook_weighted_math_and_proxies():
    items = []
    for symbol, asset_class, _ in ASSETS:
        items.append(_scan_item(symbol, asset_class, "bullish", 50.0, 25.0))
    overview = build_overview(_scan(items), NOW)
    assert overview["insufficient_data"] is False
    outlook = overview["ai_outlook"]
    # 0.6*50 + 0.4*25 = 40
    assert outlook["bias_score"] == 40.0
    assert outlook["overall_bias"] == "bullish"
    assert outlook["trend_strength"]["label"] == "strong"      # ADX 30
    assert outlook["momentum"]["label"] == "bullish"           # RSI 60
    assert outlook["liquidity_conditions"]["BTC"]["nearest_buy_side"] == 110.0
    market = overview["market_overview"]
    assert market["crypto_sentiment_proxy"]["bullish"] == 4
    assert "not external sentiment" in \
        market["crypto_sentiment_proxy"]["label"]
    assert market["major_index_proxy"]["symbol"] == "QQQ"
    assert "SPX/DJI are not" in market["major_index_proxy"]["label"]
    assert market["volatility"]["regime"] == "elevated"        # pctile 80
    assert market["volatility"]["avg_atr_pct"] == 0.5
    assert len(overview["top_opportunities"]) == 5
    assert len(overview["watchlist"]) == 12
    # Phase 3: real RSS news block (disabled in tests -> explicit
    # state, no fabricated headlines).
    assert overview["news_events"]["status"] in (
        "disabled", "not_fetched", "unavailable", "ok")
    assert overview["news_events"]["items"] == []


def test_overview_insufficient_data_state_is_explicit():
    items = [_scan_item(symbol, asset_class, "neutral", 0, 0,
                        data_state="insufficient", price=None,
                        percent_change=None)
             for symbol, asset_class, _ in ASSETS]
    overview = build_overview(_scan(items), NOW)
    assert overview["insufficient_data"] is True
    assert len(overview["missing_assets"]) == 12
    assert overview["ai_outlook"]["state"] == "insufficient_data"
    assert overview["ai_outlook"]["overall_bias"] == "unavailable"
    assert overview["ai_outlook"]["bias_score"] is None
    assert "refresh" in overview["how_to_warm_cache"]
    assert overview["top_opportunities"] == []
    assert overview["market_overview"]["volatility"]["avg_atr_pct"] is None


# ---------------------------------------------------------------------------
# Budget enforcement + credit counting (mocked provider)
# ---------------------------------------------------------------------------

async def test_scanner_cache_only_costs_zero_credits():
    service, transport, _ = make_service(time_series_handler(ROWS))
    result = await service.get_opportunities()
    assert result["credits_spent"] == 0
    assert result["cache_only"] is True
    assert len(result["opportunities"]) == 12
    assert transport.requests == []
    assert all(i["data_state"] == "insufficient"
               for i in result["opportunities"])


async def test_scanner_refresh_respects_run_and_daily_budgets():
    service, transport, _ = make_service(time_series_handler(ROWS))
    service.scanner = ScannerService(
        service, daily_budget=3, run_budget=2, state_path=None,
        clock=service._clock)
    first = await service.get_opportunities(refresh=True)
    assert first["credits_spent"] == 2          # per-run cap
    assert first["refresh"]["deferred_reason"] == "run_budget_exhausted"
    second = await service.get_opportunities(refresh=True)
    assert second["credits_spent"] == 1         # daily cap: 3 total
    assert second["refresh"]["deferred_reason"] == \
        "scanner_daily_budget_exhausted"
    third = await service.get_opportunities(refresh=True)
    assert third["credits_spent"] == 0
    assert len(transport.requests) == 3         # never exceeds budgets
    assert third["scanner_budget"]["daily_used_credits"] == 3
    assert third["scanner_budget"]["budget_exhausted"] is True


async def test_scanner_refresh_yields_minute_reserve_to_interactive():
    service, transport, _ = make_service(time_series_handler(ROWS))
    # Spend 5 of 7 minute credits interactively; only the 2 reserve
    # slots remain, so background refresh must defer, not breach.
    for _ in range(5):
        await service.quota.acquire("interactive")
    result = await service.get_opportunities(refresh=True)
    assert result["credits_spent"] == 0
    assert result["refresh"]["deferred_reason"] == "quota_minute_reserve"
    assert transport.requests == []
    # Last scan still served, honestly labelled insufficient.
    assert len(result["opportunities"]) == 12


async def test_scanner_refresh_quota_day_exhausted_serves_stale_scan():
    service, transport, _ = make_service(time_series_handler(ROWS),
                                         per_day=1)
    await service.quota.acquire("interactive")  # spend the only credit
    result = await service.get_opportunities(refresh=True)
    assert result["credits_spent"] == 0
    assert result["refresh"]["deferred_reason"] == "quota_day_exhausted"
    assert transport.requests == []


async def test_scanner_scan_from_warmed_cache_zero_credits():
    service, transport, _ = make_service(time_series_handler(ROWS))
    # Warm the cache directly (as interactive analysis would).
    for symbol, asset_class, _ in ASSETS:
        for tf, step, count in (("15m", 900, 200), ("4h", 14400, 100),
                                ("1D", 86400, 100)):
            candles = _candles(NOW, count, step)
            service.cache.put_candles(symbol, asset_class, tf, count,
                                      {"candles": candles, "gaps": []})
    result = await service.get_opportunities()
    assert result["credits_spent"] == 0
    assert transport.requests == []
    assert all(i["data_state"] != "insufficient"
               for i in result["opportunities"])
    btc = next(i for i in result["opportunities"] if i["symbol"] == "BTC")
    assert btc["percent_change"] is not None
    assert "24h" in btc["percent_change_window"]
    assert btc["price"] is not None
    overview = await service.get_overview()
    assert overview["insufficient_data"] is False
    assert overview["credits_spent"] == 0


async def test_status_change_recorded_with_timestamp():
    service, _, _ = make_service(time_series_handler(ROWS))
    service.scanner._status_state["BTC"] = {
        "status": STATUS_DEVELOPING, "previous_status": None,
        "changed_at": NOW - timedelta(hours=1)}
    result = await service.get_opportunities()
    btc = next(i for i in result["opportunities"] if i["symbol"] == "BTC")
    assert btc["previous_status"] == STATUS_DEVELOPING
    assert btc["status_changed_at"] == NOW
    changes = [c for c in result["status_changes"] if c["symbol"] == "BTC"]
    assert changes and changes[0]["to_status"] == btc["status"]


# ---------------------------------------------------------------------------
# Endpoints: credit counting through HTTP
# ---------------------------------------------------------------------------

@pytest.fixture
def client(monkeypatch):
    service, transport, clock = make_service(time_series_handler(ROWS))
    monkeypatch.setattr(main.market_module, "service", service)
    main.rate_limiter.reset()
    monkeypatch.setattr(settings, "atlas_api_shared_secret", "")
    with TestClient(main.app) as test_client:
        yield test_client, transport, service, clock
    main.rate_limiter.reset()


def test_overview_endpoint_cold_cache_only_zero_credits(client):
    test_client, transport, _, _ = client
    body = test_client.get("/api/v1/overview").json()
    assert body["credits_spent"] == 0
    assert body["cache_only"] is True
    assert body["insufficient_data"] is True
    assert len(body["missing_assets"]) == 12
    assert body["news_events"]["status"] == "disabled"  # tests: no feeds
    assert len(body["watchlist"]) == 12
    assert transport.requests == []


def test_opportunities_endpoint_refresh_bounded(client):
    test_client, transport, _, _ = client
    body = test_client.get("/api/v1/opportunities").json()
    assert body["credits_spent"] == 0
    assert len(body["opportunities"]) == 12
    assert transport.requests == []

    refreshed = test_client.get(
        "/api/v1/opportunities", params={"refresh": "true"}).json()
    # Bounded by run cap (12), daily scanner budget (240) and the
    # background minute reserve (7-2=5 slots this minute).
    assert 0 < refreshed["credits_spent"] <= 5
    assert refreshed["credits_spent"] == len(transport.requests)
    assert refreshed["refresh"]["deferred_reason"] == "quota_minute_reserve"
    assert refreshed["scanner_budget"]["daily_budget_credits"] == 240
    assert refreshed["scanner_budget"]["run_budget_credits"] == 12

    # Cache-only again: zero further credits.
    again = test_client.get("/api/v1/opportunities").json()
    assert again["credits_spent"] == 0
    assert len(transport.requests) == refreshed["credits_spent"]


def test_overview_refresh_uses_same_budgeted_rotation(client):
    test_client, transport, _, _ = client
    body = test_client.get(
        "/api/v1/overview", params={"refresh": "true"}).json()
    assert 0 < body["credits_spent"] <= 5
    assert body["credits_spent"] == len(transport.requests)
    assert body["scanner"]["budget"]["daily_used_credits"] == \
        body["credits_spent"]
