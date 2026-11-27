"""Bulk-extraction detection, audit alerts, and endpoint result-size caps (M7; architecture §9)."""

from __future__ import annotations

import asyncio
import logging
import time
import uuid
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from fastapi import Request
from sqlalchemy.ext.asyncio import AsyncSession

from app.audit.logger import write_audit_event
from app.core.config import settings
from app.resilience.rate_limit import raise_rate_limited, retry_after_window
from app.resilience.redis_client import AsyncRedisClient, RedisUnavailableError

logger = logging.getLogger(__name__)

BulkAlertCallback = Callable[[dict[str, Any]], None]


@dataclass(frozen=True)
class BulkCheckResult:
    """Outcome of recording a request against the bulk-extraction window."""

    allowed: bool
    distinct_targets: int
    window_seconds: int
    alert_triggered: bool
    retry_after_seconds: int


def cap_source_text(text: str, *, max_chars: int = settings.MAX_SOURCE_TEXT_CHARS) -> str:
    """Apply an explicit ceiling on returned source passage text size."""
    if max_chars <= 0 or len(text) <= max_chars:
        return text
    suffix = " ... [truncated at result-size cap]"
    head_len = max(0, max_chars - len(suffix))
    return text[:head_len] + suffix


class BulkExtractionDetector:
    """Detects automated bulk-extraction patterns across chat/source endpoints and raises alerts."""

    def __init__(
        self,
        *,
        window_seconds: int = settings.BULK_EXTRACTION_WINDOW_SECONDS,
        max_requests: int = settings.BULK_EXTRACTION_MAX_REQUESTS,
        redis_client: AsyncRedisClient | None = None,
        clock: Callable[[], float] = time.time,
        alert_callback: BulkAlertCallback | None = None,
    ) -> None:
        self.window_seconds = max(10, window_seconds)
        self.max_requests = max(2, max_requests)
        self.redis_client = redis_client
        self.clock = clock
        self.alert_callback = alert_callback
        self._lock = asyncio.Lock()
        self._windows: dict[str, deque[tuple[float, str]]] = {}

    async def check_and_record(
        self,
        user_id: uuid.UUID | str,
        *,
        target_key: str,
        endpoint: str,
        session: AsyncSession | None = None,
    ) -> BulkCheckResult:
        """Record target access and raise an alert + deny if bulk extraction threshold trips."""
        uid = str(user_id)
        now = float(self.clock())
        allowed, count, retry_after = await self._update_window(uid, target_key, now)

        if allowed:
            return BulkCheckResult(
                allowed=True,
                distinct_targets=count,
                window_seconds=self.window_seconds,
                alert_triggered=False,
                retry_after_seconds=0,
            )

        payload = {
            "event": "bulk_extraction_alert",
            "user_id": uid,
            "endpoint": endpoint,
            "distinct_targets": count,
            "max_requests": self.max_requests,
            "window_seconds": self.window_seconds,
        }
        logger.warning(
            "bulk_extraction_alert user_id=%s endpoint=%s distinct_targets=%d limit=%d window_s=%d",
            uid,
            endpoint,
            count,
            self.max_requests,
            self.window_seconds,
        )
        if self.alert_callback is not None:
            self.alert_callback(payload)

        if session is not None:
            try:
                actor_uuid = uuid.UUID(uid)
                await write_audit_event(
                    session,
                    actor_id=actor_uuid,
                    action="bulk_extraction_alert",
                    target_type="endpoint",
                    target_id=endpoint,
                    metadata={
                        "distinct_targets": count,
                        "max_requests": self.max_requests,
                        "window_seconds": self.window_seconds,
                    },
                )
            except Exception as exc:  # noqa: BLE001
                logger.debug("Skipping audit write for bulk_extraction_alert: %s", type(exc).__name__)

        return BulkCheckResult(
            allowed=False,
            distinct_targets=count,
            window_seconds=self.window_seconds,
            alert_triggered=True,
            retry_after_seconds=retry_after,
        )

    async def enforce(
        self,
        user_id: uuid.UUID | str,
        *,
        target_key: str,
        endpoint: str,
        session: AsyncSession | None = None,
    ) -> BulkCheckResult:
        """Evaluate bulk-extraction threshold and raise HTTP 429 if tripped."""
        res = await self.check_and_record(
            user_id,
            target_key=target_key,
            endpoint=endpoint,
            session=session,
        )
        if not res.allowed:
            raise_rate_limited(res.retry_after_seconds)
        return res

    async def _update_window(
        self,
        uid: str,
        target_key: str,
        now: float,
    ) -> tuple[bool, int, int]:
        cutoff = now - self.window_seconds
        if self.redis_client is not None:
            key = f"fn:bulk:{uid}"
            try:
                res = await self.redis_client.pipeline(
                    [
                        ("ZREMRANGEBYSCORE", key, "-inf", cutoff),
                        ("ZADD", key, now, target_key),
                        ("EXPIRE", key, self.window_seconds + 60),
                        ("ZCARD", key),
                        ("ZRANGE", key, 0, 0, "WITHSCORES"),
                    ]
                )
                count = int(res[3] or 0)
                oldest_raw = res[4] or []
                oldest_ts = float(oldest_raw[1]) if len(oldest_raw) >= 2 else now
                if count > self.max_requests:
                    wait_s = retry_after_window(self.window_seconds, oldest_ts, now)
                    return False, count, wait_s
                return True, count, 0
            except RedisUnavailableError:
                pass

        async with self._lock:
            dq = self._windows.setdefault(uid, deque())
            while dq and dq[0][0] <= cutoff:
                dq.popleft()
            # Track distinct targets by refreshing existing entry timestamp in the window.
            filtered = deque((ts, tgt) for ts, tgt in dq if tgt != target_key)
            filtered.append((now, target_key))
            self._windows[uid] = filtered
            count = len(filtered)
            if count > self.max_requests:
                wait_s = retry_after_window(self.window_seconds, filtered[0][0], now)
                return False, count, wait_s
            return True, count, 0


def get_bulk_detector(request: Request) -> BulkExtractionDetector:
    """FastAPI dependency returning per-app BulkExtractionDetector."""
    detector = getattr(request.app.state, "bulk_detector", None)
    if detector is None:
        redis_client = AsyncRedisClient(settings.REDIS_URL) if settings.REDIS_URL else None
        detector = BulkExtractionDetector(
            window_seconds=settings.BULK_EXTRACTION_WINDOW_SECONDS,
            max_requests=settings.BULK_EXTRACTION_MAX_REQUESTS,
            redis_client=redis_client,
        )
        request.app.state.bulk_detector = detector
    return detector
