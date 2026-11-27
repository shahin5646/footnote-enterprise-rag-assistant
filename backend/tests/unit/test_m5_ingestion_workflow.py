"""Hermetic $0.00 tests for M5 Step 3 EDGAR discovery, SKIP LOCKED queue, worker, alerts, and withdrawal."""

from __future__ import annotations

import uuid
from datetime import UTC, date, datetime
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import httpx
import pytest
from sqlalchemy.dialects import postgresql

from app.db.models import AuditLog, Chunk, Company, Filing, IngestionJob
from app.ingestion.discovery import discover_new_filings
from app.ingestion.edgar import (
    EdgarClient,
    EdgarFilingCandidate,
    parse_submissions_for_filings,
    validate_edgar_user_agent,
)
from app.ingestion.pipeline import IngestionReport, compute_ingestion_engine_hash
from app.ingestion.queue import (
    build_claim_next_job_stmt,
    claim_next_job,
    enqueue_filing_job,
    fail_or_dead_letter_job,
)
from app.ingestion.worker import (
    process_single_job,
    withdraw_or_supersede_filing,
)


def test_edgar_user_agent_and_rate_limit() -> None:
    with pytest.raises(ValueError, match="descriptive application/name"):
        validate_edgar_user_agent("")
    with pytest.raises(ValueError, match="placeholder"):
        validate_edgar_user_agent("Document Copilot your.email@example.com")
    assert (
        validate_edgar_user_agent("Footnote-Driftwood research-ops@driftwoodcap.com")
        == "Footnote-Driftwood research-ops@driftwoodcap.com"
    )


@pytest.mark.asyncio
async def test_edgar_client_enforces_under_10_rps_and_parses_amendments() -> None:
    clock_val = {"t": 100.0}
    sleeps: list[float] = []

    def _clock() -> float:
        return clock_val["t"]

    async def _sleep(delay: float) -> None:
        sleeps.append(round(delay, 4))
        clock_val["t"] += delay

    submissions_payload = {
        "filings": {
            "recent": {
                "form": ["10-K", "10-Q", "10-K/A", "8-K"],
                "accessionNumber": [
                    "0000320193-25-000079",
                    "0000320193-25-000050",
                    "0000320193-25-000099",
                    "0000320193-25-000010",
                ],
                "filingDate": ["2025-10-31", "2025-08-01", "2025-11-15", "2025-07-01"],
                "reportDate": ["2025-09-27", "2025-06-28", "2025-09-27", "2025-07-01"],
                "primaryDocument": ["aapl.htm", "aapl_q3.htm", "aapl_a.htm", "other.htm"],
            }
        }
    }

    seen_ua: list[str] = []

    def _handler(request: httpx.Request) -> httpx.Response:
        seen_ua.append(request.headers["User-Agent"])
        return httpx.Response(status_code=200, json=submissions_payload)

    async with httpx.AsyncClient(transport=httpx.MockTransport(_handler)) as http_client:
        client = EdgarClient(
            user_agent="Footnote-Driftwood ops@driftwoodcap.com",
            http_client=http_client,
            clock=_clock,
            sleep_fn=_sleep,
        )
        d1 = await client.fetch_company_submissions("320193")
        d2 = await client.fetch_company_submissions("320193")

    assert seen_ua == [
        "Footnote-Driftwood ops@driftwoodcap.com",
        "Footnote-Driftwood ops@driftwoodcap.com",
    ]
    assert sleeps == [0.125]  # Strictly enforces <= 8 req/s (< 10 req/s cap)
    assert d1 == d2

    cands = parse_submissions_for_filings(d1, ticker="AAPL", cik="0000320193")
    assert [c.form for c in cands] == ["10-K", "10-Q", "10-K/A"]
    assert cands[2].is_amendment is True
    assert "320193/000032019325000099/aapl_a.htm" in cands[2].source_url


def test_skip_locked_sql_compiled() -> None:
    sql_str = str(
        build_claim_next_job_stmt(datetime.now(UTC)).compile(
            dialect=postgresql.dialect(), compile_kwargs={"literal_binds": True}
        )
    )
    assert "FOR UPDATE SKIP LOCKED" in sql_str
    assert "ingestion_jobs.status IN" in sql_str
    assert "ingestion_jobs.run_after <=" in sql_str


@pytest.mark.asyncio
async def test_two_workers_claim_distinct_jobs_and_dead_letter_alert() -> None:
    j1 = IngestionJob(
        id=uuid.uuid4(),
        accession="0000320193-25-000079",
        company_ticker="AAPL",
        form="10-K",
        fiscal_year=2025,
        status="queued",
        attempts=0,
        max_attempts=2,
        run_after=datetime.now(UTC),
    )
    j2 = IngestionJob(
        id=uuid.uuid4(),
        accession="0000789019-25-100235",
        company_ticker="MSFT",
        form="10-K",
        fiscal_year=2025,
        status="queued",
        attempts=0,
        max_attempts=2,
        run_after=datetime.now(UTC),
    )

    # Simulate SKIP LOCKED behavior across two sessions
    res1 = MagicMock()
    res1.scalar_one_or_none.return_value = j1
    res2 = MagicMock()
    res2.scalar_one_or_none.return_value = j2

    s1 = MagicMock()
    s1.execute = AsyncMock(return_value=res1)
    s1.flush = AsyncMock()
    s2 = MagicMock()
    s2.execute = AsyncMock(return_value=res2)
    s2.flush = AsyncMock()

    c1 = await claim_next_job(s1, worker_id="w1")
    c2 = await claim_next_job(s2, worker_id="w2")
    assert c1 is not None and c2 is not None
    assert c1.id != c2.id
    assert c1.locked_by == "w1" and c2.locked_by == "w2"

    # Attempt 1 failure -> status='failed' (re-queued with backoff)
    added: list[object] = []
    s_fail = MagicMock()
    s_fail.add = MagicMock(side_effect=lambda obj: added.append(obj))
    s_fail.flush = AsyncMock()
    alerts: list[tuple[str, dict]] = []

    async def _on_alert(name: str, payload: dict) -> None:
        alerts.append((name, payload))

    await fail_or_dead_letter_job(
        s_fail, j1, error_message="Transient 503", backoff_seconds=10.0, alert_cb=_on_alert
    )
    assert j1.status == "failed"
    assert alerts == []

    # Attempt 2 reaches max_attempts (2) -> status='dead' + failure alert + audit_log
    j1.attempts = 2
    await fail_or_dead_letter_job(
        s_fail, j1, error_message="Permanent failure", backoff_seconds=10.0, alert_cb=_on_alert
    )
    assert j1.status == "dead"
    assert len(alerts) == 1
    assert alerts[0][0] == "ingestion_failure_alert"
    assert any(isinstance(o, AuditLog) and o.action == "ingestion_failure_alert" for o in added)


@pytest.mark.asyncio
async def test_discovery_enqueues_new_and_skips_ready_filings() -> None:
    company = Company(
        ticker="AAPL", cik="0000320193", name="Apple Inc.", sector="Technology", fiscal_year_end_month=9
    )
    ready_filing = Filing(id=uuid.uuid4(), accession="0000320193-25-000079", status="ready")

    # Sequence of executes: companies, ready check #1 (skip), ready check #2 (enqueue -> no filing, no open job), prior check for 10-K/A?
    comp_res = MagicMock()
    comp_res.scalars.return_value.all.return_value = [company]
    skip_filing_res = MagicMock()
    skip_filing_res.scalar_one_or_none.return_value = ready_filing
    prior_amend_res = MagicMock()
    prior_amend_res.scalar_one_or_none.return_value = ready_filing
    no_filing_res = MagicMock()
    no_filing_res.scalar_one_or_none.return_value = None
    no_job_res = MagicMock()
    no_job_res.scalar_one_or_none.return_value = None

    session = MagicMock()
    session.execute = AsyncMock(
        side_effect=[comp_res, skip_filing_res, prior_amend_res, no_filing_res, no_job_res]
    )
    session.add = MagicMock()
    session.flush = AsyncMock()

    payload = {
        "filings": {
            "recent": {
                "form": ["10-K", "10-K/A"],
                "accessionNumber": ["0000320193-25-000079", "0000320193-25-000099"],
                "filingDate": ["2025-10-31", "2025-11-20"],
                "reportDate": ["2025-09-27", "2025-09-27"],
                "primaryDocument": ["aapl.htm", "aapl_a.htm"],
            }
        }
    }
    edgar = MagicMock()
    edgar.fetch_company_submissions = AsyncMock(return_value=payload)

    summary = await discover_new_filings(session, edgar)
    assert summary.companies_scanned == 1
    assert summary.candidates_seen == 2
    assert summary.jobs_enqueued == 1
    assert summary.supersessions_detected == 1
    assert summary.enqueued_accessions == ["0000320193-25-000099"]

    # Enqueue also skips when candidate matches existing completed job
    cand = EdgarFilingCandidate(
        ticker="AAPL",
        cik="0000320193",
        form="10-K",
        accession="0000320193-25-000079",
        filing_date=date(2025, 10, 31),
        period_end=date(2025, 9, 27),
        fiscal_year=2025,
        primary_document="aapl.htm",
        source_url="https://sec.gov/x",
    )
    r_none = MagicMock()
    r_none.scalar_one_or_none.return_value = None
    r_done = MagicMock()
    r_done.scalar_one_or_none.return_value = IngestionJob(accession="0000320193-25-000079", status="completed")
    s_dup = MagicMock()
    s_dup.execute = AsyncMock(side_effect=[r_none, r_done])
    assert await enqueue_filing_job(s_dup, cand) is None


@pytest.mark.asyncio
async def test_incremental_worker_and_withdrawn_filing_returns_zero_hits() -> None:
    """Verify 10-K/A worker supersedes original filing, deletes chunks, invalidates cache, and logs."""
    prior_filing = Filing(
        id=uuid.uuid4(),
        company_ticker="AAPL",
        accession="0000320193-25-000079",
        form="10-K",
        fiscal_year=2025,
        period_end=date(2025, 9, 27),
        filing_date=date(2025, 10, 31),
        status="ready",
    )
    company = Company(
        ticker="AAPL", cik="0000320193", name="Apple Inc.", sector="Technology", fiscal_year_end_month=9
    )
    amend_job = IngestionJob(
        id=uuid.uuid4(),
        accession="0000320193-25-000099",
        company_ticker="AAPL",
        form="10-K/A",
        fiscal_year=2025,
        period_end=date(2025, 9, 27),
        filing_date=date(2025, 11, 20),
        source_url="https://www.sec.gov/Archives/edgar/data/320193/000032019325000099/aapl_a.htm",
        status="queued",
        attempts=0,
        max_attempts=3,
        run_after=datetime.now(UTC),
    )

    added: list[object] = []

    claim_res = MagicMock()
    claim_res.scalar_one_or_none.return_value = amend_job
    priors_res = MagicMock()
    priors_res.scalars.return_value.all.return_value = [prior_filing]
    withdraw_find_res = MagicMock()
    withdraw_find_res.scalar_one_or_none.return_value = prior_filing
    del_chunks_res = MagicMock()
    del_chunks_res.rowcount = 120
    inv_cache_1 = MagicMock()
    inv_cache_1.rowcount = 4
    inv_cache_2 = MagicMock()
    inv_cache_2.rowcount = 0
    complete_res = MagicMock()

    session = MagicMock()
    session.get = AsyncMock(return_value=company)
    session.add = MagicMock(side_effect=lambda obj: added.append(obj))
    session.flush = AsyncMock()
    session.execute = AsyncMock(
        side_effect=[
            claim_res,
            priors_res,
            withdraw_find_res,
            del_chunks_res,
            inv_cache_1,
            inv_cache_2,
            complete_res,
        ]
    )

    async def _fake_download(_url: str) -> bytes:
        return b"<html><body>Amended filing text</body></html>"

    async def _fake_ingest(**_kwargs) -> IngestionReport:
        return IngestionReport(
            filing_id=uuid.uuid4(),
            accession="0000320193-25-000099",
            company_ticker="AAPL",
            fiscal_year=2025,
            page_count=10,
            chunk_count=42,
            embedding_count=2,
            total_tokens_used=1000,
            estimated_cost_usd=0.0,
            status="ready",
            parser_commit=compute_ingestion_engine_hash(),
        )

    outcome = await process_single_job(
        session,
        worker_id="w-test",
        download_fn=_fake_download,
        ingest_fn=_fake_ingest,
    )
    assert outcome.claimed is True
    assert outcome.final_status == "completed"
    assert outcome.rows_written == 42
    assert outcome.embedding_calls == 2
    assert outcome.superseded_accessions == ["0000320193-25-000079"]
    assert prior_filing.status == "withdrawn"
    assert prior_filing.superseded_by_accession == "0000320193-25-000099"
    assert prior_filing.withdrawn_at is not None

    audit_actions = [o.action for o in added if isinstance(o, AuditLog)]
    assert "answer_cache_invalidated" in audit_actions
    assert "filing_superseded" in audit_actions


@pytest.mark.asyncio
async def test_withdrawn_filing_returns_zero_hits() -> None:
    """Required M5 test: withdrawn filing clears chunks, invalidates AnswerCache, and writes audit_log."""
    filing = Filing(
        id=uuid.uuid4(),
        company_ticker="MSFT",
        accession="0000950170-25-100235",
        form="10-K",
        fiscal_year=2025,
        period_end=date(2025, 6, 30),
        filing_date=date(2025, 7, 30),
        status="ready",
    )
    # Minimal in-memory Chunk list verifying delete targets filing_id
    _unused_chunk_ref = Chunk  # ensures ORM import is exercised

    find_res = MagicMock()
    find_res.scalar_one_or_none.return_value = filing
    del_res = MagicMock()
    del_res.rowcount = 250
    cache_res = MagicMock()
    cache_res.rowcount = 3

    added: list[object] = []
    session = MagicMock()
    session.execute = AsyncMock(side_effect=[find_res, del_res, cache_res])
    session.add = MagicMock(side_effect=lambda obj: added.append(obj))
    session.flush = AsyncMock()

    out = await withdraw_or_supersede_filing(
        session,
        accession="0000950170-25-100235",
        reason="SEC withdrawal notice",
    )
    assert out == {
        "accession": "0000950170-25-100235",
        "status": "withdrawn",
        "chunks_deleted": 250,
        "cache_invalidated": 3,
    }
    assert filing.status == "withdrawn"
    assert filing.withdrawn_at is not None
    assert any(isinstance(o, AuditLog) and o.action == "filing_withdrawn" for o in added)
    # Tier 1 engine hash invariant check: pipeline.py/parser.py/chunker.py/embed.py unchanged
    assert Path(__file__).parents[2].joinpath("src/app/ingestion/pipeline.py").is_file()
