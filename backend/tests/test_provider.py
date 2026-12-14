"""Provider parsing + typed error mapping (mocked transport, no network)."""

from datetime import datetime, timezone

import httpx
import pytest

from app.providers.twelve_data import (
    ProviderAuthError,
    ProviderBadSymbolError,
    ProviderInvalidResponseError,
    ProviderNetworkError,
    ProviderNotConfigured,
    ProviderRateLimitError,
    ProviderTimeoutError,
    TwelveDataProvider,
    parse_candle_datetime,
)
from conftest import CountingTransport, candle_rows, time_series_handler

NOW = datetime(2026, 12, 14, 15, 0, tzinfo=timezone.utc)


def provider_with(handler, api_key="test-key"):
    transport = CountingTransport(handler)
    return TwelveDataProvider(api_key=api_key, transport=transport,
                              clock=lambda: NOW), transport


def test_parse_intraday_and_date_only():
    assert parse_candle_datetime("2026-12-14 14:45:00") == datetime(
        2026, 12, 14, 14, 45, tzinfo=timezone.utc)
    # 1D bug: date-only strings must parse (midnight UTC).
    assert parse_candle_datetime("2026-12-14") == datetime(
        2026, 12, 14, tzinfo=timezone.utc)


async def test_candles_request_timezone_utc_and_parse():
    rows = candle_rows(datetime(2026, 12, 14, 14, 45, tzinfo=timezone.utc), 5, 900)
    provider, transport = provider_with(time_series_handler(rows))
    result = await provider.candles("BTC/USD", "15min", 250)
    assert len(result["candles"]) == 5
    assert result["candles"][-1]["datetime"].tzinfo == timezone.utc
    url = str(transport.requests[0].url)
    assert "timezone=UTC" in url
    assert "interval=15min" in url


async def test_daily_candles_date_only_end_to_end():
    rows = [
        {"datetime": "2026-12-11", "open": "10", "high": "11", "low": "9",
         "close": "10.5", "volume": "5"},
        {"datetime": "2026-12-14", "open": "10.5", "high": "12", "low": "10",
         "close": "11.5", "volume": "6"},
    ]
    provider, _ = provider_with(time_series_handler(rows))
    result = await provider.candles("AAPL", "1day", 250)
    assert [c["datetime"].day for c in result["candles"]] == [11, 14]
    # Today's daily candle is still in progress at 15:00 UTC.
    assert result["candles"][-1]["complete"] is False
    assert result["candles"][0]["complete"] is True


async def test_dedupe_sort_gaps_and_skipped_rows():
    end = datetime(2026, 12, 14, 14, 45, tzinfo=timezone.utc)
    rows = candle_rows(end, 5, 900)
    rows = list(reversed(rows))  # unsorted input must be sorted
    rows.append(dict(rows[0]))  # duplicate timestamp
    rows.append({"datetime": "garbage", "open": "x", "high": "1",
                 "low": "1", "close": "1"})  # skipped
    # Remove one interior candle to create a gap.
    rows = [r for r in rows if r["datetime"] != "2026-12-14 14:15:00"]
    provider, _ = provider_with(time_series_handler(rows))
    result = await provider.candles("BTC/USD", "15min", 250)
    times = [c["datetime"] for c in result["candles"]]
    assert times == sorted(times)
    assert result["duplicates_removed"] == 1
    assert result["skipped_rows"] == 1
    assert len(result["gaps"]) == 1
    assert result["gaps"][0]["missing_intervals"] == 1


async def test_in_progress_candle_flag():
    # Latest 15m candle opened 14:45, now 15:00 -> just closed, complete.
    rows = candle_rows(datetime(2026, 12, 14, 14, 45, tzinfo=timezone.utc), 3, 900)
    provider, _ = provider_with(time_series_handler(rows))
    result = await provider.candles("BTC/USD", "15min", 250)
    assert result["candles"][-1]["complete"] is True
    # Latest opened 15:00 (current interval) -> in progress.
    rows = candle_rows(datetime(2026, 12, 14, 15, 0, tzinfo=timezone.utc), 3, 900)
    provider, _ = provider_with(time_series_handler(rows))
    result = await provider.candles("BTC/USD", "15min", 250)
    assert result["candles"][-1]["complete"] is False


@pytest.mark.parametrize("status,body,expected", [
    (429, {"code": 429, "message": "slow down", "status": "error"}, ProviderRateLimitError),
    (401, {"code": 401, "message": "bad key", "status": "error"}, ProviderAuthError),
    (403, {"code": 403, "message": "forbidden", "status": "error"}, ProviderAuthError),
    (400, {"code": 400, "message": "bad symbol", "status": "error"}, ProviderBadSymbolError),
    (404, {"code": 404, "message": "not found", "status": "error"}, ProviderBadSymbolError),
])
async def test_error_mapping(status, body, expected):
    provider, _ = provider_with(lambda req: httpx.Response(status, json=body))
    with pytest.raises(expected):
        await provider.candles("BTC/USD", "15min", 250)


async def test_rate_limit_retry_after_header():
    provider, _ = provider_with(lambda req: httpx.Response(
        429, json={"code": 429, "message": "slow", "status": "error"},
        headers={"Retry-After": "42"}))
    with pytest.raises(ProviderRateLimitError) as exc:
        await provider.quote("BTC/USD")
    assert exc.value.retry_after == 42.0
    assert exc.value.http_status == 429


async def test_timeout_and_network_errors_are_typed():
    def timeout_handler(req):
        raise httpx.ConnectTimeout("timed out", request=req)

    provider, _ = provider_with(timeout_handler)
    with pytest.raises(ProviderTimeoutError):
        await provider.quote("BTC/USD")

    def network_handler(req):
        raise httpx.ConnectError("refused", request=req)

    provider, _ = provider_with(network_handler)
    with pytest.raises(ProviderNetworkError):
        await provider.quote("BTC/USD")


async def test_invalid_payloads():
    provider, _ = provider_with(lambda req: httpx.Response(200, text="<html>nope"))
    with pytest.raises(ProviderInvalidResponseError):
        await provider.quote("BTC/USD")

    provider, _ = provider_with(lambda req: httpx.Response(200, json={"status": "ok"}))
    with pytest.raises(ProviderInvalidResponseError):
        await provider.candles("BTC/USD", "15min", 250)

    provider, _ = provider_with(lambda req: httpx.Response(
        200, json={"close": "not-a-number", "timestamp": 1}))
    with pytest.raises(ProviderInvalidResponseError):
        await provider.quote("BTC/USD")


async def test_missing_key_raises_not_configured_without_request():
    provider, transport = provider_with(time_series_handler([]), api_key="")
    with pytest.raises(ProviderNotConfigured):
        await provider.candles("BTC/USD", "15min", 250)
    assert transport.requests == []


async def test_quote_parsing():
    provider, transport = provider_with(lambda req: httpx.Response(200, json={
        "close": "123.45", "timestamp": int(NOW.timestamp()), "currency": "USD"}))
    quote = await provider.quote("AAPL")
    assert quote["price"] == 123.45
    assert quote["timestamp"] == NOW
    assert "timezone=UTC" in str(transport.requests[0].url)
