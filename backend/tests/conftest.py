"""Shared test fixtures. All market data here is synthetic TEST data,
served through httpx MockTransport — no network, no real API key."""

import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import httpx
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.core.cache import MarketCache  # noqa: E402
from app.core.quota import QuotaManager  # noqa: E402
from app.providers.twelve_data import TwelveDataProvider  # noqa: E402
from app.services.market import MarketService  # noqa: E402
from app.services.news import NewsService  # noqa: E402


class FakeClock:
    """Epoch clock + async sleep that advances it (no real waiting)."""

    def __init__(self, start: datetime):
        self.now = start

    def epoch(self) -> float:
        return self.now.timestamp()

    def dt(self) -> datetime:
        return self.now

    async def sleep(self, seconds: float) -> None:
        self.now += timedelta(seconds=seconds)

    def advance(self, seconds: float) -> None:
        self.now += timedelta(seconds=seconds)


# A Monday, mid US session (15:00 UTC = 10:00 EST).
MONDAY_1500_UTC = datetime(2026, 12, 14, 15, 0, tzinfo=timezone.utc)


def candle_rows(end: datetime, count: int, step_seconds: int, base: float = 100.0):
    """Synthetic ascending candle rows ending at `end` (open times)."""
    rows = []
    for i in range(count):
        t = end - timedelta(seconds=step_seconds * (count - 1 - i))
        price = base + i * 0.1
        rows.append({
            "datetime": t.strftime("%Y-%m-%d %H:%M:%S"),
            "open": str(price), "high": str(price + 1),
            "low": str(price - 1), "close": str(price + 0.5),
            "volume": "1000",
        })
    return rows


class CountingTransport(httpx.AsyncBaseTransport):
    """MockTransport wrapper that counts requests and records URLs."""

    def __init__(self, handler):
        self.handler = handler
        self.requests: list[httpx.Request] = []

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        return self.handler(request)


def make_service(handler, clock: FakeClock | None = None, **quota_kwargs):
    """MarketService wired to a mocked provider + fake clock."""
    clock = clock or FakeClock(MONDAY_1500_UTC)
    transport = CountingTransport(handler)
    provider = TwelveDataProvider(
        api_key="test-key", transport=transport, clock=clock.dt)
    cache = MarketCache(clock=clock.epoch)
    quota = QuotaManager(clock=clock.epoch, sleep=clock.sleep,
                         state_path=None, **quota_kwargs)
    # Phase 3: in-memory DB + news disabled (no network in tests;
    # news tests inject their own mock-transport NewsService).
    service = MarketService(
        provider=provider, cache=cache, quota=quota,
        clock=clock.dt, scanner_state_path="", db_path=":memory:",
        news_service=NewsService(feeds=[], clock=clock.dt))
    return service, transport, clock


def time_series_handler(rows):
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={
            "meta": {"symbol": "BTC/USD", "interval": "15min"},
            "values": rows,
            "status": "ok",
        })
    return handler


@pytest.fixture
def monday_clock():
    return FakeClock(MONDAY_1500_UTC)
