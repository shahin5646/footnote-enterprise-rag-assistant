"""Postgres durable ingestion queue using FOR UPDATE SKIP LOCKED (backend rules & §10)."""

from __future__ import annotations

import uuid
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta
from typing import Any

import structlog
from sqlalchemy import Select, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.audit.logger import write_audit_event
from app.core.config import settings
from app.db.models import Filing, IngestionJob
from app.ingestion.edgar import EdgarFilingCandidate

logger = structlog.get_logger(__name__)

DEFAULT_RETRY_BACKOFF_SECONDS = 60.0
AlertCallback = Callable[[str, dict[str, Any]], Awaitable[None]]


async def emit_ingestion_failure_alert(
    session: AsyncSession,
    *,
    job: IngestionJob,
    reason: str,
    alert_cb: AlertCallback | None = None,
) -> dict[str, Any]:
    """Emit structured alert + immutable audit_log record for failed/dead ingestion jobs (§12a)."""
    payload: dict[str, Any] = {
        "job_id": str(job.id),
        "accession": job.accession,
        "company_ticker": job.company_ticker,
        "form": job.form,
        "status": job.status,
        "attempts": job.attempts,
        "max_attempts": job.max_attempts,
        "reason": reason[:300],
    }
    logger.error("ingestion_failure_alert", **payload)
    await write_audit_event(
        session,
        actor_id=None,
        action="ingestion_failure_alert",
        target_type="ingestion_job",
        target_id=str(job.id),
        metadata=payload,
    )
    if alert_cb is not None:
        await alert_cb("ingestion_failure_alert", payload)
    return payload


async def enqueue_filing_job(
    session: AsyncSession,
    candidate: EdgarFilingCandidate,
    *,
    max_attempts: int | None = None,
    force: bool = False,
) -> IngestionJob | None:
    """Enqueue an ingestion job idempotently, skipping ready/withdrawn filings and open jobs."""
    if not force:
        existing_filing = (
            await session.execute(
                select(Filing).where(Filing.accession == candidate.accession)
            )
        ).scalar_one_or_none()
        if existing_filing is not None and existing_filing.status in ("ready", "withdrawn"):
            return None

        open_job = (
            await session.execute(
                select(IngestionJob)
                .where(IngestionJob.accession == candidate.accession)
                .where(IngestionJob.status.in_(("queued", "running", "completed")))
                .limit(1)
            )
        ).scalar_one_or_none()
        if open_job is not None:
            return None

    now = datetime.now(UTC)
    job = IngestionJob(
        accession=candidate.accession,
        company_ticker=candidate.ticker,
        form=candidate.form,
        fiscal_year=candidate.fiscal_year,
        period_end=candidate.period_end,
        filing_date=candidate.filing_date,
        source_url=candidate.source_url,
        status="queued",
        attempts=0,
        max_attempts=max_attempts or settings.INGESTION_MAX_ATTEMPTS,
        run_after=now,
        created_at=now,
        updated_at=now,
    )
    session.add(job)
    await session.flush()
    return job


def build_claim_next_job_stmt(now: datetime | None = None) -> Select[IngestionJob]:
    """Build Postgres FOR UPDATE SKIP LOCKED claim query (§10, backend rules)."""
    eff_now = now or datetime.now(UTC)
    return (
        select(IngestionJob)
        .where(IngestionJob.status.in_(("queued", "failed")))
        .where(IngestionJob.run_after <= eff_now)
        .order_by(IngestionJob.created_at.asc())
        .with_for_update(skip_locked=True)
        .limit(1)
    )


async def claim_next_job(
    session: AsyncSession,
    *,
    worker_id: str,
    now: datetime | None = None,
) -> IngestionJob | None:
    """Atomically claim the next runnable job using FOR UPDATE SKIP LOCKED."""
    eff_now = now or datetime.now(UTC)
    res = await session.execute(build_claim_next_job_stmt(eff_now))
    job = res.scalar_one_or_none()
    if job is None:
        return None

    job.status = "running"
    job.attempts += 1
    job.locked_by = worker_id
    job.locked_at = eff_now
    job.updated_at = eff_now
    await session.flush()
    return job


async def complete_job(
    session: AsyncSession,
    job_id: uuid.UUID,
    *,
    rows_written: int,
    embedding_calls: int,
) -> None:
    """Mark an ingestion job completed and persist telemetry counts."""
    now = datetime.now(UTC)
    await session.execute(
        update(IngestionJob)
        .where(IngestionJob.id == job_id)
        .values(
            status="completed",
            locked_by=None,
            locked_at=None,
            last_error=None,
            rows_written=rows_written,
            embedding_calls=embedding_calls,
            updated_at=now,
        )
    )
    await session.flush()


async def fail_or_dead_letter_job(
    session: AsyncSession,
    job: IngestionJob,
    *,
    error_message: str,
    backoff_seconds: float = DEFAULT_RETRY_BACKOFF_SECONDS,
    alert_cb: AlertCallback | None = None,
) -> IngestionJob:
    """Schedule bounded exponential retry or transition exhausted job to 'dead' + raise alert."""
    now = datetime.now(UTC)
    sanitized_error = error_message.strip()[:1000]
    job.locked_by = None
    job.locked_at = None
    job.last_error = sanitized_error
    job.updated_at = now

    if job.attempts >= job.max_attempts:
        job.status = "dead"
        await session.flush()
        await emit_ingestion_failure_alert(
            session,
            job=job,
            reason=f"retries_exhausted: {sanitized_error}",
            alert_cb=alert_cb,
        )
        return job

    delay = backoff_seconds * (2 ** max(0, job.attempts - 1))
    job.status = "failed"
    job.run_after = now + timedelta(seconds=delay)
    await session.flush()
    return job
