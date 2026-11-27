"""Partner/admin feedback triage and golden-candidate promotion endpoints (M8)."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.schemas import (
    AdminFeedbackItem,
    AdminFeedbackListResponse,
    CacheMetricsResponse,
    CitationPayload,
    GoldenCandidatePreview,
    PromoteFeedbackResponse,
)
from app.audit.logger import write_audit_event
from app.auth.scope import AccessScope
from app.auth.service import get_current_scope
from app.cache.answer_cache import get_cache_metrics
from app.core.config import settings
from app.db.engine import get_db, get_read_db
from app.db.models import AuditLog, Feedback, Message, Thread

router = APIRouter(prefix="/admin", tags=["admin"])

_PROMOTE_ACTION = "golden_candidate_promoted"
_PROMOTE_TARGET_TYPE = "feedback"
_ANSWER_EXCERPT_LIMIT = 600


def require_partner_or_admin(
    scope: Annotated[AccessScope, Depends(get_current_scope)],
) -> AccessScope:
    """Restrict M8 feedback triage endpoints to partner or admin roles."""
    if not scope.is_unrestricted:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Partner or admin access required.",
        )
    return scope


def _parse_citations(raw_citations: Any) -> list[CitationPayload]:
    """Validate stored JSON citation payloads defensively without crashing on legacy rows."""
    if not isinstance(raw_citations, list):
        return []
    parsed: list[CitationPayload] = []
    for entry in raw_citations:
        if not isinstance(entry, dict):
            continue
        try:
            parsed.append(CitationPayload.model_validate(entry))
        except ValidationError:
            continue
    return parsed


def _resolve_question_for_turn(
    thread_user_messages: list[Message],
    assistant_msg: Message,
    thread: Thread,
) -> str:
    """Find the nearest preceding user prompt in the thread, falling back to thread title."""
    preceding = [
        m for m in thread_user_messages if m.created_at <= assistant_msg.created_at
    ]
    if preceding:
        preceding.sort(key=lambda m: m.created_at)
        return preceding[-1].content
    if thread_user_messages:
        return thread_user_messages[0].content
    return thread.title


def _build_candidate_preview(
    *,
    feedback: Feedback,
    question: str,
    assistant_msg: Message,
    citations: list[CitationPayload],
) -> GoldenCandidatePreview:
    """Build a structured golden-dataset candidate summary from a flagged answer."""
    raw_answer = assistant_msg.content.strip()
    if len(raw_answer) > _ANSWER_EXCERPT_LIMIT:
        excerpt = f"{raw_answer[: _ANSWER_EXCERPT_LIMIT - 3].rstrip()}..."
    else:
        excerpt = raw_answer

    companies = sorted({c.company for c in citations if c.company})
    fiscal_years = sorted({c.fiscal_year for c in citations})
    chunk_ids: list[str] = []
    seen_chunks: set[str] = set()
    for cit in citations:
        if cit.chunk_id and cit.chunk_id not in seen_chunks:
            seen_chunks.add(cit.chunk_id)
            chunk_ids.append(cit.chunk_id)

    return GoldenCandidatePreview(
        candidate_id=f"cand-{str(feedback.id)[:8]}",
        question=question,
        answer_excerpt=excerpt,
        note=feedback.note,
        required_companies=companies,
        target_fiscal_years=fiscal_years,
        source_chunk_ids=chunk_ids,
        done_mode=assistant_msg.done_mode,
        trace_id=assistant_msg.trace_id,
    )


@router.get("/feedback", response_model=AdminFeedbackListResponse)
async def list_negative_feedback(
    _scope: Annotated[AccessScope, Depends(require_partner_or_admin)],
    session: Annotated[AsyncSession, Depends(get_read_db)],
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
) -> AdminFeedbackListResponse:
    """List thumbs-down feedback turns with question context and promotion status."""
    fb_res = await session.execute(
        select(Feedback, Message, Thread)
        .join(Message, Feedback.message_id == Message.id)
        .join(Thread, Message.thread_id == Thread.id)
        .where(Feedback.rating == -1)
        .order_by(Feedback.created_at.desc())
        .limit(limit)
    )
    triples = list(fb_res.all())
    if not triples:
        return AdminFeedbackListResponse(items=[], total=0, promoted_count=0)

    thread_ids = sorted({thread.id for _fb, _msg, thread in triples}, key=str)
    feedback_id_strs = [str(fb.id) for fb, _msg, _thread in triples]

    user_msg_res = await session.execute(
        select(Message)
        .where(Message.thread_id.in_(thread_ids), Message.role == "user")
        .order_by(Message.created_at.asc())
    )
    user_msgs_by_thread: dict[uuid.UUID, list[Message]] = {}
    for user_msg in user_msg_res.scalars().all():
        user_msgs_by_thread.setdefault(user_msg.thread_id, []).append(user_msg)

    promo_res = await session.execute(
        select(AuditLog)
        .where(
            AuditLog.action == _PROMOTE_ACTION,
            AuditLog.target_type == _PROMOTE_TARGET_TYPE,
            AuditLog.target_id.in_(feedback_id_strs),
        )
        .order_by(AuditLog.created_at.desc())
    )
    promo_by_feedback_id: dict[str, AuditLog] = {}
    for audit_row in promo_res.scalars().all():
        promo_by_feedback_id.setdefault(audit_row.target_id, audit_row)

    items: list[AdminFeedbackItem] = []
    for fb, msg, thread in triples:
        promo_row = promo_by_feedback_id.get(str(fb.id))
        citations = _parse_citations(msg.citations)
        question = _resolve_question_for_turn(
            user_msgs_by_thread.get(thread.id, []),
            msg,
            thread,
        )
        items.append(
            AdminFeedbackItem(
                feedback_id=fb.id,
                message_id=msg.id,
                thread_id=thread.id,
                user_id=fb.user_id,
                rating=fb.rating,
                note=fb.note,
                question=question,
                answer=msg.content,
                citations=citations,
                done_mode=msg.done_mode,
                trace_id=msg.trace_id,
                promoted=promo_row is not None,
                promoted_at=promo_row.created_at if promo_row is not None else None,
                created_at=fb.created_at,
            )
        )

    promoted_count = sum(1 for item in items if item.promoted)
    return AdminFeedbackListResponse(
        items=items,
        total=len(items),
        promoted_count=promoted_count,
    )


@router.post("/feedback/{feedback_id}/promote", response_model=PromoteFeedbackResponse)
async def promote_feedback_to_golden(
    feedback_id: uuid.UUID,
    scope: Annotated[AccessScope, Depends(require_partner_or_admin)],
    session: Annotated[AsyncSession, Depends(get_db)],
) -> PromoteFeedbackResponse:
    """Record an immutable audit promotion event and return a golden candidate preview."""
    row_res = await session.execute(
        select(Feedback, Message, Thread)
        .join(Message, Feedback.message_id == Message.id)
        .join(Thread, Message.thread_id == Thread.id)
        .where(Feedback.id == feedback_id)
    )
    triple = row_res.first()
    if triple is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Feedback record not found.",
        )

    fb, msg, thread = triple
    user_msg_res = await session.execute(
        select(Message)
        .where(Message.thread_id == thread.id, Message.role == "user")
        .order_by(Message.created_at.asc())
    )
    user_msgs = list(user_msg_res.scalars().all())
    question = _resolve_question_for_turn(user_msgs, msg, thread)
    citations = _parse_citations(msg.citations)
    candidate = _build_candidate_preview(
        feedback=fb,
        question=question,
        assistant_msg=msg,
        citations=citations,
    )

    existing_res = await session.execute(
        select(AuditLog)
        .where(
            AuditLog.action == _PROMOTE_ACTION,
            AuditLog.target_type == _PROMOTE_TARGET_TYPE,
            AuditLog.target_id == str(fb.id),
        )
        .order_by(AuditLog.created_at.desc())
    )
    existing = existing_res.scalars().first()
    if existing is not None:
        return PromoteFeedbackResponse(
            feedback_id=fb.id,
            promoted=True,
            already_promoted=True,
            audit_log_id=existing.id,
            promoted_at=existing.created_at,
            candidate=candidate,
        )

    audit_row = await write_audit_event(
        session,
        actor_id=scope.user_id,
        action=_PROMOTE_ACTION,
        target_type=_PROMOTE_TARGET_TYPE,
        target_id=str(fb.id),
        metadata={
            "feedback_id": str(fb.id),
            "message_id": str(msg.id),
            "thread_id": str(thread.id),
            "rating": fb.rating,
            "done_mode": msg.done_mode,
            "trace_id": msg.trace_id,
            "citation_count": len(citations),
            "source_chunk_ids": candidate.source_chunk_ids,
            "required_companies": candidate.required_companies,
            "target_fiscal_years": candidate.target_fiscal_years,
        },
    )
    await session.commit()
    promoted_at = getattr(audit_row, "created_at", None) or datetime.now(UTC)

    return PromoteFeedbackResponse(
        feedback_id=fb.id,
        promoted=True,
        already_promoted=False,
        audit_log_id=audit_row.id,
        promoted_at=promoted_at,
        candidate=candidate,
    )


@router.get("/cache/metrics", response_model=CacheMetricsResponse)
async def get_admin_cache_metrics(
    _scope: Annotated[AccessScope, Depends(require_partner_or_admin)],
) -> CacheMetricsResponse:
    """Return process-wide exact and semantic cache telemetry for partner/admin operators."""
    snap = get_cache_metrics().snapshot()
    return CacheMetricsResponse(
        **snap,
        semantic_enabled=settings.SEMANTIC_CACHE_ENABLED,
        semantic_threshold=settings.SEMANTIC_CACHE_THRESHOLD,
        semantic_ttl_seconds=settings.SEMANTIC_CACHE_TTL_SECONDS,
    )
