"""Hermetic $0.00 tests for M7 Step 1: rate limits (429 + Retry-After), concurrency guard, Redis fallback, bulk-extraction alert, and result-size caps."""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import AsyncIterator
from typing import Any

import httpx
import pytest

from app.api.routes.chat import get_chat_graph_runner
from app.api.schemas import DoneEvent, SentenceEvent, StatusEvent, StreamEvent
from app.auth.scope import AccessScope
from app.auth.service import get_current_scope
from app.db.engine import get_db, get_read_db
from app.db.models import AuditLog, Chunk, Filing
from app.main import create_app
from app.resilience.rate_limit import (
    GlobalConcurrencyGuard,
    SlidingWindowRateLimiter,
    get_concurrency_guard,
    get_rate_limiter,
)
from app.resilience.redis_client import AsyncRedisClient
from app.safety.bulk_extraction import (
    BulkExtractionDetector,
    cap_source_text,
    get_bulk_detector,
)
from tests.unit.test_api_routes import _InMemoryApiSession


def _build_test_app(
    *,
    scope: AccessScope,
    session: _InMemoryApiSession,
    limiter: SlidingWindowRateLimiter | None = None,
    guard: GlobalConcurrencyGuard | None = None,
    bulk_detector: BulkExtractionDetector | None = None,
    runner: Any = None,
):
    app = create_app()

    async def _db_override():
        yield session

    app.dependency_overrides[get_current_scope] = lambda: scope
    app.dependency_overrides[get_db] = _db_override
    app.dependency_overrides[get_read_db] = _db_override

    if limiter is not None:
        app.dependency_overrides[get_rate_limiter] = lambda: limiter
    if guard is not None:
        app.dependency_overrides[get_concurrency_guard] = lambda: guard
    if bulk_detector is not None:
        app.dependency_overrides[get_bulk_detector] = lambda: bulk_detector
    if runner is not None:
        app.dependency_overrides[get_chat_graph_runner] = lambda: runner
    return app


@pytest.mark.asyncio
async def test_rate_limit_returns_429_with_retry_after() -> None:
    user_id = uuid.uuid4()
    scope = AccessScope(user_id=user_id, role="analyst", allowed_tickers=frozenset({"AAPL"}))
    session = _InMemoryApiSession(user_id=user_id, allowed_tickers=frozenset({"AAPL"}))

    now_box = {"t": 1000.0}
    limiter = SlidingWindowRateLimiter(
        rpm=2,
        daily_budget=10,
        redis_client=None,
        clock=lambda: now_box["t"],
    )

    async def _fast_runner(
        _q: str, _sc: AccessScope, _hist: list[dict[str, str]], _rs: Any
    ) -> AsyncIterator[StreamEvent]:
        yield StatusEvent(message="Searching AAPL")
        yield SentenceEvent(text="Apple FY2025 sales were $416,161 million.", citations=[])
        yield DoneEvent(cached=False, mode="normal", trace_id=None)

    app = _build_test_app(
        scope=scope,
        session=session,
        limiter=limiter,
        guard=GlobalConcurrencyGuard(max_concurrent=5),
        bulk_detector=BulkExtractionDetector(max_requests=50),
        runner=_fast_runner,
    )

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        r1 = await client.post("/chat/stream", json={"question": "What were Apple sales in 2025?"})
        assert r1.status_code == 200
        now_box["t"] += 5.0
        r2 = await client.post("/chat/stream", json={"question": "What were Apple iPhone sales?"})
        assert r2.status_code == 200

        # Third request within 60s window must return 429 + integer Retry-After.
        now_box["t"] += 5.0
        r3 = await client.post("/chat/stream", json={"question": "What was Apple R&D?"})
        assert r3.status_code == 429
        assert "Retry-After" in r3.headers
        retry_after = int(r3.headers["Retry-After"])
        assert 45 <= retry_after <= 60
        assert "request limit" in r3.json()["detail"].lower()

        # Advancing clock past 60s expiry restores allowance cleanly.
        now_box["t"] += 56.0
        r4 = await client.post("/chat/stream", json={"question": "What was Apple net income?"})
        assert r4.status_code == 200


@pytest.mark.asyncio
async def test_daily_budget_and_redis_unreachable_fallback() -> None:
    user_id = uuid.uuid4()
    now_box = {"t": 5000.0}
    # Point to closed local port -> forces immediate RedisUnavailableError -> memory fallback.
    bad_redis = AsyncRedisClient("redis://127.0.0.1:1/0", timeout_seconds=0.05)
    limiter = SlidingWindowRateLimiter(
        rpm=10,
        daily_budget=3,
        redis_client=bad_redis,
        clock=lambda: now_box["t"],
    )

    for _ in range(3):
        dec = await limiter.check_and_record(user_id)
        assert dec.allowed is True
        assert dec.backend == "memory"
        now_box["t"] += 120.0  # advance past minute window each call to test daily budget

    blocked = await limiter.check_and_record(user_id)
    assert blocked.allowed is False
    assert blocked.backend == "memory"
    assert blocked.reason == "daily_budget_exceeded"
    assert blocked.retry_after_seconds > 3600


@pytest.mark.asyncio
async def test_redis_resp2_protocol_roundtrip_over_loopback_server() -> None:
    """Verify stdlib AsyncRedisClient parses real RESP2 pipelined sorted-set commands."""
    fake_store: list[str] = []

    async def _handle_conn(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            while True:
                line = await reader.readline()
                if not line:
                    break
                assert line.startswith(b"*")
                argc = int(line[1:-2])
                parts: list[str] = []
                for _ in range(argc):
                    len_line = await reader.readline()
                    sz = int(len_line[1:-2])
                    val = await reader.readexactly(sz)
                    await reader.readexactly(2)
                    parts.append(val.decode("utf-8"))
                cmd = parts[0].upper()
                if cmd == "ZREMRANGEBYSCORE":
                    writer.write(b":0\r\n")
                elif cmd == "ZCARD":
                    writer.write(f":{len(fake_store)}\r\n".encode("ascii"))
                elif cmd == "ZRANGE":
                    if fake_store:
                        m = fake_store[0].encode("utf-8")
                        s = b"1000.0"
                        writer.write(
                            b"*2\r\n$"
                            + str(len(m)).encode("ascii")
                            + b"\r\n"
                            + m
                            + b"\r\n$"
                            + str(len(s)).encode("ascii")
                            + b"\r\n"
                            + s
                            + b"\r\n"
                        )
                    else:
                        writer.write(b"*0\r\n")
                elif cmd == "ZADD":
                    fake_store.append(parts[3])
                    writer.write(b":1\r\n")
                elif cmd == "EXPIRE":
                    writer.write(b":1\r\n")
                else:
                    writer.write(b"+OK\r\n")
                await writer.drain()
        finally:
            writer.close()

    server = await asyncio.start_server(_handle_conn, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    try:
        client = AsyncRedisClient(f"redis://127.0.0.1:{port}/0", timeout_seconds=1.0)
        limiter = SlidingWindowRateLimiter(
            rpm=1,
            daily_budget=10,
            redis_client=client,
            clock=lambda: 1005.0,
        )
        uid = uuid.uuid4()
        first = await limiter.check_and_record(uid)
        assert first.allowed is True
        assert first.backend == "redis"

        second = await limiter.check_and_record(uid)
        assert second.allowed is False
        assert second.backend == "redis"
        assert second.retry_after_seconds == 55
    finally:
        server.close()
        await server.wait_closed()


@pytest.mark.asyncio
async def test_global_concurrency_guard_returns_429_when_saturated() -> None:
    user_id = uuid.uuid4()
    scope = AccessScope(user_id=user_id, role="partner", allowed_tickers=frozenset())
    session = _InMemoryApiSession(user_id=user_id, allowed_tickers=frozenset())
    guard = GlobalConcurrencyGuard(max_concurrent=1, wait_timeout_seconds=0.05)

    hold_release = asyncio.Event()
    entered_stream = asyncio.Event()

    async def _slow_runner(
        _q: str, _sc: AccessScope, _hist: list[dict[str, str]], _rs: Any
    ) -> AsyncIterator[StreamEvent]:
        entered_stream.set()
        await hold_release.wait()
        yield DoneEvent(cached=False, mode="normal", trace_id=None)

    app = _build_test_app(
        scope=scope,
        session=session,
        limiter=SlidingWindowRateLimiter(rpm=100, daily_budget=1000, redis_client=None),
        guard=guard,
        bulk_detector=BulkExtractionDetector(max_requests=100),
        runner=_slow_runner,
    )

    # Acquire the single slot directly to hold saturation deterministically while probing /chat/stream.
    await guard.acquire_slot()
    try:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            res = await client.post("/chat/stream", json={"question": "What were Apple sales?"})
            assert res.status_code == 429
            assert res.headers.get("Retry-After") == "1"
            assert guard.rejected_count == 1
    finally:
        guard.release_slot()
        hold_release.set()

    # Slot is cleanly freed after release.
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        res_ok = await client.post("/chat/stream", json={"question": "What were Apple sales?"})
        assert res_ok.status_code == 200
        assert entered_stream.is_set()
        assert guard.active_count == 0


@pytest.mark.asyncio
async def test_bulk_extraction_script_raises_alert_and_source_text_is_capped() -> None:
    user_id = uuid.uuid4()
    scope = AccessScope(user_id=user_id, role="analyst", allowed_tickers=frozenset({"AAPL"}))
    session = _InMemoryApiSession(user_id=user_id, allowed_tickers=frozenset({"AAPL"}))
    filing = Filing(
        id=uuid.uuid4(),
        company_ticker="AAPL",
        form="10-K",
        fiscal_year=2025,
        period_end=None,  # type: ignore[arg-type]
        filing_date=None,  # type: ignore[arg-type]
        accession="0000320193-25-000079",
        content_hash="h",
        page_count=100,
        status="ready",
    )
    alerts: list[dict[str, Any]] = []
    detector = BulkExtractionDetector(
        window_seconds=300,
        max_requests=3,
        redis_client=None,
        clock=lambda: 2000.0,
        alert_callback=alerts.append,
    )

    for idx in range(5):
        cid = f"aapl_chunk_{idx}"
        session.chunks[cid] = (
            Chunk(
                id=cid,
                sector="Technology",
                filing_id=filing.id,
                company_ticker="AAPL",
                fiscal_year=2025,
                printed_page=20 + idx,
                section="Item 7",
                kind="text",
                header="Apple FY2025",
                text=("A" * 15000) if idx == 0 else f"Short chunk {idx}",
                metadata_={"form": "10-K", "source_url": "https://sec.gov/example"},
            ),
            filing,
        )

    app = _build_test_app(
        scope=scope,
        session=session,
        limiter=SlidingWindowRateLimiter(rpm=100, daily_budget=1000, redis_client=None),
        guard=GlobalConcurrencyGuard(max_concurrent=5),
        bulk_detector=detector,
    )

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        r0 = await client.get("/sources/chunks/aapl_chunk_0")
        assert r0.status_code == 200
        # Result-size cap protects source endpoint against oversized payload extraction.
        assert len(r0.json()["text"]) <= 12000
        assert "[truncated at result-size cap]" in r0.json()["text"]

        assert (await client.get("/sources/chunks/aapl_chunk_1")).status_code == 200
        assert (await client.get("/sources/chunks/aapl_chunk_2")).status_code == 200

        # 4th distinct chunk exceeds max_requests=3 -> bulk_extraction_alert + 429.
        r3 = await client.get("/sources/chunks/aapl_chunk_3")
        assert r3.status_code == 429
        assert "Retry-After" in r3.headers

    assert len(alerts) == 1
    assert alerts[0]["event"] == "bulk_extraction_alert"
    assert alerts[0]["endpoint"] == "/sources/chunks"

    # Direct check with DB session records an immutable AuditLog entry as well.
    res_db = await detector.check_and_record(
        user_id,
        target_key="chat:scrape_all",
        endpoint="/chat/stream",
        session=session,  # type: ignore[arg-type]
    )
    assert res_db.alert_triggered is True
    assert any(isinstance(a, AuditLog) and a.action == "bulk_extraction_alert" for a in session.audit_logs)
    assert cap_source_text("hello", max_chars=100) == "hello"


@pytest.mark.asyncio
async def test_daily_spend_cap_default_and_chat_route_enforcement() -> None:
    """DAILY_SPEND_CAP_USD defaults to $0.05/day and enforces HTTP 429 + Retry-After on /chat/stream."""
    from app.core.config import settings
    from app.resilience.rate_limit import DailySpendLimiter, get_daily_spend_limiter

    assert settings.DAILY_SPEND_CAP_USD == pytest.approx(0.05)

    # Default spend_multiplier=1.5 scales $0.034 -> $0.051 >= $0.05 cap (global across users).
    spend_limiter = DailySpendLimiter(cap_usd=0.05, redis_client=None)
    assert spend_limiter.spend_multiplier == pytest.approx(1.5)
    assert (await spend_limiter.check_allowed()).allowed is True
    await spend_limiter.record_spend(0.034)
    blocked = await spend_limiter.check_allowed()
    assert blocked.allowed is False
    assert blocked.spent_usd == pytest.approx(0.051)
    assert blocked.backend == "memory"

    # Cache hit on /chat/stream (DoneEvent(cached=True)) must record $0.00 spend.
    cache_test_limiter = DailySpendLimiter(cap_usd=0.05, redis_client=None)
    user_id = uuid.uuid4()
    scope = AccessScope(user_id=user_id, role="partner", allowed_tickers=frozenset({"AAPL"}))
    session = _InMemoryApiSession(user_id=user_id, allowed_tickers=frozenset({"AAPL"}))

    async def _cache_hit_runner(
        _q: str, _sc: AccessScope, _hist: list[dict[str, str]], _rs: Any
    ) -> AsyncIterator[StreamEvent]:
        yield DoneEvent(cached=True, mode="normal", trace_id=None)

    cache_app = _build_test_app(
        scope=scope,
        session=session,
        limiter=SlidingWindowRateLimiter(rpm=100, daily_budget=1000, redis_client=None),
        guard=GlobalConcurrencyGuard(max_concurrent=5),
        bulk_detector=BulkExtractionDetector(max_requests=50),
        runner=_cache_hit_runner,
    )
    cache_app.dependency_overrides[get_daily_spend_limiter] = lambda: cache_test_limiter
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=cache_app), base_url="http://test"
    ) as client:
        ok_resp = await client.post("/chat/stream", json={"question": "What were Apple sales?"})
        assert ok_resp.status_code == 200
    assert (await cache_test_limiter.check_allowed()).spent_usd == pytest.approx(0.0)

    # Another user hits the same global cap once exhausted -> HTTP 429 + Retry-After.
    second_user_scope = AccessScope(user_id=uuid.uuid4(), role="analyst", allowed_tickers=frozenset({"AAPL"}))
    second_session = _InMemoryApiSession(user_id=second_user_scope.user_id, allowed_tickers=frozenset({"AAPL"}))

    async def _fast_runner(
        _q: str, _sc: AccessScope, _hist: list[dict[str, str]], _rs: Any
    ) -> AsyncIterator[StreamEvent]:
        yield DoneEvent(cached=False, mode="normal", trace_id=None)

    app = _build_test_app(
        scope=second_user_scope,
        session=second_session,
        limiter=SlidingWindowRateLimiter(rpm=100, daily_budget=1000, redis_client=None),
        guard=GlobalConcurrencyGuard(max_concurrent=5),
        bulk_detector=BulkExtractionDetector(max_requests=50),
        runner=_fast_runner,
    )
    app.dependency_overrides[get_daily_spend_limiter] = lambda: spend_limiter

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        resp = await client.post("/chat/stream", json={"question": "What were Apple sales?"})
        assert resp.status_code == 429
        assert "Retry-After" in resp.headers


@pytest.mark.asyncio
async def test_concurrency_slot_released_on_prestream_commit_failure_and_idempotent_release() -> None:
    """Pre-stream commit failures release the concurrency slot without semaphore over-release."""
    from fastapi import HTTPException

    class _FailingCommitSession(_InMemoryApiSession):
        async def commit(self) -> None:
            raise RuntimeError("simulated pre-stream commit failure")

    user_id = uuid.uuid4()
    scope = AccessScope(user_id=user_id, role="partner", allowed_tickers=frozenset())
    failing_session = _FailingCommitSession(user_id=user_id, allowed_tickers=frozenset())
    guard = GlobalConcurrencyGuard(max_concurrent=1, wait_timeout_seconds=0.05)

    app = _build_test_app(
        scope=scope,
        session=failing_session,
        limiter=SlidingWindowRateLimiter(rpm=100, daily_budget=1000, redis_client=None),
        guard=guard,
        bulk_detector=BulkExtractionDetector(max_requests=100),
    )

    transport = httpx.ASGITransport(app=app, raise_app_exceptions=True)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        with pytest.raises(RuntimeError, match="simulated pre-stream commit failure"):
            await client.post("/chat/stream", json={"question": "What were Apple sales?"})

    assert guard.active_count == 0

    # Extra release calls on an idle guard must be no-ops (no semaphore over-release).
    guard.release_slot()
    guard.release_slot()
    assert guard.active_count == 0

    # With max_concurrent=1, acquiring 1 slot must still saturate the guard (capacity stayed 1, not >1).
    release_first = await guard.acquire_slot()
    assert callable(release_first)
    try:
        assert guard.active_count == 1
        with pytest.raises(HTTPException) as exc_info:
            await guard.acquire_slot()
        assert exc_info.value.status_code == 429
    finally:
        release_first()
        release_first()  # idempotent per-acquisition release
    assert guard.active_count == 0

    # Idempotent per-acquisition release must not steal another concurrent holder's slot.
    guard2 = GlobalConcurrencyGuard(max_concurrent=2, wait_timeout_seconds=0.05)
    rel_a = await guard2.acquire_slot()
    rel_b = await guard2.acquire_slot()
    assert callable(rel_a) and callable(rel_b)
    assert guard2.active_count == 2
    rel_a()
    rel_a()
    assert guard2.active_count == 1
    rel_b()
    assert guard2.active_count == 0

    # Missing thread 404 pre-stream also releases cleanly without over-release.
    ok_session = _InMemoryApiSession(user_id=user_id, allowed_tickers=frozenset())
    app_404 = _build_test_app(
        scope=scope,
        session=ok_session,
        limiter=SlidingWindowRateLimiter(rpm=100, daily_budget=1000, redis_client=None),
        guard=guard,
        bulk_detector=BulkExtractionDetector(max_requests=100),
    )
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app_404), base_url="http://test") as client:
        r404 = await client.post(
            "/chat/stream",
            json={"question": "Follow-up", "thread_id": str(uuid.uuid4())},
        )
        assert r404.status_code == 404
    assert guard.active_count == 0


@pytest.mark.asyncio
async def test_sse_stream_releases_db_sessions_during_llm_streaming(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """/chat/stream closes pre-stream and retrieval DB sessions before LLM token streaming."""
    from unittest.mock import AsyncMock

    import app.api.routes.chat as chat_routes
    from app.api.schemas import parse_sse_event
    from app.graph.nodes.claim_check import ClaimSupportResult
    from app.resilience.rate_limit import DailySpendLimiter, get_daily_spend_limiter
    from app.retrieval.rerank import RerankOutcome

    user_id = uuid.uuid4()
    scope = AccessScope(user_id=user_id, role="partner", allowed_tickers=frozenset())
    store = _InMemoryApiSession(user_id=user_id, allowed_tickers=frozenset())
    chunk = Chunk(
        id="c-aapl-2025-p23",
        sector="Technology",
        filing_id=uuid.uuid4(),
        company_ticker="AAPL",
        fiscal_year=2025,
        printed_page=23,
        section="Item 7",
        kind="text",
        header="Net sales",
        text="iPhone net sales were $209,586 million in fiscal 2025.",
        metadata_={
            "form": "10-K",
            "company_name": "Apple Inc.",
            "source_url": "https://www.sec.gov/example",
        },
    )

    state: dict[str, Any] = {
        "active_write": 0,
        "active_read": 0,
        "opened_write": 0,
        "opened_read": 0,
        "during_llm_stream": [],
    }

    async def _write_db_override():
        state["active_write"] += 1
        state["opened_write"] += 1
        try:
            yield store
        finally:
            state["active_write"] -= 1

    async def _read_db_override():
        state["active_read"] += 1
        state["opened_read"] += 1
        try:
            yield store
        finally:
            state["active_read"] -= 1

    class _DummyEmbedder:
        async def embed_query(self, *_a: Any, **_kw: Any) -> list[float]:
            return [0.01] * 1536

    async def _mock_stream_tokens(*_a: Any, **_kw: Any) -> AsyncIterator[str]:
        state["during_llm_stream"].append((state["active_write"], state["active_read"]))
        yield "iPhone net sales were $209,586 million in fiscal 2025 [P1]."

    monkeypatch.setattr(chat_routes, "GuardedOpenAIEmbeddings", lambda: _DummyEmbedder())
    monkeypatch.setattr(
        chat_routes,
        "vector_search_chunks",
        AsyncMock(return_value=[chunk]),
    )
    monkeypatch.setattr(
        chat_routes,
        "full_text_search_chunks",
        AsyncMock(return_value=[]),
    )
    monkeypatch.setattr(
        chat_routes,
        "expand_table_parts",
        AsyncMock(side_effect=lambda _s, ch, **_kw: ch),
    )
    monkeypatch.setattr(
        chat_routes,
        "rerank_chunks_with_fallback",
        AsyncMock(
            side_effect=lambda _q, ch, _sc, **_kw: RerankOutcome(
                chunks=ch, fallback_used=False, latency_ms=1.0, metadata={}
            )
        ),
    )
    monkeypatch.setattr(
        chat_routes,
        "verify_claim_support",
        AsyncMock(
            return_value=ClaimSupportResult(supported=True, reason="ok", claim_check_ms=1.0)
        ),
    )
    monkeypatch.setattr(chat_routes, "stream_grounded_tokens", _mock_stream_tokens)

    app = create_app()
    app.dependency_overrides[get_current_scope] = lambda: scope
    app.dependency_overrides[get_db] = _write_db_override
    app.dependency_overrides[get_read_db] = _read_db_override
    app.dependency_overrides[get_rate_limiter] = lambda: SlidingWindowRateLimiter(
        rpm=100, daily_budget=1000, redis_client=None
    )
    app.dependency_overrides[get_daily_spend_limiter] = lambda: DailySpendLimiter(
        cap_usd=5.0, redis_client=None
    )
    app.dependency_overrides[get_concurrency_guard] = lambda: GlobalConcurrencyGuard(max_concurrent=5)
    app.dependency_overrides[get_bulk_detector] = lambda: BulkExtractionDetector(max_requests=50)

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        resp = await client.post(
            "/chat/stream",
            json={"question": "What were Apple's iPhone net sales in fiscal 2025?"},
        )

    assert resp.status_code == 200
    assert state["during_llm_stream"] == [(0, 0)]
    assert state["active_write"] == 0
    assert state["active_read"] == 0
    assert state["opened_write"] >= 2
    assert state["opened_read"] >= 1
    events = [
        parse_sse_event(ln[6:]) for ln in resp.text.splitlines() if ln.startswith("data: ")
    ]
    assert any(isinstance(ev, SentenceEvent) for ev in events)
    assert any(isinstance(ev, DoneEvent) for ev in events)
    assert sorted(m.role for m in store.messages.values()) == ["assistant", "user"]
