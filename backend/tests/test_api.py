"""API tests: combined endpoint single-fetch, caching, quota endpoint,
rate limiting, shared-secret guard. Mocked provider only."""

from datetime import datetime, timezone

import httpx
import pytest
from fastapi.testclient import TestClient

from app import main
from app.core.config import settings
from conftest import candle_rows, make_service, time_series_handler

LATEST = datetime(2026, 12, 14, 15, 0, tzinfo=timezone.utc)
ROWS = candle_rows(LATEST, 60, 900)


@pytest.fixture
def client(monkeypatch):
    service, transport, clock = make_service(time_series_handler(ROWS))
    monkeypatch.setattr(main.market_module, "service", service)
    main.rate_limiter.reset()
    monkeypatch.setattr(settings, "atlas_api_shared_secret", "")
    with TestClient(main.app) as test_client:
        yield test_client, transport, service, clock
    main.rate_limiter.reset()


def test_health_and_watchlist_cost_zero_credits(client):
    test_client, transport, _, _ = client
    assert test_client.get("/api/v1/health").status_code == 200
    watchlist = test_client.get("/api/v1/watchlist").json()
    assert len(watchlist) == 12
    assert all(item["cached_price"] is None for item in watchlist)
    assert transport.requests == []


def test_combined_endpoint_full_analysis_credit_cost(client):
    # Phase 1: cold depth=full fetches 15m/4h/1D/1m (4 credits) and
    # derives 5m/30m/1h. The handler returns the same 60 rows for every
    # interval, so derived series may be empty/missing here — credit
    # accounting is what this test pins.
    test_client, transport, _, _ = client
    response = test_client.get(
        "/api/v1/assets/BTC/analysis",
        params={"asset_class": "crypto", "interval": "15m", "outputsize": 250})
    assert response.status_code == 200
    body = response.json()
    assert len(body["candles"]) == 60
    assert body["signal"]["decision"] == "WAIT"
    assert body["indicators"]["ema_20"] is not None
    assert body["data_status"] == "live"
    assert body["cache_hit"] is False
    assert body["quota"]["credits_used_day"] == 4
    assert len(transport.requests) == 4
    assert body["analysis_meta"]["credits_spent"] == 4
    assert body["analysis_meta"]["depth"] == "full"
    assert body["decision_report"]["decision"] == "WAIT"
    assert body["decision_report"]["reason_codes"] != ["STRATEGY_NOT_VALIDATED"]
    assert body["indicator_series"]["series"]["ema_20"]


def test_repeat_view_and_old_endpoints_hit_cache(client):
    test_client, transport, _, _ = client
    params = {"asset_class": "crypto", "interval": "15m", "outputsize": 250}
    test_client.get("/api/v1/assets/BTC/analysis", params=params)
    assert len(transport.requests) == 4  # cold full analysis

    again = test_client.get("/api/v1/assets/BTC/analysis", params=params).json()
    assert again["cache_hit"] is True
    assert again["analysis_meta"]["credits_spent"] == 0
    assert len(transport.requests) == 4  # repeat within TTL: zero credits

    # Legacy endpoints share the same cache entry.
    candles = test_client.get("/api/v1/candles",
                              params={"symbol": "BTC", **params}).json()
    assert candles["cache_hit"] is True
    analysis = test_client.get("/api/v1/analysis",
                               params={"symbol": "BTC", **params}).json()
    assert analysis["cache_hit"] is True
    assert len(transport.requests) == 4  # legacy lite shares the cache


def test_watchlist_shows_cached_price_after_fetch(client):
    test_client, transport, _, _ = client
    test_client.get("/api/v1/assets/BTC/analysis",
                    params={"asset_class": "crypto", "interval": "15m"})
    watchlist = test_client.get("/api/v1/watchlist").json()
    btc = next(i for i in watchlist if i["symbol"] == "BTC")
    assert btc["cached_price"] is not None
    assert btc["cached_price_source"].startswith("candles:")
    eth = next(i for i in watchlist if i["symbol"] == "ETH")
    assert eth["cached_price"] is None  # never fetched, never fabricated
    assert len(transport.requests) == 4


def test_quota_endpoint(client):
    test_client, _, _, _ = client
    test_client.get("/api/v1/assets/BTC/analysis",
                    params={"asset_class": "crypto", "interval": "15m"})
    quota = test_client.get("/api/v1/quota").json()
    assert quota["credits_used_day"] == 4  # one cold full analysis
    assert quota["credits_remaining_day"] == 796
    assert quota["credits_per_minute_limit"] == 7
    assert quota["exhausted"] is False
    assert quota["last_successful_update"] is not None


def test_validation_errors(client):
    test_client, transport, _, _ = client
    assert test_client.get("/api/v1/assets/DOGE/analysis",
                           params={"asset_class": "crypto"}).status_code == 422
    assert test_client.get("/api/v1/assets/BTC/analysis",
                           params={"asset_class": "crypto",
                                   "interval": "3m"}).status_code == 422
    assert transport.requests == []


def test_shared_secret_guard(client, monkeypatch):
    test_client, _, _, _ = client
    monkeypatch.setattr(settings, "atlas_api_shared_secret", "s3cret-test-value")
    assert test_client.get("/api/v1/assets/BTC/analysis",
                           params={"asset_class": "crypto"}).status_code == 401
    assert test_client.get(
        "/api/v1/assets/BTC/analysis", params={"asset_class": "crypto"},
        headers={"X-ATLAS-Key": "wrong"}).status_code == 401
    assert test_client.get(
        "/api/v1/assets/BTC/analysis", params={"asset_class": "crypto"},
        headers={"X-ATLAS-Key": "s3cret-test-value"}).status_code == 200
    # Health stays open for platform health checks.
    assert test_client.get("/api/v1/health").status_code == 200


def test_rate_limiting(monkeypatch):
    service, transport, _ = make_service(time_series_handler(ROWS))
    monkeypatch.setattr(main.market_module, "service", service)
    monkeypatch.setattr(settings, "rate_limit_per_minute", 3)
    monkeypatch.setattr(settings, "atlas_api_shared_secret", "")
    main.rate_limiter.reset()
    with TestClient(main.app) as test_client:
        for _ in range(3):
            assert test_client.get("/api/v1/watchlist").status_code == 200
        blocked = test_client.get("/api/v1/watchlist")
        assert blocked.status_code == 429
        assert blocked.json()["error"] == "RATE_LIMITED"
        assert "Retry-After" in blocked.headers
        # Health has its own, higher bucket.
        assert test_client.get("/api/v1/health").status_code == 200
    main.rate_limiter.reset()


def test_provider_not_configured_is_503_not_500(monkeypatch):
    def handler(request):
        raise AssertionError("provider must not be called without a key")

    service, transport, _ = make_service(handler)
    service.provider._api_key = ""  # force unconfigured
    monkeypatch.setattr(main.market_module, "service", service)
    monkeypatch.setattr(settings, "atlas_api_shared_secret", "")
    main.rate_limiter.reset()
    with TestClient(main.app) as test_client:
        response = test_client.get("/api/v1/assets/BTC/analysis",
                                   params={"asset_class": "crypto"})
        assert response.status_code == 503
        assert response.json()["error"] == "DATA_PROVIDER_NOT_CONFIGURED"
    assert transport.requests == []
    # No quota credit was burned on the impossible request.
    assert service.quota.snapshot()["credits_used_day"] == 0
    main.rate_limiter.reset()


def test_quota_exhausted_is_429_with_reset(monkeypatch):
    service, transport, _ = make_service(time_series_handler(ROWS), per_day=1)
    monkeypatch.setattr(main.market_module, "service", service)
    monkeypatch.setattr(settings, "atlas_api_shared_secret", "")
    main.rate_limiter.reset()
    with TestClient(main.app) as test_client:
        first = test_client.get("/api/v1/assets/BTC/analysis",
                                params={"asset_class": "crypto"})
        assert first.status_code == 200
        # Graceful degradation: visible TF served, optional TFs missing.
        assert first.json()["analysis_meta"]["missing_timeframes"]
        # Different asset = cache miss = needs a credit that is spent.
        response = test_client.get("/api/v1/assets/ETH/analysis",
                                   params={"asset_class": "crypto"})
        assert response.status_code == 429
        body = response.json()
        assert body["error"] == "QUOTA_EXHAUSTED"
        assert body["scope"] == "day"
        assert body["reset_at"].startswith("2026-12-15")
    main.rate_limiter.reset()


def test_provider_429_surfaces_typed_not_500(monkeypatch):
    def handler(request):
        return httpx.Response(429, json={"code": 429, "message": "slow",
                                         "status": "error"},
                              headers={"Retry-After": "0"})

    service, _, _ = make_service(handler, max_retries=0)
    monkeypatch.setattr(main.market_module, "service", service)
    monkeypatch.setattr(settings, "atlas_api_shared_secret", "")
    main.rate_limiter.reset()
    with TestClient(main.app) as test_client:
        response = test_client.get("/api/v1/assets/BTC/analysis",
                                   params={"asset_class": "crypto"})
        assert response.status_code == 429
        assert response.json()["error"] == "PROVIDER_RATE_LIMITED"
    main.rate_limiter.reset()
