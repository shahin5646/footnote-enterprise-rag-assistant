"""Unit tests for M4 Step 2 FastAPI routes (/chat/stream, /sources/chunks/{id}, /threads, /feedback)."""

from __future__ import annotations

import uuid
from collections.abc import AsyncGenerator
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
import pytest
from fastapi import HTTPException

from app.api.routes.chat import get_chat_graph_runner
from app.api.routes.threads import MAX_HISTORY_TURNS, RETENTION_DAYS, purge_expired_threads
from app.api.schemas import CitationPayload, DoneEvent, SentenceEvent, StatusEvent, parse_sse_event
from app.auth.scope import AccessScope
from app.auth.service import get_current_scope
from app.db.engine import get_db, get_read_db
from app.db.models import AuditLog, Feedback, Message, Thread
from app.main import create_app


@dataclass
class _FakeResult:
    rows: list[Any] = field(default_factory=list)
    first_tuple: tuple[Any, ...] | None = None

    def scalar_one_or_none(self) -> Any:
        return self.rows[0] if self.rows else None

    def scalars(self) -> _FakeResult:
        return self

    def all(self) -> list[Any]:
        return list(self.rows)

    def first(self) -> tuple[Any, ...] | None:
        return self.first_tuple


class _InMemoryApiSession:
    """In-memory async session simulating Thread, Message, Feedback, AuditLog, and Chunk reads."""

    def __init__(self, *, user_id: uuid.UUID, allowed_tickers: frozenset[str]) -> None:
        self.user_id = user_id
        self.allowed_tickers = allowed_tickers
        self.threads: dict[uuid.UUID, Thread] = {}
        self.messages: dict[uuid.UUID, Message] = {}
        self.feedbacks: dict[uuid.UUID, Feedback] = {}
        self.audit_logs: list[AuditLog] = []
        self.chunks: dict[str, tuple[Any, Any]] = {}
        self.delete_statements: list[str] = []

    def add(self, obj: Any) -> None:
        if getattr(obj, "id", None) is None:
            obj.id = uuid.uuid4()
        if isinstance(obj, Thread):
            self.threads[obj.id] = obj
        elif isinstance(obj, Message):
            if getattr(obj, "created_at", None) is None:
                obj.created_at = datetime.now(UTC)
            self.messages[obj.id] = obj
        elif isinstance(obj, Feedback):
            self.feedbacks[obj.id] = obj
        elif isinstance(obj, AuditLog):
            self.audit_logs.append(obj)

    async def flush(self) -> None:
        return None

    async def commit(self) -> None:
        return None

    async def delete(self, obj: Any) -> None:
        if isinstance(obj, Thread) and obj.id in self.threads:
            self.threads.pop(obj.id)
            for mid in [m.id for m in self.messages.values() if m.thread_id == obj.id]:
                self.messages.pop(mid, None)

    async def execute(self, stmt: Any) -> _FakeResult:
        sql_str = str(stmt)
        params = stmt.compile().params

        if "DELETE FROM threads" in sql_str:
            self.delete_statements.append(sql_str)
            cutoff = next(v for v in params.values() if isinstance(v, datetime))
            for tid in [t.id for t in self.threads.values() if t.updated_at < cutoff]:
                self.threads.pop(tid, None)
            return _FakeResult()

        if "FROM chunks" in sql_str:
            cid = next((v for k, v in params.items() if k.startswith("id")), None)
            pair = self.chunks.get(cid) if isinstance(cid, str) else None
            if pair is None:
                return _FakeResult(first_tuple=None)
            chunk, _filing = pair
            if "false" in sql_str.lower():
                return _FakeResult(first_tuple=None)
            if self.allowed_tickers and chunk.company_ticker not in self.allowed_tickers:
                return _FakeResult(first_tuple=None)
            return _FakeResult(first_tuple=pair)

        if "FROM messages" in sql_str and "JOIN threads" in sql_str and "feedback" not in sql_str:
            # Message lookup by thread_id (history) or message_id (feedback check)
            if "messages.id =" in sql_str:
                mid = next((v for k, v in params.items() if k.startswith("id")), None)
                m = self.messages.get(mid) if isinstance(mid, uuid.UUID) else None
                if m is None:
                    return _FakeResult(rows=[])
                t = self.threads.get(m.thread_id)
                if t is None or t.user_id != self.user_id:
                    return _FakeResult(rows=[])
                return _FakeResult(rows=[m])
            tid = next((v for v in params.values() if isinstance(v, uuid.UUID)), None)
            cutoff = next((v for v in params.values() if isinstance(v, datetime)), datetime.min.replace(tzinfo=UTC))
            rows = [
                m
                for m in self.messages.values()
                if m.thread_id == tid and m.created_at >= cutoff
            ]
            rows.sort(key=lambda m: m.created_at, reverse=True)
            return _FakeResult(rows=rows[:MAX_HISTORY_TURNS])

        if "FROM messages" in sql_str:
            tid = next((v for v in params.values() if isinstance(v, uuid.UUID)), None)
            cutoff = next((v for v in params.values() if isinstance(v, datetime)), datetime.min.replace(tzinfo=UTC))
            rows = [m for m in self.messages.values() if m.thread_id == tid and m.created_at >= cutoff]
            rows.sort(key=lambda m: m.created_at, reverse=True)
            return _FakeResult(rows=rows[:MAX_HISTORY_TURNS])

        if "FROM threads" in sql_str:
            cutoff = next((v for v in params.values() if isinstance(v, datetime)), None)
            uuids = [v for v in params.values() if isinstance(v, uuid.UUID)]
            if "threads.id =" in sql_str and len(uuids) >= 2:
                tid = uuids[0]
                t = self.threads.get(tid)
                if t is None or t.user_id != self.user_id:
                    return _FakeResult(rows=[])
                if cutoff is not None and t.updated_at < cutoff:
                    return _FakeResult(rows=[])
                return _FakeResult(rows=[t])
            rows = [
                t
                for t in self.threads.values()
                if t.user_id == self.user_id and (cutoff is None or t.updated_at >= cutoff)
            ]
            rows.sort(key=lambda t: t.updated_at, reverse=True)
            return _FakeResult(rows=rows)

        return _FakeResult()


@pytest.mark.asyncio
async def test_chat_stream_sources_threads_q5_and_feedback_routes() -> None:
    """Verify authenticated /chat/stream, /sources/chunks 404 parity, Q5 20-turn/90-day/delete, and /feedback."""
    user_id = uuid.uuid4()
    scope = AccessScope(user_id=user_id, role="analyst", allowed_tickers=frozenset({"AAPL"}))
    store = _InMemoryApiSession(user_id=user_id, allowed_tickers=scope.allowed_tickers)

    aapl_chunk = type(
        "_Chunk",
        (),
        {
            "id": "chunk-aapl-1",
            "company_ticker": "AAPL",
            "fiscal_year": 2025,
            "printed_page": 23,
            "section": "Item 7",
            "kind": "text",
            "header": "AAPL | 10-K | FY2025 | Item 7",
            "text": "iPhone net sales were $209,586 million.",
            "metadata_": {"form": "10-K", "source_url": "https://www.sec.gov/example-aapl"},
        },
    )()
    msft_chunk = type(
        "_Chunk",
        (),
        {
            "id": "chunk-msft-secret",
            "company_ticker": "MSFT",
            "fiscal_year": 2025,
            "printed_page": 45,
            "section": "Item 7",
            "kind": "text",
            "header": "MSFT | 10-K | FY2025 | Item 7",
            "text": "Confidential MSFT chunk.",
            "metadata_": {"form": "10-K", "source_url": "https://www.sec.gov/example-msft"},
        },
    )()
    filing_stub = type("_Filing", (), {"form": "10-K"})()
    store.chunks["chunk-aapl-1"] = (aapl_chunk, filing_stub)
    store.chunks["chunk-msft-secret"] = (msft_chunk, filing_stub)

    # Seed expired (>90 days) thread and a valid thread with 25 turns (>20 cap)
    now = datetime.now(UTC)
    expired_tid = uuid.uuid4()
    store.threads[expired_tid] = Thread(
        id=expired_tid,
        user_id=user_id,
        title="Old expired thread",
        created_at=now - timedelta(days=RETENTION_DAYS + 5),
        updated_at=now - timedelta(days=RETENTION_DAYS + 1),
    )

    active_tid = uuid.uuid4()
    store.threads[active_tid] = Thread(
        id=active_tid,
        user_id=user_id,
        title="Active research",
        created_at=now - timedelta(hours=2),
        updated_at=now - timedelta(minutes=5),
    )
    for idx in range(25):
        mid = uuid.uuid4()
        store.messages[mid] = Message(
            id=mid,
            thread_id=active_tid,
            role="user" if idx % 2 == 0 else "assistant",
            content=f"Turn {idx}",
            citations=[],
            created_at=now - timedelta(minutes=30 - idx),
        )

    app = create_app()

    async def _db_override() -> AsyncGenerator[Any]:
        yield store

    async def _runner(
        question: str,
        passed_scope: AccessScope,
        _history: list[dict[str, str]],
        _read_session: Any,
    ):
        assert passed_scope == scope
        yield StatusEvent(message="Searching Apple FY2025...")
        yield SentenceEvent(
            text="iPhone net sales were $209,586 million in fiscal 2025.",
            citations=[
                CitationPayload(
                    chunk_id="chunk-aapl-1",
                    company="AAPL",
                    form="10-K",
                    fiscal_year=2025,
                    printed_page=23,
                    source_url="https://www.sec.gov/example-aapl",
                    label="Apple Inc., FY2025 10-K, p. 23",
                )
            ],
        )
        yield DoneEvent(cached=False, mode="normal", trace_id=None)

    # 1. Unauthenticated request is rejected before overriding auth
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://testserver"
    ) as client:
        unauth_resp = await client.get("/sources/chunks/chunk-aapl-1")
        assert unauth_resp.status_code == 401

    app.dependency_overrides[get_current_scope] = lambda: scope
    app.dependency_overrides[get_db] = _db_override
    app.dependency_overrides[get_read_db] = _db_override
    app.dependency_overrides[get_chat_graph_runner] = lambda: _runner

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://testserver"
    ) as client:
        # 2. Source endpoint: allowed succeeds, nonexistent & out-of-coverage return IDENTICAL 404
        ok_src = await client.get("/sources/chunks/chunk-aapl-1")
        assert ok_src.status_code == 200
        assert ok_src.json()["printed_page"] == 23
        assert ok_src.json()["text"] == "iPhone net sales were $209,586 million."

        missing_src = await client.get("/sources/chunks/chunk-does-not-exist")
        restricted_src = await client.get("/sources/chunks/chunk-msft-secret")
        assert missing_src.status_code == 404
        assert restricted_src.status_code == 404
        assert missing_src.json() == restricted_src.json() == {"detail": "Source passage not found."}

        # 3. Threads list excludes expired >90-day thread; thread detail enforces 20-turn limit
        list_resp = await client.get("/threads")
        assert list_resp.status_code == 200
        assert [t["id"] for t in list_resp.json()] == [str(active_tid)]

        expired_resp = await client.get(f"/threads/{expired_tid}")
        assert expired_resp.status_code == 404

        detail_resp = await client.get(f"/threads/{active_tid}")
        assert detail_resp.status_code == 200
        msgs = detail_resp.json()["messages"]
        assert len(msgs) == 20
        assert msgs[0]["content"] == "Turn 5"
        assert msgs[-1]["content"] == "Turn 24"

        # 4. POST /chat/stream streams typed SSE frames and persists user + assistant messages
        stream_resp = await client.post(
            "/chat/stream",
            json={"question": "What were Apple's iPhone net sales in fiscal 2025?"},
        )
        assert stream_resp.status_code == 200
        new_thread_id = uuid.UUID(stream_resp.headers["x-thread-id"])
        data_lines = [
            ln[6:] for ln in stream_resp.text.splitlines() if ln.startswith("data: ")
        ]
        parsed_events = [parse_sse_event(line) for line in data_lines]
        assert isinstance(parsed_events[0], StatusEvent)
        assert isinstance(parsed_events[1], SentenceEvent)
        assert isinstance(parsed_events[2], DoneEvent)

        created_msgs = [m for m in store.messages.values() if m.thread_id == new_thread_id]
        assert len(created_msgs) == 2
        assistant_msg = next(m for m in created_msgs if m.role == "assistant")

        # 5. POST /feedback persists +1/-1 and writes immutable audit log
        fb_ok = await client.post(
            "/feedback",
            json={"message_id": str(assistant_msg.id), "rating": 1, "note": "Exact citation"},
        )
        assert fb_ok.status_code == 201
        fb_bad = await client.post(
            "/feedback",
            json={"message_id": str(assistant_msg.id), "rating": 5},
        )
        assert fb_bad.status_code == 422

        # 6. DELETE /threads/{id} cascades messages and writes immutable audit_log entry
        del_resp = await client.delete(f"/threads/{new_thread_id}")
        assert del_resp.status_code == 200
        assert del_resp.json()["deleted"] is True
        assert new_thread_id not in store.threads
        assert not any(m.thread_id == new_thread_id for m in store.messages.values())
        assert [a.action for a in store.audit_logs] == ["feedback_submitted", "thread_deleted"]

    # 7. Q5 retention cleanup removes >90-day threads
    await purge_expired_threads(store, now=now)  # type: ignore[arg-type]
    assert expired_tid not in store.threads
    assert HTTPException is not None
