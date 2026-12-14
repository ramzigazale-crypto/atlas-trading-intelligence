"""In-process market-data cache (Phase 0).

Keyed by (symbol, asset_class, interval, outputsize-bucket) for candle
series and (symbol, asset_class) for quotes. Interval-aware TTLs keep
repeat views at zero provider credits while never presenting cached data
as live: every hit reports its age.

Thread/async safe: all operations are synchronous dict access guarded by
a threading.Lock, so they are safe from both sync and async callers.
"""

from __future__ import annotations

import threading
import time
from dataclasses import dataclass
from typing import Any

# Seconds a candle series may be served from cache, per interval.
CANDLE_TTL_SECONDS = {
    "1m": 60,
    "5m": 120,
    "15m": 300,
    "30m": 600,
    "1h": 1800,
    "4h": 7200,
    "1D": 21600,
}
QUOTE_TTL_SECONDS = 60

# Requests are rounded up to a bucket so e.g. outputsize=200 and 250 share
# one provider fetch (the larger series is sliced on serve).
# 2000 exists for Phase 1 multi-timeframe analysis (15m x2000 derives
# 30m/1h with EMA200 stability; still 1 provider credit).
OUTPUTSIZE_BUCKETS = (100, 250, 500, 1000, 2000)


def outputsize_bucket(outputsize: int) -> int:
    for bucket in OUTPUTSIZE_BUCKETS:
        if outputsize <= bucket:
            return bucket
    return outputsize


@dataclass
class CacheEntry:
    value: Any
    stored_at: float  # epoch seconds (injected clock)
    ttl: float


@dataclass
class CacheHit:
    value: Any
    age_seconds: float
    stored_at: float


class MarketCache:
    def __init__(self, clock=time.time):
        self._clock = clock
        self._lock = threading.Lock()
        self._entries: dict[tuple, CacheEntry] = {}

    # -- generic ---------------------------------------------------------
    def get(self, key: tuple) -> CacheHit | None:
        """Fresh hit only. Expired entries are kept (not evicted) so peek()
        can still report the last cached value honestly; the next put()
        overwrites them."""
        now = self._clock()
        with self._lock:
            entry = self._entries.get(key)
            if entry is None:
                return None
            age = now - entry.stored_at
            if age > entry.ttl:
                return None
            return CacheHit(value=entry.value, age_seconds=age, stored_at=entry.stored_at)

    def peek(self, key: tuple) -> CacheHit | None:
        """Hit regardless of TTL expiry (for honest 'last cached' display).

        Never use this to serve analysis as if fresh.
        """
        now = self._clock()
        with self._lock:
            entry = self._entries.get(key)
            if entry is None:
                return None
            return CacheHit(value=entry.value, age_seconds=now - entry.stored_at,
                            stored_at=entry.stored_at)

    def put(self, key: tuple, value: Any, ttl: float) -> None:
        with self._lock:
            self._entries[key] = CacheEntry(value=value, stored_at=self._clock(), ttl=ttl)

    def clear(self) -> None:
        with self._lock:
            self._entries.clear()

    def keys(self) -> list[tuple]:
        with self._lock:
            return list(self._entries.keys())

    # -- typed helpers ---------------------------------------------------
    @staticmethod
    def candle_key(symbol: str, asset_class: str, interval: str, outputsize: int) -> tuple:
        return ("candles", symbol.upper(), asset_class, interval, outputsize_bucket(outputsize))

    @staticmethod
    def quote_key(symbol: str, asset_class: str) -> tuple:
        return ("quote", symbol.upper(), asset_class)

    def put_candles(self, symbol: str, asset_class: str, interval: str,
                    outputsize: int, value: Any) -> None:
        ttl = CANDLE_TTL_SECONDS.get(interval, 300)
        self.put(self.candle_key(symbol, asset_class, interval, outputsize), value, ttl)

    def put_quote(self, symbol: str, asset_class: str, value: Any) -> None:
        self.put(self.quote_key(symbol, asset_class), value, QUOTE_TTL_SECONDS)

    def latest_cached_price(self, symbol: str, asset_class: str) -> dict | None:
        """Most recently stored price for a symbol, from cache only.

        Checks the cached quote and every cached candle series (last close).
        Returns None if nothing is cached — callers must show '—', never
        trigger a provider fetch for a watchlist row.
        """
        symbol = symbol.upper()
        best: dict | None = None
        quote_hit = self.peek(self.quote_key(symbol, asset_class))
        if quote_hit is not None:
            best = {"price": quote_hit.value["price"], "stored_at": quote_hit.stored_at,
                    "age_seconds": quote_hit.age_seconds, "source": "quote"}
        for key in self.keys():
            if len(key) == 5 and key[0] == "candles" and key[1] == symbol and key[2] == asset_class:
                hit = self.peek(key)
                if hit is None:
                    continue
                candles = hit.value.get("candles") or []
                if not candles:
                    continue
                candidate = {"price": candles[-1]["close"], "stored_at": hit.stored_at,
                             "age_seconds": hit.age_seconds, "source": f"candles:{key[3]}"}
                if best is None or candidate["stored_at"] > best["stored_at"]:
                    best = candidate
        return best
