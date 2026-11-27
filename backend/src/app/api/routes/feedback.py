"""Thumbs-up / thumbs-down feedback endpoint for persisted assistant answers."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.schemas import FeedbackRequest, FeedbackResponse
from app.audit.logger import write_audit_event
from app.auth.scope import AccessScope
from app.auth.service import get_current_scope
from app.cache.answer_cache import invalidate_cache_for_answer
from app.core.config import settings
from app.db.engine import get_db
from app.db.models import Feedback, Message, Thread
from app.resilience.redis_client import AsyncRedisClient

router = APIRouter(prefix="/feedback", tags=["feedback"])


@router.post("", response_model=FeedbackResponse, status_code=status.HTTP_201_CREATED)
async def submit_feedback(
    body: FeedbackRequest,
    scope: Annotated[AccessScope, Depends(get_current_scope)],
    session: Annotated[AsyncSession, Depends(get_db)],
) -> FeedbackResponse:
    """Record thumbs up (+1) or thumbs down (-1) on an owned thread's message."""
    msg_res = await session.execute(
        select(Message)
        .join(Thread, Message.thread_id == Thread.id)
        .where(Message.id == body.message_id, Thread.user_id == scope.user_id)
    )
    msg = msg_res.scalar_one_or_none()
    if msg is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Message not found.")

    entry = Feedback(
        message_id=msg.id,
        user_id=scope.user_id,
        rating=body.rating,
        note=body.note.strip() if body.note else None,
    )
    session.add(entry)
    await session.flush()

    cache_invalidated = 0
    if body.rating == -1:
        redis_client = AsyncRedisClient(settings.REDIS_URL) if settings.REDIS_URL else None
        cache_invalidated = await invalidate_cache_for_answer(
            session,
            answer_text=msg.content,
            redis_client=redis_client,
        )

    await write_audit_event(
        session,
        actor_id=scope.user_id,
        action="feedback_submitted",
        target_type="message",
        target_id=str(msg.id),
        metadata={"rating": body.rating, "cache_invalidated": cache_invalidated},
    )
    await session.commit()
    return FeedbackResponse(id=entry.id, message_id=entry.message_id, rating=entry.rating)
