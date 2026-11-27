"""Unit tests for M8 partner/admin weak-answer triage and golden-candidate promotion routes."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
import pytest

from app.auth.scope import AccessScope
from app.auth.service import get_current_scope
from app.db.engine import get_db, get_read_db
from app.db.models import AuditLog, Feedback, Message, Thread
from app.main import create_app


class _FakeScalars:
    def __init__(self, rows: list[Any]) -> None:
        self._rows = rows

    def all(self) -> list[Any]:
        return list(self._rows)

    def first(self) -> Any:
        return self._rows[0] if self._rows else None


class _FakeResult:
    def __init__(self, rows: list[Any] | None = None) -> None:
        self._rows = rows or []

    def all(self) -> list[Any]:
        return list(self._rows)

    def first(self) -> Any:
        return self._rows[0] if self._rows else None

    def scalars(self) -> _FakeScalars:
        return _FakeScalars(self._rows)


class _InMemoryAdminSession:
    """In-memory async session simulating Feedback/Message/Thread/AuditLog queries."""

    def __init__(self) -> None:
        self.threads: dict[uuid.UUID, Thread] = {}
        self.messages: dict[uuid.UUID, Message] = {}
        self.feedbacks: dict[uuid.UUID, Feedback] = {}
        self.audit_logs: list[AuditLog] = []
        self.commit_count = 0

    def add(self, obj: Any) -> None:
        if getattr(obj, "id", None) is None:
            obj.id = uuid.uuid4()
        if getattr(obj, "created_at", None) is None:
            obj.created_at = datetime.now(UTC)
        if isinstance(obj, AuditLog):
            self.audit_logs.append(obj)

    async def flush(self) -> None:
        return None

    async def commit(self) -> None:
        self.commit_count += 1

    async def execute(self, stmt: Any) -> _FakeResult:
        sql_str = str(stmt)
        params = stmt.compile().params

        if "FROM feedback" in sql_str and "JOIN messages" in sql_str:
            if "feedback.id =" in sql_str:
                fb_id = next((v for v in params.values() if isinstance(v, uuid.UUID)), None)
                fb = self.feedbacks.get(fb_id) if fb_id is not None else None
                if fb is None:
                    return _FakeResult([])
                msg = self.messages[fb.message_id]
                thread = self.threads[msg.thread_id]
                return _FakeResult([(fb, msg, thread)])

            rating_val = next((v for k, v in params.items() if "rating" in k), -1)
            limit_val = next((v for k, v in params.items() if "param" in k and isinstance(v, int)), 50)
            triples = [
                (fb, self.messages[fb.message_id], self.threads[self.messages[fb.message_id].thread_id])
                for fb in self.feedbacks.values()
                if fb.rating == rating_val
            ]
            triples.sort(key=lambda t: t[0].created_at, reverse=True)
            return _FakeResult(triples[:limit_val])

        if "FROM messages" in sql_str:
            uuid_params = {v for v in params.values() if isinstance(v, uuid.UUID)}
            for v in params.values():
                if isinstance(v, list):
                    uuid_params.update(item for item in v if isinstance(item, uuid.UUID))
            rows = [
                m
                for m in self.messages.values()
                if m.thread_id in uuid_params and m.role == "user"
            ]
            rows.sort(key=lambda m: m.created_at)
            return _FakeResult(rows)

        if "FROM audit_log" in sql_str:
            target_ids: set[str] = set()
            for v in params.values():
                if isinstance(v, str) and v not in {"golden_candidate_promoted", "feedback"}:
                    target_ids.add(v)
                elif isinstance(v, list):
                    target_ids.update(str(item) for item in v)
            rows = [
                a
                for a in self.audit_logs
                if a.action == "golden_candidate_promoted"
                and a.target_type == "feedback"
                and a.target_id in target_ids
            ]
            rows.sort(key=lambda a: a.created_at, reverse=True)
            return _FakeResult(rows)

        return _FakeResult([])


def _seed_store() -> tuple[_InMemoryAdminSession, uuid.UUID, uuid.UUID, uuid.UUID]:
    store = _InMemoryAdminSession()
    now = datetime(2026, 5, 1, 12, 0, tzinfo=UTC)
    analyst_id = uuid.uuid4()
    tid = uuid.uuid4()

    thread = Thread(
        id=tid,
        user_id=analyst_id,
        title="Apple margin comparison",
        created_at=now - timedelta(minutes=10),
        updated_at=now,
    )
    user_msg = Message(
        id=uuid.uuid4(),
        thread_id=tid,
        role="user",
        content="Compare Apple Services gross margin FY2024 vs FY2025.",
        citations=[],
        created_at=now - timedelta(minutes=5),
    )
    bad_assistant_msg = Message(
        id=uuid.uuid4(),
        thread_id=tid,
        role="assistant",
        content="Apple Services margin increased slightly [P1].",
        citations=[
            {
                "chunk_id": "aapl-2025-10k-p28-c1",
                "company": "AAPL",
                "form": "10-K",
                "fiscal_year": 2025,
                "printed_page": 28,
                "source_url": "https://www.sec.gov/Archives/edgar/data/320193/example.htm",
                "label": "Apple, 10-K, FY2025, p. 28",
                "section": "Item 7",
            }
        ],
        done_mode="fallback",
        trace_id="trace-bad-1",
        created_at=now - timedelta(minutes=4),
    )
    good_assistant_msg = Message(
        id=uuid.uuid4(),
        thread_id=tid,
        role="assistant",
        content="Apple Services net sales reached $209,586 million in FY2025 [P2].",
        citations=[],
        done_mode="normal",
        trace_id="trace-good-1",
        created_at=now - timedelta(minutes=2),
    )

    fb_negative_older = Feedback(
        id=uuid.uuid4(),
        message_id=bad_assistant_msg.id,
        user_id=analyst_id,
        rating=-1,
        note="Missed FY2024 baseline number.",
        created_at=now - timedelta(minutes=3),
    )
    fb_positive = Feedback(
        id=uuid.uuid4(),
        message_id=good_assistant_msg.id,
        user_id=analyst_id,
        rating=1,
        note="Accurate.",
        created_at=now - timedelta(minutes=1),
    )

    store.threads[tid] = thread
    for msg in (user_msg, bad_assistant_msg, good_assistant_msg):
        store.messages[msg.id] = msg
    for fb in (fb_negative_older, fb_positive):
        store.feedbacks[fb.id] = fb

    return store, fb_negative_older.id, fb_positive.id, analyst_id


@pytest.mark.asyncio
async def test_admin_feedback_requires_partner_or_admin_role() -> None:
    """Unauthenticated gets 401 and analyst role receives 403 on all M8 admin routes."""
    store, negative_id, _positive_id, analyst_id = _seed_store()
    app = create_app()

    async def _db_override() -> Any:
        yield store

    app.dependency_overrides[get_db] = _db_override
    app.dependency_overrides[get_read_db] = _db_override

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://testserver"
    ) as client:
        unauth_list = await client.get("/admin/feedback")
        assert unauth_list.status_code == 401

        unauth_promote = await client.post(f"/admin/feedback/{negative_id}/promote")
        assert unauth_promote.status_code == 401

        analyst_scope = AccessScope(
            user_id=analyst_id, role="analyst", allowed_tickers=frozenset({"AAPL"})
        )
        app.dependency_overrides[get_current_scope] = lambda: analyst_scope

        analyst_list = await client.get("/admin/feedback")
        assert analyst_list.status_code == 403

        analyst_promote = await client.post(f"/admin/feedback/{negative_id}/promote")
        assert analyst_promote.status_code == 403


@pytest.mark.asyncio
async def test_admin_feedback_list_and_idempotent_promote() -> None:
    """Partner and admin can inspect thumbs-down turns and promote them idempotently without logging filing text."""
    store, negative_id, _positive_id, analyst_id = _seed_store()
    partner_id = uuid.uuid4()
    admin_id = uuid.uuid4()
    app = create_app()

    async def _db_override() -> Any:
        yield store

    app.dependency_overrides[get_db] = _db_override
    app.dependency_overrides[get_read_db] = _db_override
    app.dependency_overrides[get_current_scope] = lambda: AccessScope(
        user_id=partner_id, role="partner", allowed_tickers=frozenset()
    )

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://testserver"
    ) as client:
        list_resp = await client.get("/admin/feedback")
        assert list_resp.status_code == 200
        payload = list_resp.json()
        assert payload["total"] == 1
        assert payload["promoted_count"] == 0
        item = payload["items"][0]
        assert item["feedback_id"] == str(negative_id)
        assert item["rating"] == -1
        assert item["note"] == "Missed FY2024 baseline number."
        assert item["question"] == "Compare Apple Services gross margin FY2024 vs FY2025."
        assert item["done_mode"] == "fallback"
        assert item["trace_id"] == "trace-bad-1"
        assert item["promoted"] is False
        assert item["citations"][0]["company"] == "AAPL"
        assert item["user_id"] == str(analyst_id)

        promote_resp = await client.post(f"/admin/feedback/{negative_id}/promote")
        assert promote_resp.status_code == 200
        promo_data = promote_resp.json()
        assert promo_data["promoted"] is True
        assert promo_data["already_promoted"] is False
        assert promo_data["candidate"]["required_companies"] == ["AAPL"]
        assert promo_data["candidate"]["target_fiscal_years"] == [2025]
        assert promo_data["candidate"]["source_chunk_ids"] == ["aapl-2025-10k-p28-c1"]
        assert promo_data["candidate"]["question"] == "Compare Apple Services gross margin FY2024 vs FY2025."

        assert len(store.audit_logs) == 1
        audit_entry = store.audit_logs[0]
        assert audit_entry.action == "golden_candidate_promoted"
        assert audit_entry.target_type == "feedback"
        assert audit_entry.target_id == str(negative_id)
        # Rule 6: Audit metadata never stores filing/answer/question/note prose
        serialized_meta = str(audit_entry.metadata_)
        assert "Apple Services margin increased" not in serialized_meta
        assert "Missed FY2024" not in serialized_meta

        # Admin role can also triage; repeat promote is idempotent
        app.dependency_overrides[get_current_scope] = lambda: AccessScope(
            user_id=admin_id, role="admin", allowed_tickers=frozenset()
        )
        repeat_resp = await client.post(f"/admin/feedback/{negative_id}/promote")
        assert repeat_resp.status_code == 200
        assert repeat_resp.json()["already_promoted"] is True
        assert len(store.audit_logs) == 1

        refreshed = await client.get("/admin/feedback")
        assert refreshed.status_code == 200
        assert refreshed.json()["promoted_count"] == 1
        assert refreshed.json()["items"][0]["promoted"] is True

        missing_resp = await client.post(f"/admin/feedback/{uuid.uuid4()}/promote")
        assert missing_resp.status_code == 404
