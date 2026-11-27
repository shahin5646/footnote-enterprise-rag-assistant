"""Unit tests for M3 Step 5: Retry policy wrapper, deadline enforcement, and circuit breaker (§9a).

Required test names from docs/todo.md & docs/backend-rules-detail.md:
- test_retries_on_503_then_succeeds
- test_no_retry_on_400
- test_deadline_respected
"""

from __future__ import annotations

import httpx
import pytest

from app.core.config import settings
from app.resilience.retry import (
    CircuitBreaker,
    CircuitBreakerOpenError,
    DeadlineExceededError,
    NonRetryableProviderError,
    RetryableProviderError,
    RetryEvent,
    call_with_retry,
    classify_http_status,
)


@pytest.mark.asyncio
async def test_retries_on_503_then_succeeds() -> None:
    """503, 503, then 200 executes exactly 3 calls and logs 2 retry events."""
    calls = 0
    retry_events: list[RetryEvent] = []
    sleeps: list[float] = []

    async def fake_sleep(delay: float) -> None:
        sleeps.append(delay)

    async def provider_call(timeout_s: float) -> str:
        nonlocal calls
        calls += 1
        assert timeout_s > 0
        if calls < 3:
            classify_http_status(httpx.Response(503))
        classify_http_status(httpx.Response(200))
        return "ok"

    out = await call_with_retry(
        provider_call,
        max_retries=3,
        base=0.5,
        cap=8.0,
        deadline_s=9.0,
        retry_events=retry_events,
        sleep_fn=fake_sleep,
        jitter_fn=lambda _lo, _hi: 1.0,
    )
    assert out == "ok"
    assert calls == 3
    assert [e.attempt for e in retry_events] == [1, 2]
    assert [e.reason for e in retry_events] == ["http_503", "http_503"]
    assert sleeps == [0.5, 1.0]


@pytest.mark.asyncio
async def test_no_retry_on_400() -> None:
    """400 (and 401/403) must fail immediately after exactly 1 call without retry."""
    for code in (400, 401, 403):
        calls = 0
        retry_events: list[RetryEvent] = []

        async def noop_sleep(_delay: float) -> None:
            raise AssertionError("Sleep must not be called for non-retryable status")

        async def provider_call(_timeout_s: float, status: int = code) -> str:
            nonlocal calls
            calls += 1
            classify_http_status(httpx.Response(status))
            return "unreachable"

        with pytest.raises(NonRetryableProviderError) as exc_info:
            await call_with_retry(
                provider_call,
                max_retries=3,
                retry_events=retry_events,
                sleep_fn=noop_sleep,
            )

        assert exc_info.value.status_code == code
        assert calls == 1
        assert retry_events == []


@pytest.mark.asyncio
async def test_deadline_respected() -> None:
    """Retries terminate immediately before cumulative backoff exceeds deadline_s."""
    fake_now = 0.0

    def fake_clock() -> float:
        return fake_now

    async def fake_sleep(delay: float) -> None:
        nonlocal fake_now
        fake_now += delay

    calls = 0
    retry_events: list[RetryEvent] = []

    async def always_429(_timeout_s: float) -> str:
        nonlocal calls
        calls += 1
        classify_http_status(httpx.Response(429, headers={"Retry-After": "4.0"}))
        return "unreachable"

    with pytest.raises(DeadlineExceededError):
        await call_with_retry(
            always_429,
            max_retries=3,
            cap=8.0,
            deadline_s=9.0,
            retry_events=retry_events,
            sleep_fn=fake_sleep,
            clock=fake_clock,
        )

    # Attempt 1 sleeps 4.0s -> Attempt 2 sleeps 4.0s (elapsed 8.0s) -> Attempt 3 (+4.0s = 12s > 9s) aborts
    assert fake_now <= 9.0
    assert calls == 3
    assert len(retry_events) == 2


@pytest.mark.asyncio
async def test_circuit_breaker_opens_and_recovers_after_cooldown() -> None:
    """Consecutive exhausted failures open breaker until cooldown expires."""
    now = 0.0
    breaker = CircuitBreaker("openai", failure_threshold=2, cooldown_seconds=30.0, clock=lambda: now)

    async def always_500(_t: float) -> str:
        classify_http_status(httpx.Response(500))
        return "unreachable"

    for _ in range(2):
        with pytest.raises(RetryableProviderError):
            await call_with_retry(always_500, max_retries=0, breaker=breaker)

    assert breaker.is_open is True
    with pytest.raises(CircuitBreakerOpenError):
        await call_with_retry(always_500, max_retries=0, breaker=breaker)

    # Advance past cooldown -> breaker allows probe and resets on success
    now = 31.0
    assert breaker.is_open is False

    async def ok_call(_t: float) -> str:
        return "recovered"

    assert await call_with_retry(ok_call, max_retries=0, breaker=breaker) == "recovered"
    assert breaker.is_open is False


def test_resilience_settings_match_owner_approved_defaults() -> None:
    """Confirm checklist defaults from owner approval (2026-11-25) are pinned in settings."""
    assert settings.RETRY_MAX_ATTEMPTS == 3
    assert settings.RETRY_BACKOFF_BASE_SECONDS == 0.5
    assert settings.RETRY_BACKOFF_CAP_SECONDS == 8.0
    assert settings.REQUEST_DEADLINE_SECONDS == 9.0
    assert settings.CIRCUIT_BREAKER_FAILURE_THRESHOLD == 5
    assert settings.CIRCUIT_BREAKER_COOLDOWN_SECONDS == 30.0
