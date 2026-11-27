"""Background ingestion worker, cache invalidation, and filing withdrawal/supersession (M5)."""

from __future__ import annotations

import asyncio
import inspect
import sys
import tempfile
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, date, datetime
from pathlib import Path

from sqlalchemy import delete, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.audit.logger import write_audit_event
from app.cache.answer_cache import invalidate_redis_ticker_keys
from app.core.config import settings
from app.db.engine import async_session_maker
from app.db.models import AnswerCache, Chunk, Company, Filing, IngestionJob
from app.ingestion.canary import CanaryResult, run_canary_suite
from app.ingestion.edgar import EdgarClient
from app.ingestion.pipeline import IngestionReport, ingest_filing
from app.ingestion.queue import (
    AlertCallback,
    claim_next_job,
    complete_job,
    fail_or_dead_letter_job,
)
from app.resilience.redis_client import AsyncRedisClient

IngestFilingFn = Callable[..., Awaitable[IngestionReport]]
DownloadBytesFn = Callable[[str], Awaitable[bytes]]


@dataclass(frozen=True)
class WorkerRunOutcome:
    """Outcome of processing a single claimed ingestion job."""

    claimed: bool
    job_id: uuid.UUID | None = None
    accession: str | None = None
    final_status: str | None = None
    rows_written: int = 0
    embedding_calls: int = 0
    invalidated_cache_rows: int = 0
    superseded_accessions: list[str] | None = None


async def invalidate_answer_cache_for_ticker(
    session: AsyncSession,
    ticker: str,
    *,
    reason: str,
    redis_client: AsyncRedisClient | None = None,
) -> int:
    """Invalidate cached answers touching `ticker` in Postgres and Redis, recording an audit event."""
    clean_ticker = ticker.strip().upper()
    stmt = (
        update(AnswerCache)
        .where(AnswerCache.is_valid.is_(True))
        .where(AnswerCache.resolved_companies.contains([clean_ticker]))
        .values(is_valid=False)
    )
    res = await session.execute(stmt)
    invalidated = int(getattr(res, "rowcount", 0) or 0)
    redis_evicted = await invalidate_redis_ticker_keys(redis_client, [clean_ticker])
    await write_audit_event(
        session,
        actor_id=None,
        action="answer_cache_invalidated",
        target_type="company",
        target_id=clean_ticker,
        metadata={
            "reason": reason,
            "rows_invalidated": invalidated,
            "redis_keys_evicted": redis_evicted,
        },
    )
    return invalidated


async def withdraw_or_supersede_filing(
    session: AsyncSession,
    *,
    accession: str,
    reason: str,
    superseded_by_accession: str | None = None,
    actor_id: uuid.UUID | None = None,
    redis_client: AsyncRedisClient | None = None,
) -> dict[str, int | str]:
    """Withdraw or supersede a filing across index chunks, answer_cache, and audit_log (§8b, §12a)."""
    filing = (
        await session.execute(select(Filing).where(Filing.accession == accession))
    ).scalar_one_or_none()
    if filing is None:
        raise ValueError(f"Filing accession '{accession}' not found.")

    now = datetime.now(UTC)
    filing.status = "withdrawn"
    filing.withdrawn_at = now
    if superseded_by_accession:
        filing.superseded_by_accession = superseded_by_accession

    del_res = await session.execute(delete(Chunk).where(Chunk.filing_id == filing.id))
    chunks_deleted = int(getattr(del_res, "rowcount", 0) or 0)

    cache_invalidated = await invalidate_answer_cache_for_ticker(
        session,
        filing.company_ticker,
        reason=f"filing_withdrawn:{accession}",
        redis_client=redis_client,
    )

    action = "filing_superseded" if superseded_by_accession else "filing_withdrawn"
    await write_audit_event(
        session,
        actor_id=actor_id,
        action=action,
        target_type="filing",
        target_id=accession,
        metadata={
            "company_ticker": filing.company_ticker,
            "superseded_by_accession": superseded_by_accession,
            "chunks_deleted": chunks_deleted,
            "cache_invalidated": cache_invalidated,
            "reason": reason[:300],
        },
    )
    await session.flush()
    return {
        "accession": accession,
        "status": "withdrawn",
        "chunks_deleted": chunks_deleted,
        "cache_invalidated": cache_invalidated,
    }


async def _supersede_prior_filings_if_amendment(
    session: AsyncSession,
    *,
    job: IngestionJob,
    ticker: str,
    redis_client: AsyncRedisClient | None = None,
) -> list[str]:
    """When a 10-K/A amendment completes, withdraw/supersede matching original ready filings."""
    if not (job.form and job.form.upper().endswith("/A") and job.period_end):
        return []

    priors = (
        (
            await session.execute(
                select(Filing)
                .where(Filing.company_ticker == ticker)
                .where(Filing.period_end == job.period_end)
                .where(Filing.accession != job.accession)
                .where(Filing.status == "ready")
            )
        )
        .scalars()
        .all()
    )
    superseded: list[str] = []
    for prior in priors:
        await withdraw_or_supersede_filing(
            session,
            accession=prior.accession,
            superseded_by_accession=job.accession,
            reason=f"Superseded by {job.form} ({job.accession})",
            redis_client=redis_client,
        )
        superseded.append(prior.accession)
    return superseded


async def process_single_job(
    session: AsyncSession,
    *,
    worker_id: str,
    edgar_client: EdgarClient | None = None,
    download_fn: DownloadBytesFn | None = None,
    ingest_fn: IngestFilingFn | None = None,
    alert_cb: AlertCallback | None = None,
    allow_dirty: bool = True,
    redis_client: AsyncRedisClient | None = None,
) -> WorkerRunOutcome:
    """Claim and process one runnable ingestion job with retry/dead-letter and cache hooks."""
    job = await claim_next_job(session, worker_id=worker_id)
    if job is None:
        return WorkerRunOutcome(claimed=False)

    eff_download = download_fn
    if eff_download is None:
        client = edgar_client or EdgarClient()
        eff_download = client.download_filing_bytes
    eff_ingest = ingest_fn or ingest_filing

    try:
        if not job.source_url or not job.company_ticker:
            raise ValueError(f"Ingestion job {job.id} missing source_url or company_ticker.")

        company = await session.get(Company, job.company_ticker.upper())
        if company is None:
            raise ValueError(f"Company '{job.company_ticker}' not registered in companies table.")

        raw_bytes = await eff_download(job.source_url)
        with tempfile.TemporaryDirectory(prefix="footnote_ingest_") as tmpdir:
            html_path = Path(tmpdir) / f"{job.accession}.htm"
            html_path.write_bytes(raw_bytes)
            report = await eff_ingest(
                session=session,
                html_path=html_path,
                ticker=company.ticker,
                cik=company.cik,
                company_name=company.name,
                sector=company.sector,
                fiscal_year=job.fiscal_year or date.today().year,
                period_end=job.period_end or date.today(),
                filing_date=job.filing_date or date.today(),
                accession=job.accession,
                source_url=job.source_url,
                fiscal_year_end_month=company.fiscal_year_end_month,
                form=job.form or "10-K",
                allow_dirty=allow_dirty,
            )

        superseded = await _supersede_prior_filings_if_amendment(
            session, job=job, ticker=company.ticker, redis_client=redis_client
        )
        invalidated = await invalidate_answer_cache_for_ticker(
            session, company.ticker, reason=f"ingested:{job.accession}", redis_client=redis_client
        )
        await complete_job(
            session,
            job.id,
            rows_written=report.chunk_count,
            embedding_calls=report.embedding_count,
        )
        return WorkerRunOutcome(
            claimed=True,
            job_id=job.id,
            accession=job.accession,
            final_status="completed",
            rows_written=report.chunk_count,
            embedding_calls=report.embedding_count,
            invalidated_cache_rows=invalidated,
            superseded_accessions=superseded,
        )
    except Exception as exc:  # noqa: BLE001
        updated = await fail_or_dead_letter_job(
            session,
            job,
            error_message=str(exc),
            alert_cb=alert_cb,
        )
        return WorkerRunOutcome(
            claimed=True,
            job_id=job.id,
            accession=job.accession,
            final_status=updated.status,
        )


async def run_worker_loop(
    *,
    worker_id: str | None = None,
    poll_interval_seconds: float = 5.0,
    max_jobs: int | None = None,
    run_canary_after_batch: bool = False,
    canary_baseline_recall: float | None = None,
) -> int:
    """Continuously poll Postgres queue for ingestion jobs until stopped or max_jobs reached."""
    wid = worker_id or f"worker-{uuid.uuid4().hex[:8]}"
    redis_client = AsyncRedisClient(settings.REDIS_URL) if settings.REDIS_URL else None
    processed = 0
    completed_any = False
    accepts_redis = "redis_client" in inspect.signature(process_single_job).parameters
    while max_jobs is None or processed < max_jobs:
        async with async_session_maker() as session, session.begin():
            if accepts_redis:
                outcome = await process_single_job(
                    session, worker_id=wid, allow_dirty=True, redis_client=redis_client
                )
            else:
                outcome = await process_single_job(session, worker_id=wid, allow_dirty=True)
        if outcome.claimed:
            processed += 1
            if outcome.final_status == "completed":
                completed_any = True
            print(
                f"Worker {wid} processed job={outcome.job_id} acc={outcome.accession} "
                f"status={outcome.final_status} rows={outcome.rows_written} emb={outcome.embedding_calls}"
            )
            continue
        if run_canary_after_batch and completed_any:
            async with async_session_maker() as session, session.begin():
                c_res: CanaryResult = await run_canary_suite(
                    session, baseline_recall=canary_baseline_recall
                )
            print(
                f"Post-ingestion canary: Recall@{c_res.k}={c_res.hits}/{c_res.total_pairs} "
                f"({c_res.recall_at_k * 100:.1f}%) alert={c_res.alert_triggered}"
            )
            completed_any = False
        if max_jobs is not None:
            break
        await asyncio.sleep(poll_interval_seconds)

    if run_canary_after_batch and completed_any:
        async with async_session_maker() as session, session.begin():
            c_res = await run_canary_suite(session, baseline_recall=canary_baseline_recall)
        print(
            f"Post-ingestion canary: Recall@{c_res.k}={c_res.hits}/{c_res.total_pairs} "
            f"({c_res.recall_at_k * 100:.1f}%) alert={c_res.alert_triggered}"
        )
    return processed


if __name__ == "__main__":
    sys.exit(0 if asyncio.run(run_worker_loop()) >= 0 else 1)
