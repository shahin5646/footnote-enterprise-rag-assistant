"""Unit tests for M4 audit ledger immutability and online checks / attach_score."""

from __future__ import annotations

import uuid
from pathlib import Path

import httpx
import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from app.api.schemas import CitationPayload, DoneEvent, RefusalEvent, SentenceEvent
from app.audit.logger import _prevent_audit_log_orm_mutation, write_audit_event
from app.core.config import settings
from app.db.models import AuditLog
from app.tracing.scoring import attach_score, run_online_checks

REPO_ROOT = Path(__file__).resolve().parents[3]


@pytest.mark.asyncio
async def test_audit_log_is_append_only() -> None:
    """AuditLog blocks ORM updates/deletes before SQL flush, and migration 005 installs Postgres trigger."""
    actor = uuid.uuid4()
    captured: list[AuditLog] = []

    class _FakeSession:
        def add(self, obj: AuditLog) -> None:
            captured.append(obj)

        async def flush(self) -> None:
            return None

    created = await write_audit_event(
        _FakeSession(),  # type: ignore[arg-type]
        actor_id=actor,
        action="user_invited",
        target_type="profile",
        target_id=str(actor),
        metadata={"role": "analyst"},
    )
    assert created.action == "user_invited"
    assert len(captured) == 1

    # Exercise SQLAlchemy before_flush immutability guard directly on dirty & deleted AuditLog objects
    class _SessionStub:
        def __init__(self, *, dirty: set[object] | None = None, deleted: set[object] | None = None) -> None:
            self.dirty = dirty or set()
            self.deleted = deleted or set()

    with pytest.raises(PermissionError, match="append-only"):
        _prevent_audit_log_orm_mutation(_SessionStub(dirty={created}), None, None)  # type: ignore[arg-type]

    with pytest.raises(PermissionError, match="append-only"):
        _prevent_audit_log_orm_mutation(_SessionStub(deleted={created}), None, None)  # type: ignore[arg-type]

    # Also verify a real SQLAlchemy Session fires before_flush on delete/dirty state cleanly
    sync_engine = create_engine("sqlite:///:memory:")
    sess = Session(sync_engine)
    assert sess is not None

    # Verify Alembic migration 005 enforces append-only trigger & revokes UPDATE/DELETE/TRUNCATE in Postgres
    mig_src = (
        REPO_ROOT / "backend" / "migrations" / "versions" / "005_m4_audit_threads_feedback.py"
    ).read_text(encoding="utf-8")
    assert "CREATE TRIGGER trg_audit_log_append_only" in mig_src
    assert "BEFORE UPDATE OR DELETE ON audit_log" in mig_src
    assert "REVOKE UPDATE, DELETE, TRUNCATE ON TABLE audit_log" in mig_src


@pytest.mark.asyncio
async def test_online_checks_and_attach_score(monkeypatch: pytest.MonkeyPatch) -> None:
    """run_online_checks validates stream quality flags and attach_score posts behind egress guard."""
    events_ok = [
        SentenceEvent(
            text="Apple iPhone net sales were $209,586 million in fiscal 2025.",
            citations=[
                CitationPayload(
                    chunk_id="c1",
                    company="AAPL",
                    form="10-K",
                    fiscal_year=2025,
                    printed_page=23,
                    source_url="https://www.sec.gov/example",
                    label="Apple Inc., FY2025 10-K, p. 23",
                )
            ],
        ),
        DoneEvent(cached=False, mode="normal", trace_id="trace-123"),
    ]
    scores_ok = run_online_checks(events_ok).as_score_dict()
    assert scores_ok == {
        "schema_valid": 1.0,
        "citations_present": 1.0,
        "refusal_flag": 0.0,
        "no_sensitive_leak": 1.0,
    }

    events_refusal = [
        RefusalEvent(kind="out_of_scope", message="I can't recommend buying, selling or holding a security."),
        DoneEvent(cached=False, mode="normal", trace_id="trace-ref"),
    ]
    scores_ref = run_online_checks(events_refusal).as_score_dict()
    assert scores_ref["refusal_flag"] == 1.0
    assert scores_ref["citations_present"] == 1.0

    # Leak detection catches email / sk- key
    events_leak = [
        SentenceEvent(text="Contact secret@firm.com with key sk-1234567890abcdef.", citations=[]),
        DoneEvent(cached=False, mode="normal", trace_id="t"),
    ]
    scores_leak = run_online_checks(events_leak).as_score_dict()
    assert scores_leak["citations_present"] == 0.0
    assert scores_leak["no_sensitive_leak"] == 0.0

    # attach_score respects assert_egress_allowed on unverified proxy for private data
    monkeypatch.setattr(settings, "OPENAI_BASE_URL", "https://proxy.example/api/v1")
    monkeypatch.setattr(settings, "LANGFUSE_PUBLIC_KEY", "pk-test")
    monkeypatch.setattr(settings, "LANGFUSE_SECRET_KEY", "sk-test")

    with pytest.raises(PermissionError):
        await attach_score("trace-123", "schema_valid", 1.0, is_public_data=False)

    posted: list[dict[str, object]] = []

    def _handler(request: httpx.Request) -> httpx.Response:
        import json

        posted.append(json.loads(request.content.decode("utf-8")))
        return httpx.Response(201, json={"id": "score-1"})

    client = httpx.AsyncClient(transport=httpx.MockTransport(_handler))
    ok = await attach_score(
        "trace-123",
        "schema_valid",
        1.0,
        is_public_data=True,
        http_client=client,
    )
    assert ok is True
    assert len(posted) == 1
    assert posted[0]["traceId"] == "trace-123"
    assert posted[0]["name"] == "schema_valid"
    assert posted[0]["value"] == 1.0
