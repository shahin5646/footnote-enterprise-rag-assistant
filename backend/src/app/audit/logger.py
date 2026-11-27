"""Append-only audit ledger helpers and SQLAlchemy flush guard (architecture §8b)."""

from __future__ import annotations

import uuid
from typing import Any

from sqlalchemy import event
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Session

from app.db.models import AuditLog


@event.listens_for(Session, "before_flush")
def _prevent_audit_log_orm_mutation(
    session: Session,
    _flush_context: Any,
    _instances: Any,
) -> None:
    """Reject any ORM update or delete on AuditLog before SQL hits the wire."""
    for obj in session.dirty:
        if isinstance(obj, AuditLog):
            raise PermissionError("AuditLog is append-only; updating audit records is forbidden.")
    for obj in session.deleted:
        if isinstance(obj, AuditLog):
            raise PermissionError("AuditLog is append-only; deleting audit records is forbidden.")


async def write_audit_event(
    session: AsyncSession,
    *,
    actor_id: uuid.UUID | None,
    action: str,
    target_type: str,
    target_id: str,
    metadata: dict[str, Any] | None = None,
) -> AuditLog:
    """Append an immutable audit event containing ONLY ids/actions/safe metadata (no filing text)."""
    row = AuditLog(
        actor_id=actor_id,
        action=action.strip(),
        target_type=target_type.strip(),
        target_id=str(target_id),
        metadata_=dict(metadata or {}),
    )
    session.add(row)
    await session.flush()
    return row
