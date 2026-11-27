"""Retry policy, per-request deadline enforcement, and provider circuit breaker (architecture §9a).

Policy table (§9a):
- Retry: 429 (honour Retry-After), 500, 502, 503, 504, Timeout, connection reset.
- Never retry: 400, 401, 403, content-policy refusal.
- Exponential backoff with jitter and cap, aborted strictly at total per-request deadline.
"""

from __future__ import annotations

import asyncio
import logging
import random
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass

import httpx

from app.core.config import settings

logger = logging.getLogger(__name__)

RETRYABLE_STATUS_CODES: frozenset[int] = frozenset({429, 500, 502, 503, 504})
NON_RETRYABLE_STATUS_CODES: frozenset[int] = frozenset({400, 401, 403})


class RetryableProviderError(RuntimeError):
    """Transient provider error eligible for bounded backoff retry."""

    def __init__(
        self,
        message: str,
        *,
        status_code: int | None = None,
        retry_after_seconds: float | None = None,
        reason: str = "transient_error",
    ) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.retry_after_seconds = retry_after_seconds
        self.reason = reason


class NonRetryableProviderError(RuntimeError):
    """Permanent client or policy error that must propagate immediately without retry."""

    def __init__(
        self,
        message: str,
        *,
        status_code: int | None = None,
        reason: str = "non_retryable",
    ) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.reason = reason


class DeadlineExceededError(TimeoutError):
    """Raised when remaining per-request deadline cannot accommodate execution or backoff."""


class CircuitBreakerOpenError(RuntimeError):
    """Raised when a provider circuit breaker is open during its cooldown window."""


@dataclass(frozen=True)
class RetryEvent:
    """Telemetry record for one retry attempt (never contains secrets or passage text)."""

    attempt: int
    reason: str
    delay_seconds: float


class CircuitBreaker:
    """Per-provider failure counter with cool-down window (§9a)."""

    def __init__(
        self,
        name: str,
        *,
        failure_threshold: int | None = None,
        cooldown_seconds: float | None = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.name = name
        self.failure_threshold = (
            failure_threshold
            if failure_threshold is not None
            else settings.CIRCUIT_BREAKER_FAILURE_THRESHOLD
        )
        self.cooldown_seconds = (
            cooldown_seconds
            if cooldown_seconds is not None
            else settings.CIRCUIT_BREAKER_COOLDOWN_SECONDS
        )
        self._clock = clock
        self._consecutive_failures = 0
        self._open_until: float | None = None

    @property
    def is_open(self) -> bool:
        if self._open_until is None:
            return False
        if self._clock() >= self._open_until:
            # Cooldown expired: allow half-open probe
            self._open_until = None
            return False
        return True

    def record_success(self) -> None:
        self._consecutive_failures = 0
        self._open_until = None

    def record_failure(self) -> None:
        self._consecutive_failures += 1
        if self._consecutive_failures >= self.failure_threshold:
            self._open_until = self._clock() + self.cooldown_seconds


def _parse_retry_after(resp: httpx.Response) -> float | None:
    raw = resp.headers.get("Retry-After")
    if not raw:
        return None
    try:
        val = float(raw.strip())
        return max(0.0, val)
    except ValueError:
        return None


def classify_http_status(resp: httpx.Response) -> None:
    """Inspect httpx.Response and raise typed retryable or non-retryable error on failure."""
    code = resp.status_code
    if 200 <= code < 300:
        return
    if code in RETRYABLE_STATUS_CODES:
        retry_after = _parse_retry_after(resp) if code == 429 else None
        raise RetryableProviderError(
            f"Transient HTTP {code}",
            status_code=code,
            retry_after_seconds=retry_after,
            reason=f"http_{code}",
        )
    if code in NON_RETRYABLE_STATUS_CODES:
        raise NonRetryableProviderError(
            f"Non-retryable HTTP {code}",
            status_code=code,
            reason=f"http_{code}",
        )
    if 400 <= code < 500:
        raise NonRetryableProviderError(
            f"Client HTTP {code}",
            status_code=code,
            reason=f"http_{code}",
        )
    raise RetryableProviderError(
        f"Server HTTP {code}",
        status_code=code,
        reason=f"http_{code}",
    )


def _compute_backoff(
    attempt: int,
    *,
    base: float,
    cap: float,
    retry_after: float | None,
    jitter_fn: Callable[[float, float], float] = random.uniform,
) -> float:
    if retry_after is not None:
        return min(cap, retry_after) if cap > 0 else retry_after
    exp_delay = min(cap, base * (2**attempt))
    return exp_delay * jitter_fn(0.5, 1.0)


async def call_with_retry[T](
    fn: Callable[[float], Awaitable[T]],
    *,
    max_retries: int | None = None,
    base: float | None = None,
    cap: float | None = None,
    deadline_s: float | None = None,
    breaker: CircuitBreaker | None = None,
    retry_events: list[RetryEvent] | None = None,
    sleep_fn: Callable[[float], Awaitable[None]] = asyncio.sleep,
    clock: Callable[[], float] = time.monotonic,
    jitter_fn: Callable[[float, float], float] = random.uniform,
) -> T:
    """Execute async provider callable under §9a retry, backoff, deadline, and breaker rules.

    `fn` receives the remaining request budget in seconds (`timeout_budget: float`).
    `httpx.TimeoutException` / `httpx.ConnectError` / `RetryableProviderError` retry up to
    `max_retries`; `NonRetryableProviderError` propagates immediately on first failure.
    """
    eff_retries = settings.RETRY_MAX_ATTEMPTS if max_retries is None else max_retries
    eff_base = settings.RETRY_BACKOFF_BASE_SECONDS if base is None else base
    eff_cap = settings.RETRY_BACKOFF_CAP_SECONDS if cap is None else cap
    eff_deadline = settings.REQUEST_DEADLINE_SECONDS if deadline_s is None else deadline_s

    if breaker is not None and breaker.is_open:
        raise CircuitBreakerOpenError(f"Circuit breaker '{breaker.name}' is open")

    start = clock()

    for attempt in range(eff_retries + 1):
        elapsed = clock() - start
        remaining = eff_deadline - elapsed
        if remaining <= 0:
            raise DeadlineExceededError(f"Request deadline of {eff_deadline:.2f}s exceeded")

        try:
            result = await fn(remaining)
            if breaker is not None:
                breaker.record_success()
            return result
        except NonRetryableProviderError:
            raise
        except (RetryableProviderError, httpx.TimeoutException, httpx.ConnectError, httpx.ReadError) as exc:
            if isinstance(exc, RetryableProviderError):
                reason = exc.reason
                retry_after = exc.retry_after_seconds
            else:
                reason = type(exc).__name__
                retry_after = None

            if attempt >= eff_retries:
                if breaker is not None:
                    breaker.record_failure()
                raise

            delay = _compute_backoff(
                attempt,
                base=eff_base,
                cap=eff_cap,
                retry_after=retry_after,
                jitter_fn=jitter_fn,
            )

            elapsed_after = clock() - start
            if elapsed_after + delay >= eff_deadline:
                if breaker is not None:
                    breaker.record_failure()
                raise DeadlineExceededError(
                    f"Retry backoff ({delay:.2f}s) would exceed deadline ({eff_deadline:.2f}s)"
                ) from exc

            event = RetryEvent(attempt=attempt + 1, reason=reason, delay_seconds=delay)
            if retry_events is not None:
                retry_events.append(event)
            logger.warning(
                "Provider call retry scheduled: attempt=%d reason=%s delay_s=%.3f",
                event.attempt,
                event.reason,
                event.delay_seconds,
            )
            await sleep_fn(delay)

    raise AssertionError("Unreachable retry loop exit")
