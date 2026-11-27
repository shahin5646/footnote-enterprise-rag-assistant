"""Per-user sliding-window rate limits (Redis + in-process fallback) and global concurrency guard (§9)."""

from __future__ import annotations

import asyncio
import math
import time
import uuid
from collections import deque
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Literal

from fastapi import HTTPException, Request, status

from app.core.config import settings
from app.resilience.redis_client import AsyncRedisClient, RedisUnavailableError
from app.safety.scope_check import BLOCK_MESSAGES

RateLimitBackend = Literal["redis", "memory"]


def retry_after_window(window_seconds: float, oldest_ts: float, now: float) -> int:
    """Compute whole seconds until the oldest entry expires from a sliding window."""
    return max(1, math.ceil(window_seconds - max(0.0, now - oldest_ts)))


@dataclass(frozen=True)
class RateLimitDecision:
    """Result of evaluating one request against per-user sliding-window quotas."""

    allowed: bool
    remaining: int
    retry_after_seconds: int
    backend: RateLimitBackend
    reason: str | None = None


def raise_rate_limited(retry_after_seconds: int) -> None:
    """Raise canonical HTTP 429 with integer Retry-After header and fixed user message."""
    wait_sec = max(1, int(retry_after_seconds))
    raise HTTPException(
        status_code=status.HTTP_429_TOO_MANY_REQUESTS,
        detail=BLOCK_MESSAGES["rate_limited"].format(seconds=wait_sec),
        headers={"Retry-After": str(wait_sec)},
    )


class SlidingWindowRateLimiter:
    """Sliding-window per-user rate limiter (minute RPM + daily budget) backed by Redis or memory."""

    def __init__(
        self,
        *,
        rpm: int = settings.RATE_LIMIT_RPM,
        daily_budget: int = settings.RATE_LIMIT_DAILY_BUDGET,
        redis_client: AsyncRedisClient | None = None,
        clock: Callable[[], float] = time.time,
        key_prefix: str = "fn:rl",
    ) -> None:
        self.rpm = max(1, rpm)
        self.daily_budget = max(1, daily_budget)
        self.redis_client = redis_client
        self.clock = clock
        self.key_prefix = key_prefix
        self._lock = asyncio.Lock()
        self._minute_windows: dict[str, deque[float]] = {}
        self._daily_windows: dict[str, deque[float]] = {}

    async def check_and_record(self, user_id: uuid.UUID | str) -> RateLimitDecision:
        """Check minute and daily sliding windows for `user_id` and record if allowed."""
        uid = str(user_id)
        now = float(self.clock())
        if self.redis_client is not None:
            try:
                return await self._check_redis(uid, now)
            except RedisUnavailableError:
                pass
        return await self._check_memory(uid, now)

    async def _check_redis(self, uid: str, now: float) -> RateLimitDecision:
        assert self.redis_client is not None
        min_key = f"{self.key_prefix}:m:{uid}"
        day_key = f"{self.key_prefix}:d:{uid}"
        min_cutoff = now - 60.0
        day_cutoff = now - 86400.0

        # Prune expired timestamps and inspect oldest entries in one pipelined round trip.
        res = await self.redis_client.pipeline(
            [
                ("ZREMRANGEBYSCORE", min_key, "-inf", min_cutoff),
                ("ZCARD", min_key),
                ("ZRANGE", min_key, 0, 0, "WITHSCORES"),
                ("ZREMRANGEBYSCORE", day_key, "-inf", day_cutoff),
                ("ZCARD", day_key),
                ("ZRANGE", day_key, 0, 0, "WITHSCORES"),
            ]
        )
        min_count = int(res[1] or 0)
        min_oldest_raw = res[2] or []
        day_count = int(res[4] or 0)
        day_oldest_raw = res[5] or []

        if min_count >= self.rpm:
            oldest_ts = float(min_oldest_raw[1]) if len(min_oldest_raw) >= 2 else now
            retry_after = retry_after_window(60.0, oldest_ts, now)
            return RateLimitDecision(
                allowed=False,
                remaining=0,
                retry_after_seconds=retry_after,
                backend="redis",
                reason="minute_rpm_exceeded",
            )

        if day_count >= self.daily_budget:
            oldest_ts = float(day_oldest_raw[1]) if len(day_oldest_raw) >= 2 else now
            retry_after = retry_after_window(86400.0, oldest_ts, now)
            return RateLimitDecision(
                allowed=False,
                remaining=0,
                retry_after_seconds=retry_after,
                backend="redis",
                reason="daily_budget_exceeded",
            )

        member = f"{now:.6f}:{uuid.uuid4().hex[:8]}"
        await self.redis_client.pipeline(
            [
                ("ZADD", min_key, now, member),
                ("EXPIRE", min_key, 120),
                ("ZADD", day_key, now, member),
                ("EXPIRE", day_key, 90000),
            ]
        )
        remaining = min(self.rpm - (min_count + 1), self.daily_budget - (day_count + 1))
        return RateLimitDecision(
            allowed=True,
            remaining=max(0, remaining),
            retry_after_seconds=0,
            backend="redis",
        )

    async def _check_memory(self, uid: str, now: float) -> RateLimitDecision:
        async with self._lock:
            min_q = self._minute_windows.setdefault(uid, deque())
            day_q = self._daily_windows.setdefault(uid, deque())
            min_cutoff = now - 60.0
            day_cutoff = now - 86400.0
            while min_q and min_q[0] <= min_cutoff:
                min_q.popleft()
            while day_q and day_q[0] <= day_cutoff:
                day_q.popleft()

            if len(min_q) >= self.rpm:
                retry_after = retry_after_window(60.0, min_q[0], now)
                return RateLimitDecision(
                    allowed=False,
                    remaining=0,
                    retry_after_seconds=retry_after,
                    backend="memory",
                    reason="minute_rpm_exceeded",
                )

            if len(day_q) >= self.daily_budget:
                retry_after = retry_after_window(86400.0, day_q[0], now)
                return RateLimitDecision(
                    allowed=False,
                    remaining=0,
                    retry_after_seconds=retry_after,
                    backend="memory",
                    reason="daily_budget_exceeded",
                )

            min_q.append(now)
            day_q.append(now)
            remaining = min(self.rpm - len(min_q), self.daily_budget - len(day_q))
            return RateLimitDecision(
                allowed=True,
                remaining=max(0, remaining),
                retry_after_seconds=0,
                backend="memory",
            )


class GlobalConcurrencyGuard:
    """Caps simultaneous in-flight LLM and re-ranker requests across the API process (§9)."""

    def __init__(
        self,
        *,
        max_concurrent: int = settings.GLOBAL_CONCURRENCY_LIMIT,
        wait_timeout_seconds: float = settings.CONCURRENCY_WAIT_TIMEOUT_SECONDS,
    ) -> None:
        self.max_concurrent = max(1, max_concurrent)
        self.wait_timeout_seconds = max(0.001, wait_timeout_seconds)
        self._semaphore = asyncio.Semaphore(self.max_concurrent)
        self.active_count = 0
        self.rejected_count = 0

    async def acquire_slot(self) -> Callable[[], None]:
        """Acquire one global slot before response streaming starts and return an idempotent releaser."""
        try:
            async with asyncio.timeout(self.wait_timeout_seconds):
                await self._semaphore.acquire()
        except TimeoutError as exc:
            self.rejected_count += 1
            raise HTTPException(
                status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                detail=BLOCK_MESSAGES["rate_limited"].format(seconds=1),
                headers={"Retry-After": "1"},
            ) from exc
        self.active_count += 1
        released = False

        def _release_once() -> None:
            nonlocal released
            if released:
                return
            released = True
            self.release_slot()

        return _release_once

    def release_slot(self) -> None:
        """Release a previously acquired global slot without over-releasing the semaphore."""
        if self.active_count <= 0:
            return
        self.active_count -= 1
        self._semaphore.release()

    @asynccontextmanager
    async def acquire(self) -> AsyncIterator[None]:
        """Acquire a global execution slot or raise HTTP 429 after brief wait timeout."""
        release_once = await self.acquire_slot()
        try:
            yield
        finally:
            release_once()


def get_rate_limiter(request: Request) -> SlidingWindowRateLimiter:
    """FastAPI dependency returning per-app SlidingWindowRateLimiter."""
    limiter = getattr(request.app.state, "rate_limiter", None)
    if limiter is None:
        redis_client = AsyncRedisClient(settings.REDIS_URL) if settings.REDIS_URL else None
        limiter = SlidingWindowRateLimiter(
            rpm=settings.RATE_LIMIT_RPM,
            daily_budget=settings.RATE_LIMIT_DAILY_BUDGET,
            redis_client=redis_client,
        )
        request.app.state.rate_limiter = limiter
    return limiter


def get_concurrency_guard(request: Request) -> GlobalConcurrencyGuard:
    """FastAPI dependency returning per-app GlobalConcurrencyGuard."""
    guard = getattr(request.app.state, "concurrency_guard", None)
    if guard is None:
        guard = GlobalConcurrencyGuard(
            max_concurrent=settings.GLOBAL_CONCURRENCY_LIMIT,
            wait_timeout_seconds=settings.CONCURRENCY_WAIT_TIMEOUT_SECONDS,
        )
        request.app.state.concurrency_guard = guard
    return guard


@dataclass(frozen=True)
class DailySpendDecision:
    """Decision from checking the global UTC-day LLM spend cap."""

    allowed: bool
    spent_usd: float
    cap_usd: float
    retry_after_seconds: int
    backend: RateLimitBackend


def estimate_request_cost_usd(
    prompt_tokens: int,
    completion_tokens: int,
    model_name: str | None = None,
) -> float:
    """Estimate conservative OpenAI USD spend for runtime daily cap accounting."""
    name = (model_name or settings.OPENAI_CHAT_MODEL or "").lower()
    in_rate, out_rate = (0.20, 1.25) if "nano" in name else (0.75, 4.50)
    return (max(0, int(prompt_tokens)) / 1_000_000.0) * in_rate + (
        max(0, int(completion_tokens)) / 1_000_000.0
    ) * out_rate


class DailySpendLimiter:
    """Global (all-users) UTC-day OpenAI USD spend cap (default $0.05/day) backed by Redis or memory.

    - Applies a configurable spend multiplier (default 1.5x) to recorded non-cached spend.
    - Cache hits (DoneEvent.cached=True) are excluded from the counter.
    - Note: when Redis is unreachable, the in-memory fallback resets on process restart.
    """

    def __init__(
        self,
        *,
        cap_usd: float | None = None,
        spend_multiplier: float = 1.5,
        redis_client: AsyncRedisClient | None = None,
        clock: Callable[[], float] = time.time,
        key_prefix: str = "fn:spend",
    ) -> None:
        self.cap_usd = max(0.0, float(settings.DAILY_SPEND_CAP_USD if cap_usd is None else cap_usd))
        self.spend_multiplier = max(1.0, float(spend_multiplier))
        self.redis_client = redis_client
        self.clock = clock
        self.key_prefix = key_prefix
        self._lock = asyncio.Lock()
        self._daily_usd: dict[str, float] = {}

    def _day_bucket(self, now: float) -> tuple[str, int]:
        dt = datetime.fromtimestamp(now, tz=UTC)
        day_str = dt.strftime("%Y-%m-%d")
        next_midnight = dt.replace(hour=0, minute=0, second=0, microsecond=0).timestamp() + 86400.0
        retry_after = max(1, math.ceil(next_midnight - now))
        return day_str, retry_after

    async def check_allowed(self) -> DailySpendDecision:
        """Verify today's UTC spend has not reached `cap_usd`."""
        now = float(self.clock())
        day_str, retry_after = self._day_bucket(now)
        if self.redis_client is not None:
            try:
                res = await self.redis_client.pipeline([("GET", f"{self.key_prefix}:usd:{day_str}")])
                spent = float(res[0]) if res and res[0] is not None else 0.0
                return DailySpendDecision(
                    allowed=spent < self.cap_usd,
                    spent_usd=spent,
                    cap_usd=self.cap_usd,
                    retry_after_seconds=0 if spent < self.cap_usd else retry_after,
                    backend="redis",
                )
            except (RedisUnavailableError, ValueError, TypeError):
                pass
        async with self._lock:
            spent = float(self._daily_usd.get(day_str, 0.0))
        return DailySpendDecision(
            allowed=spent < self.cap_usd,
            spent_usd=spent,
            cap_usd=self.cap_usd,
            retry_after_seconds=0 if spent < self.cap_usd else retry_after,
            backend="memory",
        )

    async def record_spend(self, amount_usd: float) -> float:
        """Accumulate multiplier-adjusted positive non-cached spend against today's global UTC bucket."""
        delta = max(0.0, float(amount_usd)) * self.spend_multiplier
        now = float(self.clock())
        day_str, _ = self._day_bucket(now)
        if delta <= 0.0:
            async with self._lock:
                return float(self._daily_usd.get(day_str, 0.0))
        if self.redis_client is not None:
            try:
                key = f"{self.key_prefix}:usd:{day_str}"
                res = await self.redis_client.pipeline(
                    [("INCRBYFLOAT", key, round(delta, 8)), ("EXPIRE", key, 90000)]
                )
                return float(res[0]) if res and res[0] is not None else delta
            except (RedisUnavailableError, ValueError, TypeError):
                pass
        async with self._lock:
            updated = float(self._daily_usd.get(day_str, 0.0)) + delta
            self._daily_usd[day_str] = updated
            return updated


def get_daily_spend_limiter(request: Request) -> DailySpendLimiter:
    """FastAPI dependency returning per-app DailySpendLimiter enforcing DAILY_SPEND_CAP_USD."""
    limiter = getattr(request.app.state, "daily_spend_limiter", None)
    if limiter is None:
        redis_client = AsyncRedisClient(settings.REDIS_URL) if settings.REDIS_URL else None
        limiter = DailySpendLimiter(
            cap_usd=settings.DAILY_SPEND_CAP_USD,
            redis_client=redis_client,
        )
        request.app.state.daily_spend_limiter = limiter
    return limiter
