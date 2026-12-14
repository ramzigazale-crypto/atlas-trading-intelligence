"""Cache TTL/hit behaviour + quota ledger, single-flight, backoff."""

import asyncio
import json
from datetime import datetime, timezone

import pytest

from app.core.cache import MarketCache, outputsize_bucket
from app.core.quota import (
    PRIORITY_BACKGROUND,
    PRIORITY_INTERACTIVE,
    QuotaExhaustedError,
    QuotaManager,
)
from app.providers.twelve_data import ProviderRateLimitError
from conftest import FakeClock

START = datetime(2026, 12, 14, 15, 0, tzinfo=timezone.utc)


# -- cache -------------------------------------------------------------------

def test_outputsize_buckets():
    assert outputsize_bucket(50) == 100
    assert outputsize_bucket(200) == 250
    assert outputsize_bucket(250) == 250
    assert outputsize_bucket(500) == 500


def test_cache_hit_age_and_ttl_expiry():
    clock = FakeClock(START)
    cache = MarketCache(clock=clock.epoch)
    cache.put_candles("BTC", "crypto", "15m", 250, {"candles": [1]})
    key = MarketCache.candle_key("BTC", "crypto", "15m", 200)  # same bucket
    hit = cache.get(key)
    assert hit is not None and hit.age_seconds == 0
    clock.advance(120)
    hit = cache.get(key)
    assert hit is not None and hit.age_seconds == 120
    clock.advance(181)  # 301s > 300s TTL for 15m
    assert cache.get(key) is None
    # peek still sees it for honest "last cached" display
    cache.put_candles("BTC", "crypto", "15m", 250, {"candles": [1]})
    clock.advance(10_000)
    assert cache.get(key) is None
    assert cache.peek(key) is not None


def test_cache_ttl_per_interval():
    clock = FakeClock(START)
    cache = MarketCache(clock=clock.epoch)
    cache.put_candles("BTC", "crypto", "1m", 250, {"candles": []})
    cache.put_candles("BTC", "crypto", "1D", 250, {"candles": []})
    clock.advance(61)
    assert cache.get(MarketCache.candle_key("BTC", "crypto", "1m", 250)) is None
    assert cache.get(MarketCache.candle_key("BTC", "crypto", "1D", 250)) is not None


def test_latest_cached_price_from_candles_and_quote():
    clock = FakeClock(START)
    cache = MarketCache(clock=clock.epoch)
    assert cache.latest_cached_price("BTC", "crypto") is None
    cache.put_candles("BTC", "crypto", "15m", 250,
                      {"candles": [{"close": 111.0}, {"close": 222.0}]})
    found = cache.latest_cached_price("BTC", "crypto")
    assert found["price"] == 222.0 and found["source"] == "candles:15m"
    clock.advance(10)
    cache.put_quote("BTC", "crypto", {"price": 333.0})
    found = cache.latest_cached_price("BTC", "crypto")
    assert found["price"] == 333.0 and found["source"] == "quote"


# -- quota -------------------------------------------------------------------

def make_quota(clock, **kwargs):
    kwargs.setdefault("state_path", None)
    return QuotaManager(clock=clock.epoch, sleep=clock.sleep, **kwargs)


async def test_minute_cap_waits_for_slot():
    clock = FakeClock(START)
    quota = make_quota(clock, per_minute=3, per_day=100, max_wait_seconds=120)
    for _ in range(3):
        await quota.acquire()
    assert quota.snapshot()["credits_remaining_minute"] == 0
    # 4th acquire waits (fake sleep advances clock) until window slides.
    await quota.acquire()
    assert clock.now > START
    assert quota.snapshot()["credits_used_day"] == 4


async def test_minute_cap_exhausted_when_wait_too_long():
    clock = FakeClock(START)
    quota = make_quota(clock, per_minute=1, per_day=100, max_wait_seconds=5)
    await quota.acquire()
    with pytest.raises(QuotaExhaustedError) as exc:
        await quota.acquire()
    assert exc.value.scope == "minute"
    assert exc.value.reset_at > START


async def test_day_cap_exhausted_with_reset_at_midnight_utc():
    clock = FakeClock(START)
    quota = make_quota(clock, per_minute=100, per_day=2)
    await quota.acquire()
    await quota.acquire()
    with pytest.raises(QuotaExhaustedError) as exc:
        await quota.acquire()
    assert exc.value.scope == "day"
    assert exc.value.reset_at == datetime(2026, 12, 15, 0, 0, tzinfo=timezone.utc)
    snap = quota.snapshot()
    assert snap["exhausted"] is True
    assert snap["credits_remaining_day"] == 0


async def test_day_counter_resets_next_day():
    clock = FakeClock(START)
    quota = make_quota(clock, per_minute=100, per_day=1)
    await quota.acquire()
    clock.advance(10 * 3600)  # next UTC day
    await quota.acquire()  # must not raise
    assert quota.snapshot()["credits_used_day"] == 1


async def test_background_yields_last_slots():
    clock = FakeClock(START)
    quota = make_quota(clock, per_minute=3, per_day=100, max_wait_seconds=0.1)
    await quota.acquire(PRIORITY_INTERACTIVE)  # 1 used; background limit = 1
    with pytest.raises(QuotaExhaustedError):
        await quota.acquire(PRIORITY_BACKGROUND)
    await quota.acquire(PRIORITY_INTERACTIVE)  # interactive still allowed


async def test_single_flight_dedupes_concurrent_calls():
    clock = FakeClock(START)
    quota = make_quota(clock, per_minute=7, per_day=800)
    calls = 0

    async def factory():
        nonlocal calls
        calls += 1
        await asyncio.sleep(0.01)
        return {"ok": True}

    results = await asyncio.gather(*[
        quota.execute("candles:BTC:crypto:15m:250", factory) for _ in range(5)
    ])
    assert calls == 1
    assert all(r == {"ok": True} for r in results)
    assert quota.snapshot()["credits_used_day"] == 1  # one credit total


async def test_backoff_on_provider_429_then_success():
    clock = FakeClock(START)
    quota = make_quota(clock, per_minute=7, per_day=800,
                       backoff_base_seconds=2.0, max_retries=2)
    attempts = 0

    async def factory():
        nonlocal attempts
        attempts += 1
        if attempts < 3:
            raise ProviderRateLimitError("slow down")  # no retry-after
        return "done"

    assert await quota.execute("k", factory) == "done"
    assert attempts == 3
    # Backoff sleeps: 2s then 4s (fake clock advanced, no real waiting).
    assert (clock.now - START).total_seconds() == 6
    # Each attempt consumed a credit.
    assert quota.snapshot()["credits_used_day"] == 3


async def test_backoff_honours_retry_after_and_gives_up():
    clock = FakeClock(START)
    quota = make_quota(clock, per_minute=7, per_day=800, max_retries=1)

    async def factory():
        raise ProviderRateLimitError("slow down", retry_after=10.0)

    with pytest.raises(ProviderRateLimitError):
        await quota.execute("k", factory)
    assert (clock.now - START).total_seconds() == 10


async def test_quota_state_persists_to_json(tmp_path):
    clock = FakeClock(START)
    path = tmp_path / "quota_state.json"
    quota = QuotaManager(per_minute=7, per_day=800, state_path=path,
                         clock=clock.epoch, sleep=clock.sleep)
    await quota.acquire()
    quota.record_success()
    data = json.loads(path.read_text())
    assert data["day_used"] == 1

    # A fresh manager (simulated restart) reloads the ledger.
    quota2 = QuotaManager(per_minute=7, per_day=800, state_path=path,
                          clock=clock.epoch, sleep=clock.sleep)
    snap = quota2.snapshot()
    assert snap["credits_used_day"] == 1
    assert snap["credits_used_minute"] == 1
    assert snap["last_successful_update"] is not None


async def test_quota_state_tolerates_corrupt_file(tmp_path):
    clock = FakeClock(START)
    path = tmp_path / "quota_state.json"
    path.write_text("{not json")
    quota = QuotaManager(per_minute=7, per_day=800, state_path=path,
                         clock=clock.epoch, sleep=clock.sleep)
    await quota.acquire()  # must not raise
    assert quota.snapshot()["credits_used_day"] == 1
