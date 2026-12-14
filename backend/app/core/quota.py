"""Provider credit quota manager (Phase 0).

Twelve Data free tier: 8 credits/minute, 800/day (resets midnight UTC).
This manager keeps ATLAS inside a configurable budget (default 7/min,
800/day) with:

- a sliding-window per-minute ledger + per-day counter, persisted to a
  JSON file (tolerates ephemeral disk: unreadable/unwritable state simply
  starts fresh, it never crashes a request);
- QUOTA_EXHAUSTED state with reset time when a budget is spent;
- single-flight dedupe: concurrent identical provider requests share one
  call (and one credit);
- two priority lanes: "interactive" (user waiting) vs "background"
  (scanner refresh etc. — background yields the last slots);
- bounded exponential backoff on provider 429, honouring Retry-After.

Clock and sleep are injectable for deterministic tests. Every provider
attempt (including a 429'd retry) consumes a credit, matching how the
provider counts requests.
"""

from __future__ import annotations

import asyncio
import json
import os
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Awaitable, Callable, TypeVar

from app.providers.twelve_data import ProviderRateLimitError

T = TypeVar("T")

PRIORITY_INTERACTIVE = "interactive"
PRIORITY_BACKGROUND = "background"
# Background work may not consume the final N minute-slots.
BACKGROUND_RESERVE = 2


class QuotaExhaustedError(Exception):
    code = "QUOTA_EXHAUSTED"
    http_status = 429

    def __init__(self, message: str, *, reset_at: datetime, scope: str):
        super().__init__(message)
        self.reset_at = reset_at
        self.scope = scope  # "minute" | "day"

    @property
    def retry_after(self) -> float:
        return max(0.0, (self.reset_at - datetime.now(timezone.utc)).total_seconds())


class QuotaManager:
    def __init__(
        self,
        per_minute: int = 7,
        per_day: int = 800,
        state_path: str | Path | None = None,
        clock: Callable[[], float] = time.time,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
        max_wait_seconds: float = 30.0,
        max_retries: int = 2,
        backoff_base_seconds: float = 2.0,
        backoff_cap_seconds: float = 30.0,
    ):
        self.per_minute = per_minute
        self.per_day = per_day
        self.state_path = Path(state_path) if state_path else None
        self._clock = clock
        self._sleep = sleep
        self.max_wait_seconds = max_wait_seconds
        self.max_retries = max_retries
        self.backoff_base_seconds = backoff_base_seconds
        self.backoff_cap_seconds = backoff_cap_seconds

        self._lock = asyncio.Lock()
        self._inflight: dict[str, asyncio.Task] = {}
        self._minute_timestamps: list[float] = []  # epoch seconds, last 60s
        self._day: str = self._today()
        self._day_used: int = 0
        self._last_success_at: float | None = None
        self._load_state()

    # -- time helpers ----------------------------------------------------
    def _now(self) -> datetime:
        return datetime.fromtimestamp(self._clock(), tz=timezone.utc)

    def _today(self) -> str:
        return self._now().strftime("%Y-%m-%d")

    def _day_reset_at(self) -> datetime:
        now = self._now()
        return (now + timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0)

    def _prune(self) -> None:
        now = self._clock()
        self._minute_timestamps = [t for t in self._minute_timestamps if now - t < 60.0]
        today = self._today()
        if today != self._day:
            self._day = today
            self._day_used = 0

    # -- persistence (best-effort) ---------------------------------------
    def _load_state(self) -> None:
        if not self.state_path:
            return
        try:
            data = json.loads(self.state_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return
        if not isinstance(data, dict):
            return
        if data.get("day") == self._today():
            self._day_used = int(data.get("day_used") or 0)
        now = self._clock()
        self._minute_timestamps = [
            float(t) for t in data.get("minute_timestamps", [])
            if isinstance(t, (int, float)) and now - float(t) < 60.0
        ]
        last = data.get("last_success_at")
        self._last_success_at = float(last) if isinstance(last, (int, float)) else None

    def _save_state(self) -> None:
        if not self.state_path:
            return
        try:
            self.state_path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.state_path.with_suffix(".tmp")
            tmp.write_text(json.dumps({
                "day": self._day,
                "day_used": self._day_used,
                "minute_timestamps": self._minute_timestamps,
                "last_success_at": self._last_success_at,
            }), encoding="utf-8")
            os.replace(tmp, self.state_path)
        except OSError:
            pass  # ephemeral/read-only disk must never break requests

    # -- status ------------------------------------------------------------
    def snapshot(self) -> dict:
        self._prune()
        minute_used = len(self._minute_timestamps)
        exhausted = self._day_used >= self.per_day or minute_used >= self.per_minute
        reset_at = None
        if self._day_used >= self.per_day:
            reset_at = self._day_reset_at()
        elif minute_used >= self.per_minute and self._minute_timestamps:
            reset_at = datetime.fromtimestamp(
                min(self._minute_timestamps) + 60.0, tz=timezone.utc)
        return {
            "credits_per_minute_limit": self.per_minute,
            "credits_used_minute": minute_used,
            "credits_remaining_minute": max(0, self.per_minute - minute_used),
            "credits_per_day_limit": self.per_day,
            "credits_used_day": self._day_used,
            "credits_remaining_day": max(0, self.per_day - self._day_used),
            "exhausted": exhausted,
            "reset_at": reset_at,
            "last_successful_update": (
                datetime.fromtimestamp(self._last_success_at, tz=timezone.utc)
                if self._last_success_at else None
            ),
        }

    # -- credit acquisition ------------------------------------------------
    def _try_consume_locked(self, priority: str) -> float | None:
        """Consume one credit if allowed. Returns wait-seconds if the
        minute window is full, raises QuotaExhaustedError if day is spent.
        Caller must hold self._lock."""
        self._prune()
        if self._day_used >= self.per_day:
            raise QuotaExhaustedError(
                "Daily market-data credit budget exhausted.",
                reset_at=self._day_reset_at(), scope="day")
        limit = self.per_minute
        if priority == PRIORITY_BACKGROUND:
            limit = max(0, self.per_minute - BACKGROUND_RESERVE)
        if len(self._minute_timestamps) < limit:
            now = self._clock()
            self._minute_timestamps.append(now)
            self._day_used += 1
            self._save_state()
            return None
        if self._minute_timestamps:
            return max(0.05, min(self._minute_timestamps) + 60.0 - self._clock())
        return 1.0  # background with limit 0; re-check shortly

    async def acquire(self, priority: str = PRIORITY_INTERACTIVE) -> None:
        """Wait (bounded) for a credit slot, then consume one credit."""
        deadline = self._clock() + self.max_wait_seconds
        while True:
            async with self._lock:
                wait = self._try_consume_locked(priority)
            if wait is None:
                return
            if self._clock() + wait > deadline:
                reset_at = datetime.fromtimestamp(self._clock() + wait, tz=timezone.utc)
                raise QuotaExhaustedError(
                    "Per-minute market-data credit budget exhausted; retry shortly.",
                    reset_at=reset_at, scope="minute")
            await self._sleep(wait)

    def record_success(self) -> None:
        self._last_success_at = self._clock()
        self._save_state()

    # -- execution: single-flight + quota + backoff ------------------------
    async def execute(
        self,
        key: str,
        factory: Callable[[], Awaitable[T]],
        priority: str = PRIORITY_INTERACTIVE,
        max_retries: int | None = None,
    ) -> T:
        """Run factory() as the single in-flight call for `key`.

        Concurrent callers with the same key await the same task: one
        provider request, one credit. Provider 429s retry with bounded
        exponential backoff (each attempt consumes a credit).
        ``max_retries=0`` (scanner refresh) makes the credit cost of a
        call exactly one attempt, so a hard budget cap cannot be
        breached by retries.
        """
        async with self._lock:
            task = self._inflight.get(key)
            if task is None:
                task = asyncio.ensure_future(
                    self._run_with_backoff(factory, priority, max_retries))
                self._inflight[key] = task

                def _cleanup(_t, k=key):
                    self._inflight.pop(k, None)

                task.add_done_callback(_cleanup)
        # Shield so one caller cancelling doesn't kill the shared call.
        return await asyncio.shield(task)

    async def _run_with_backoff(self, factory, priority, max_retries=None):
        retries = self.max_retries if max_retries is None else max_retries
        attempt = 0
        while True:
            await self.acquire(priority)
            try:
                result = await factory()
            except ProviderRateLimitError as exc:
                if attempt >= retries:
                    raise
                delay = exc.retry_after
                if delay is None:
                    delay = self.backoff_base_seconds * (2 ** attempt)
                delay = min(delay, self.backoff_cap_seconds)
                attempt += 1
                await self._sleep(delay)
                continue
            self.record_success()
            return result
