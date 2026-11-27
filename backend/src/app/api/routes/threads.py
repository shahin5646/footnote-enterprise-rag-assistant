"""Thread listing, 20-turn history window, 90-day retention, and deletion endpoints (Decision Q5)."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.schemas import (
    CitationPayload,
    DeleteThreadResponse,
    MessageRecord,
    ThreadDetailResponse,
    ThreadSummary,
)
from app.audit.logger import write_audit_event
from app.auth.scope import AccessScope
from app.auth.service import get_current_scope
from app.db.engine import get_db, get_read_db
from app.db.models import Message, Thread

RETENTION_DAYS: int = 90
MAX_HISTORY_TURNS: int = 20

router = APIRouter(prefix="/threads", tags=["threads"])


def retention_cutoff(now: datetime | None = None) -> datetime:
    """Return the earliest timestamp retained under the 90-day policy (Decision Q5)."""
    ref = now or datetime.now(UTC)
    return ref - timedelta(days=RETENTION_DAYS)


async def purge_expired_threads(session: AsyncSession, *, now: datetime | None = None) -> None:
    """Delete threads whose last update is older than RETENTION_DAYS (90 days)."""
    cutoff = retention_cutoff(now)
    await session.execute(delete(Thread).where(Thread.updated_at < cutoff))
    await session.flush()


async def load_recent_thread_history(
    session: AsyncSession,
    *,
    thread_id: uuid.UUID,
    user_id: uuid.UUID,
    now: datetime | None = None,
) -> list[dict[str, str]]:
    """Load at most MAX_HISTORY_TURNS (20) recent messages within the 90-day retention window."""
    cutoff = retention_cutoff(now)
    stmt = (
        select(Message)
        .join(Thread, Message.thread_id == Thread.id)
        .where(
            Thread.id == thread_id,
            Thread.user_id == user_id,
            Thread.updated_at >= cutoff,
            Message.created_at >= cutoff,
        )
        .order_by(Message.created_at.desc())
        .limit(MAX_HISTORY_TURNS)
    )
    rows = list((await session.execute(stmt)).scalars().all())
    rows.reverse()
    return [{"role": m.role, "text": m.content} for m in rows]


@router.get("", response_model=list[ThreadSummary])
async def list_threads(
    scope: Annotated[AccessScope, Depends(get_current_scope)],
    session: Annotated[AsyncSession, Depends(get_read_db)],
) -> list[ThreadSummary]:
    """List user-owned threads updated within the 90-day retention window."""
    cutoff = retention_cutoff()
    stmt = (
        select(Thread)
        .where(Thread.user_id == scope.user_id, Thread.updated_at >= cutoff)
        .order_by(Thread.updated_at.desc())
    )
    rows = (await session.execute(stmt)).scalars().all()
    return [
        ThreadSummary(id=t.id, title=t.title, created_at=t.created_at, updated_at=t.updated_at)
        for t in rows
    ]


@router.get("/{thread_id}", response_model=ThreadDetailResponse)
async def get_thread(
    thread_id: uuid.UUID,
    scope: Annotated[AccessScope, Depends(get_current_scope)],
    session: Annotated[AsyncSession, Depends(get_read_db)],
) -> ThreadDetailResponse:
    """Return one owned thread with up to the last 20 turns inside the 90-day retention window."""
    cutoff = retention_cutoff()
    thread_res = await session.execute(
        select(Thread).where(
            Thread.id == thread_id,
            Thread.user_id == scope.user_id,
            Thread.updated_at >= cutoff,
        )
    )
    thread = thread_res.scalar_one_or_none()
    if thread is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Thread not found.")

    msg_res = await session.execute(
        select(Message)
        .where(Message.thread_id == thread_id, Message.created_at >= cutoff)
        .order_by(Message.created_at.desc())
        .limit(MAX_HISTORY_TURNS)
    )
    msgs = list(msg_res.scalars().all())
    msgs.reverse()

    records = [
        MessageRecord(
            id=m.id,
            role=m.role,
            content=m.content,
            citations=[CitationPayload.model_validate(c) for c in (m.citations or [])],
            notice=m.notice,
            done_mode=m.done_mode,
            trace_id=m.trace_id,
            created_at=m.created_at,
        )
        for m in msgs
    ]
    return ThreadDetailResponse(
        id=thread.id,
        title=thread.title,
        created_at=thread.created_at,
        updated_at=thread.updated_at,
        messages=records,
    )


@router.delete("/{thread_id}", response_model=DeleteThreadResponse)
async def delete_thread(
    thread_id: uuid.UUID,
    scope: Annotated[AccessScope, Depends(get_current_scope)],
    session: Annotated[AsyncSession, Depends(get_db)],
) -> DeleteThreadResponse:
    """Delete an owned thread (cascading messages and feedback) and record an immutable audit entry."""
    thread_res = await session.execute(
        select(Thread).where(Thread.id == thread_id, Thread.user_id == scope.user_id)
    )
    thread = thread_res.scalar_one_or_none()
    if thread is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Thread not found.")

    await session.delete(thread)
    await write_audit_event(
        session,
        actor_id=scope.user_id,
        action="thread_deleted",
        target_type="thread",
        target_id=str(thread_id),
        metadata={"cascade": ["messages", "feedback", "trace_refs"]},
    )
    await session.commit()
    return DeleteThreadResponse(deleted=True, thread_id=thread_id)
