"""EDGAR discovery job for Render 30-minute cron (architecture §12, M5)."""

from __future__ import annotations

import asyncio
import sys
from collections.abc import Sequence
from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.engine import async_session_maker
from app.db.models import Company, Filing
from app.ingestion.edgar import (
    EdgarClient,
    parse_submissions_for_filings,
)
from app.ingestion.queue import enqueue_filing_job


@dataclass(frozen=True)
class DiscoverySummary:
    """Summary of one EDGAR discovery polling cycle (zero filing text)."""

    companies_scanned: int
    candidates_seen: int
    jobs_enqueued: int
    supersessions_detected: int
    enqueued_accessions: list[str]


async def discover_new_filings(
    session: AsyncSession,
    edgar_client: EdgarClient,
    *,
    forms: Sequence[str] = ("10-K", "10-Q", "10-K/A"),
    min_fiscal_year: int | None = 2021,
) -> DiscoverySummary:
    """Poll EDGAR submissions for tracked companies, enqueue new filings, and detect 10-K/A amendments."""
    companies = (await session.execute(select(Company))).scalars().all()
    candidates_seen = 0
    enqueued_accessions: list[str] = []
    supersessions_detected = 0

    for company in companies:
        submissions = await edgar_client.fetch_company_submissions(company.cik)
        candidates = parse_submissions_for_filings(
            submissions,
            ticker=company.ticker,
            cik=company.cik,
            forms=forms,
            min_fiscal_year=min_fiscal_year,
        )
        candidates_seen += len(candidates)

        for cand in candidates:
            if cand.is_amendment:
                prior = (
                    await session.execute(
                        select(Filing)
                        .where(Filing.company_ticker == cand.ticker)
                        .where(Filing.period_end == cand.period_end)
                        .where(Filing.accession != cand.accession)
                        .where(Filing.status == "ready")
                        .limit(1)
                    )
                ).scalar_one_or_none()
                if prior is not None:
                    supersessions_detected += 1

            job = await enqueue_filing_job(session, cand)
            if job is not None:
                enqueued_accessions.append(cand.accession)

    return DiscoverySummary(
        companies_scanned=len(companies),
        candidates_seen=candidates_seen,
        jobs_enqueued=len(enqueued_accessions),
        supersessions_detected=supersessions_detected,
        enqueued_accessions=enqueued_accessions,
    )


async def _async_main() -> int:
    client = EdgarClient()
    async with async_session_maker() as session, session.begin():
        summary = await discover_new_filings(session, client)
    print(
        f"EDGAR discovery complete: companies={summary.companies_scanned} "
        f"candidates={summary.candidates_seen} enqueued={summary.jobs_enqueued} "
        f"amendments={summary.supersessions_detected}"
    )
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(_async_main()))
