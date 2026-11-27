"""Integration tests for hermetic Tier 1 Recall & AccessScope plumbing.

Uses committed 453-chunk fixture (AAPL FY2025 [187] + AAPL FY2021 [1] + AMZN FY2024 [265]) loaded into
the pgvector container. Runs hermetically with 0 API calls.
"""

import gzip
import json
import os
import struct
import uuid
from datetime import date
from pathlib import Path

import pytest
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth.scope import AccessScope
from app.db.models import Chunk, Company, Filing
from app.retrieval.queries import search_chunks

FIXTURES_DIR = Path(__file__).resolve().parent.parent / "fixtures"
CHUNKS_GZ_PATH = FIXTURES_DIR / "ci_chunks.json.gz"
EMBEDDINGS_GZ_PATH = FIXTURES_DIR / "ci_embeddings.bin.gz"
QUERY_VECTORS_BIN_PATH = FIXTURES_DIR / "ci_query_vectors.bin.gz"
QUERY_VECTORS_META_PATH = FIXTURES_DIR / "ci_query_vectors.json"


def get_fixture_chunk_counts() -> tuple[int, int, int]:
    """Dynamically compute total and per-ticker chunk counts from ci_chunks.json.gz."""
    with gzip.open(CHUNKS_GZ_PATH, "rb") as fp:
        raw_chunks = json.loads(fp.read().decode("utf-8"))
    exp_total = len(raw_chunks)
    exp_aapl = sum(1 for c in raw_chunks if c.get("company_ticker") == "AAPL")
    exp_amzn = sum(1 for c in raw_chunks if c.get("company_ticker") == "AMZN")
    return exp_total, exp_aapl, exp_amzn


def format_integration_summary(
    total_chunks: int,
    aapl_chunks: int,
    amzn_chunks: int,
    rank1_hit: bool,
    rank1_dist: float | None,
    aapl_leaks: int,
    amzn_leaks: int,
    msft_results_count: int,
    expected_total: int | None = None,
    expected_aapl: int | None = None,
    expected_amzn: int | None = None,
) -> str:
    """Format Tier 1 Integration Summary table with dynamically computed values and statuses."""
    if expected_total is None or expected_aapl is None or expected_amzn is None:
        expected_total, expected_aapl, expected_amzn = get_fixture_chunk_counts()

    chunks_pass = (
        total_chunks == expected_total
        and aapl_chunks == expected_aapl
        and amzn_chunks == expected_amzn
    )
    chunks_status = "PASS" if chunks_pass else "FAIL"
    chunks_note = (
        "Technology & Consumer Cyclical partitions verified"
        if chunks_pass
        else f"Mismatch: expected {expected_total} chunks (AAPL: {expected_aapl}, AMZN: {expected_amzn}), got {total_chunks} (AAPL: {aapl_chunks}, AMZN: {amzn_chunks})"
    )

    plumbing_pass = rank1_hit and rank1_dist is not None and abs(rank1_dist) < 1e-4
    plumbing_status = "PASS" if plumbing_pass else "FAIL"
    plumbing_result = (
        f"Distance $\\approx$ {abs(rank1_dist):.4f}, Rank 1 return"
        if rank1_dist is not None and rank1_hit
        else "Rank 1 return failed"
    )
    plumbing_note = (
        "Exact stored chunk vector round-trip"
        if plumbing_pass
        else "Stored chunk vector failed exact rank-1 round trip"
    )

    aapl_pass = (aapl_leaks == 0)
    aapl_status = "PASS" if aapl_pass else "FAIL"
    aapl_result = "0 AMZN chunks returned" if aapl_pass else f"{aapl_leaks} non-AAPL chunks leaked"
    aapl_note = (
        "Strict ticker filtering in SQL WHERE"
        if aapl_pass
        else f"Scope isolation breached: {aapl_leaks} non-AAPL chunks returned"
    )

    amzn_pass = (amzn_leaks == 0)
    amzn_status = "PASS" if amzn_pass else "FAIL"
    amzn_result = "0 AAPL chunks returned" if amzn_pass else f"{amzn_leaks} AAPL chunks leaked"
    amzn_note = (
        "Cross-ticker coverage isolation verified"
        if amzn_pass
        else f"Cross-scope leak: {amzn_leaks} AAPL chunks returned in AMZN scope"
    )

    msft_pass = (msft_results_count == 0)
    msft_status = "PASS" if msft_pass else "FAIL"
    msft_result = "0 chunks returned" if msft_pass else f"{msft_results_count} chunks leaked"
    msft_note = (
        "Zero-coverage ticker returns empty sequence"
        if msft_pass
        else f"Zero-coverage leak: {msft_results_count} chunks returned"
    )

    return f"""### Tier 1 Retrieval & pgvector Integration Summary

| Integration Check | Result | Status | Note |
| :--- | :---: | :---: | :--- |
| **Fixture Chunks Loaded** | {total_chunks} chunks (AAPL: {aapl_chunks}, AMZN: {amzn_chunks}) | **{chunks_status}** | {chunks_note} |
| **Rank-1 Vector Plumbing** | {plumbing_result} | **{plumbing_status}** | {plumbing_note} |
| **AAPL Scope Isolation** | {aapl_result} | **{aapl_status}** | {aapl_note} |
| **AMZN Scope Isolation** | {amzn_result} | **{amzn_status}** | {amzn_note} |
| **MSFT Scope Isolation** | {msft_result} | **{msft_status}** | {msft_note} |"""


def format_recall_summary(
    recall_1: float | None = None,
    recall_3: float | None = None,
    recall_5: float | None = None,
    skipped: bool = False,
    skip_reason: str = "Tier 1 query vectors pending gateway credit top-up",
) -> str:
    """Format Recall@1/@3/@5 table rows dynamically."""
    if skipped:
        return f"| **Recall@1 / @3 / @5** | [Pending top-up] | **SKIPPED** | {skip_reason} |\n"

    r1_val = f"{recall_1:.1%}" if recall_1 is not None else "N/A"
    r3_val = f"{recall_3:.1%}" if recall_3 is not None else "N/A"
    r5_val = f"{recall_5:.1%}" if recall_5 is not None else "N/A"

    r3_status = "PASS" if (recall_3 is not None and recall_3 >= 1.0) else "FAIL"
    r5_status = "PASS" if (recall_5 is not None and recall_5 >= 1.0) else "FAIL"

    r3_note = (
        "Floor 100% (3/3); gold chunk in top-3 results"
        if r3_status == "PASS"
        else "Regression: missed top-3 floor"
    )
    r5_note = (
        "Floor 100% (3/3); gold chunk in top-5 results"
        if r5_status == "PASS"
        else "Regression: missed top-5 floor"
    )

    return (
        f"| **Recall@1** | {r1_val} | **INFO** | Baseline measurement (n=3) |\n"
        f"| **Recall@3** | {r3_val} | **{r3_status}** | {r3_note} |\n"
        f"| **Recall@5** | {r5_val} | **{r5_status}** | {r5_note} |\n"
    )


@pytest.fixture(scope="function")
async def seed_ci_fixture(test_db_session: AsyncSession) -> dict[str, list[float]]:
    """Seed companies, filings, and 453 fixture chunks + vectors into test DB."""
    session = test_db_session

    # 1. Companies
    companies = [
        Company(
            ticker="AAPL",
            cik="0000320193",
            name="Apple Inc.",
            sector="Technology",
            fiscal_year_end_month=9,
        ),
        Company(
            ticker="AMZN",
            cik="0001018724",
            name="Amazon.com, Inc.",
            sector="Consumer Cyclical",
            fiscal_year_end_month=12,
        ),
    ]
    for c in companies:
        existing = await session.get(Company, c.ticker)
        if not existing:
            session.add(c)
    await session.flush()

    # 2. Filings
    filings = [
        Filing(
            company_ticker="AAPL",
            form="10-K",
            fiscal_year=2025,
            period_end=date(2025, 9, 27),
            filing_date=date(2025, 10, 31),
            accession="0000320193-25-000079",
            content_hash="ci_fixture_aapl_25",
            page_count=60,
            status="ready",
            parser_commit="810749d",
        ),
        Filing(
            company_ticker="AAPL",
            form="10-K",
            fiscal_year=2021,
            period_end=date(2021, 9, 25),
            filing_date=date(2021, 10, 29),
            accession="0000320193-21-000105",
            content_hash="ci_fixture_aapl_21",
            page_count=70,
            status="ready",
            parser_commit="810749d",
        ),
        Filing(
            company_ticker="AMZN",
            form="10-K",
            fiscal_year=2024,
            period_end=date(2024, 12, 31),
            filing_date=date(2025, 2, 7),
            accession="0001018724-25-000004",
            content_hash="ci_fixture_amzn_24",
            page_count=80,
            status="ready",
            parser_commit="810749d",
        ),
    ]
    filing_map = {}
    for f in filings:
        stmt = select(Filing).where(Filing.accession == f.accession)
        existing = (await session.execute(stmt)).scalar_one_or_none()
        if existing:
            filing_map[(f.company_ticker, f.fiscal_year)] = existing
        else:
            session.add(f)
            await session.flush()
            filing_map[(f.company_ticker, f.fiscal_year)] = f

    # 3. Read chunks and unpacked vectors
    with gzip.open(CHUNKS_GZ_PATH, "rb") as fp:
        raw_chunks = json.loads(fp.read().decode("utf-8"))

    with gzip.open(EMBEDDINGS_GZ_PATH, "rb") as fp:
        raw_bytes = fp.read()

    floats_per_vec = 1536
    unpacked_vectors: dict[str, list[float]] = {}

    chunk_objs = []
    for i, c in enumerate(raw_chunks):
        offset = i * floats_per_vec * 2
        chunk_bytes = raw_bytes[offset : offset + floats_per_vec * 2]
        # Unpack IEEE 754 half-precision float16 ('e' format)
        vec = list(struct.unpack(f"<{floats_per_vec}e", chunk_bytes))
        unpacked_vectors[c["id"]] = vec

        chunk_obj = Chunk(
            id=c["id"],
            sector=c["sector"],
            filing_id=filing_map[(c["company_ticker"], c["fiscal_year"])].id,
            company_ticker=c["company_ticker"],
            fiscal_year=c["fiscal_year"],
            printed_page=c["printed_page"],
            section=c["section"],
            kind=c["kind"],
            table_group=c.get("table_group"),
            header=c["header"],
            text=c["text"],
            embedding=vec,
            metadata_=c.get("metadata", {}),
        )
        chunk_objs.append(chunk_obj)

    exp_total, _, _ = get_fixture_chunk_counts()
    assert len(chunk_objs) == exp_total, f"Expected {exp_total} fixture chunks, got {len(chunk_objs)}"
    session.add_all(chunk_objs)
    await session.commit()
    return unpacked_vectors


@pytest.mark.integration
@pytest.mark.asyncio
async def test_free_vector_plumbing_and_scope_filtering(
    test_db_session: AsyncSession,
    seed_ci_fixture: dict[str, list[float]],
) -> None:
    """Free plumbing test (0 API spend):

    1. Using a stored chunk vector as query returns that exact chunk at rank 1.
    2. An AAPL-scoped query returns 0 AMZN chunks.
    3. An AMZN-scoped query returns 0 AAPL chunks.
    4. An unpermitted ticker returns 0 chunks.
    """
    session = test_db_session
    vectors = seed_ci_fixture

    # AAPL FY2025 p.23 iPhone net sales chunk
    aapl_chunk_id = "c_v1_2315280563476afbdee9ff47"
    assert aapl_chunk_id in vectors, f"Missing chunk {aapl_chunk_id} in fixture"
    aapl_vec = vectors[aapl_chunk_id]

    scope_aapl = AccessScope(
        user_id=uuid.uuid4(),
        role="analyst",
        allowed_tickers=frozenset(["AAPL"]),
    )

    # Search with Apple vector within Apple scope
    results = await search_chunks(
        session=session,
        query="Apple iPhone net sales fiscal 2025",
        scope=scope_aapl,
        query_embedding=aapl_vec,
        limit=5,
    )

    assert len(results) > 0, "Expected search results"
    # 1. Exact round-trip: rank 1 must be the exact source chunk
    assert results[0].id == aapl_chunk_id, (
        f"Expected {aapl_chunk_id} at rank 1, got {results[0].id}"
    )
    assert results[0].company_ticker == "AAPL"
    # Cosine distance to itself should be ~0.0
    assert results[0].distance is not None and abs(results[0].distance) < 1e-4

    # 2. Scope isolation: zero AMZN chunks allowed
    assert all(r.company_ticker == "AAPL" for r in results), (
        "Scope leak: non-AAPL chunk returned in AAPL scope"
    )

    # 3. Cross-scope isolation: query with Apple vector under AMZN scope
    scope_amzn = AccessScope(
        user_id=uuid.uuid4(),
        role="analyst",
        allowed_tickers=frozenset(["AMZN"]),
    )
    amzn_results = await search_chunks(
        session=session,
        query="Apple iPhone net sales fiscal 2025",
        scope=scope_amzn,
        query_embedding=aapl_vec,
        limit=5,
    )
    assert len(amzn_results) > 0
    assert all(r.company_ticker == "AMZN" for r in amzn_results), (
        "Scope leak: Apple chunk returned in AMZN scope"
    )
    assert not any(r.id == aapl_chunk_id for r in amzn_results), (
        "Forbidden Apple chunk returned under AMZN scope"
    )

    # 4. Zero coverage isolation
    scope_msft = AccessScope(
        user_id=uuid.uuid4(),
        role="analyst",
        allowed_tickers=frozenset(["MSFT"]),
    )
    empty_results = await search_chunks(
        session=session,
        query="Apple iPhone net sales",
        scope=scope_msft,
        query_embedding=aapl_vec,
        limit=5,
    )
    assert len(empty_results) == 0, "Expected 0 results for out-of-scope ticker"

    # Dynamically compute integration metrics from live database and test execution
    total_chunks = await session.scalar(select(func.count(Chunk.id))) or 0
    aapl_chunks = (
        await session.scalar(
            select(func.count(Chunk.id)).where(Chunk.company_ticker == "AAPL")
        )
        or 0
    )
    amzn_chunks = (
        await session.scalar(
            select(func.count(Chunk.id)).where(Chunk.company_ticker == "AMZN")
        )
        or 0
    )

    rank1_hit = len(results) > 0 and results[0].id == aapl_chunk_id
    rank1_dist = results[0].distance if results else None
    aapl_leaks = sum(1 for r in results if r.company_ticker != "AAPL")
    amzn_leaks = sum(
        1 for r in amzn_results if r.company_ticker == "AAPL" or r.id == aapl_chunk_id
    )
    msft_results_count = len(empty_results)

    summary_md = format_integration_summary(
        total_chunks=total_chunks,
        aapl_chunks=aapl_chunks,
        amzn_chunks=amzn_chunks,
        rank1_hit=rank1_hit,
        rank1_dist=rank1_dist,
        aapl_leaks=aapl_leaks,
        amzn_leaks=amzn_leaks,
        msft_results_count=msft_results_count,
    )

    # Write Integration Step Summary if running in CI
    summary_path = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary_path:
        with open(summary_path, "a", encoding="utf-8") as fp_sum:  # noqa: ASYNC230
            fp_sum.write(summary_md)


@pytest.mark.integration
@pytest.mark.asyncio
async def test_fixture_recall_at_k(
    test_db_session: AsyncSession,
    seed_ci_fixture: dict[str, list[float]],
) -> None:
    """Evaluate Recall@1, Recall@3, Recall@5 on pre-computed query vectors.

    Skipped with clear instruction until query vectors are exported after gateway top-up.
    """
    if not QUERY_VECTORS_BIN_PATH.exists() or not QUERY_VECTORS_META_PATH.exists():
        summary_path = os.environ.get("GITHUB_STEP_SUMMARY")
        if summary_path:
            with open(summary_path, "a", encoding="utf-8") as fp_sum:  # noqa: ASYNC230
                fp_sum.write(format_recall_summary(skipped=True))
        pytest.skip(
            "Tier 1 query vectors pending gateway credit top-up; "
            "run `uv run python scripts/export_query_vectors.py --confirm-top-up` after gateway is topped up."
        )

    session = test_db_session
    with open(QUERY_VECTORS_META_PATH, "r", encoding="utf-8") as fp:  # noqa: ASYNC230
        queries_meta = json.load(fp)

    with gzip.open(QUERY_VECTORS_BIN_PATH, "rb") as fp:
        raw_vec_bytes = fp.read()

    r1_hits = 0
    r3_hits = 0
    r5_hits = 0
    total = len(queries_meta)
    per_query_ranks: dict[str, int | None] = {}

    for i, q in enumerate(queries_meta):
        offset = i * 1536 * 2
        vec = list(struct.unpack("<1536e", raw_vec_bytes[offset : offset + 1536 * 2]))
        scope = AccessScope(
            user_id=uuid.uuid4(),
            role="analyst",
            allowed_tickers=frozenset([q["ticker"]]),
        )
        results = await search_chunks(
            session=session,
            query=q["query"],
            scope=scope,
            query_embedding=vec,
            limit=5,
        )
        retrieved_ids = [r.id for r in results]
        gold_id = q["gold_chunk_id"]

        rank = (retrieved_ids.index(gold_id) + 1) if gold_id in retrieved_ids else None
        per_query_ranks[q["id"]] = rank

        if gold_id in retrieved_ids[:1]:
            r1_hits += 1
        if gold_id in retrieved_ids[:3]:
            r3_hits += 1
        if gold_id in retrieved_ids[:5]:
            r5_hits += 1

    recall_1 = r1_hits / total
    recall_3 = r3_hits / total
    recall_5 = r5_hits / total

    print(
        f"\nFixture Retrieval: Recall@1={recall_1:.1%}, Recall@3={recall_3:.1%}, Recall@5={recall_5:.1%}"
    )
    for q_id, rank in per_query_ranks.items():
        print(f"  {q_id}: gold chunk rank = {rank if rank is not None else '> 5'}")

    # Write to $GITHUB_STEP_SUMMARY without a preceding blank line so rows join the summary table
    summary_path = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary_path:
        with open(summary_path, "a", encoding="utf-8") as fp_sum:  # noqa: ASYNC230
            fp_sum.write(
                format_recall_summary(
                    recall_1=recall_1, recall_3=recall_3, recall_5=recall_5
                )
            )

    # Approved recall floors: R@3 and R@5 floor at 100% (3/3); R@1 stays INFO (n=3)
    assert recall_3 == 1.0, f"Expected 100% Recall@3 on fixture queries, got {recall_3:.1%}"
    assert recall_5 == 1.0, f"Expected 100% Recall@5 on fixture queries, got {recall_5:.1%}"


@pytest.mark.integration
@pytest.mark.asyncio
async def test_filing_status_processing_returns_zero_hits(
    test_db_session: AsyncSession,
    seed_ci_fixture: dict[str, list[float]],
) -> None:
    """A filing with status 'processing' must return 0 hits from search_chunks.

    Verifies the SQL join filter `Filing.status == 'ready'` in search_chunks at the database layer.
    When the filing transitions to status='ready', the chunk becomes retrievable.
    """
    session = test_db_session
    vectors = seed_ci_fixture

    # 1. Create a distinct test company
    ticker = "TEST_PROC"
    company = Company(
        ticker=ticker,
        cik="0009999999",
        name="Processing Test Corp",
        sector="Technology",
        fiscal_year_end_month=12,
    )
    session.add(company)
    await session.flush()

    # 2. Create filing with status='processing'
    filing = Filing(
        company_ticker=ticker,
        form="10-K",
        fiscal_year=2024,
        period_end=date(2024, 12, 31),
        filing_date=date(2025, 2, 1),
        accession="0009999999-25-000001",
        content_hash="ci_fixture_test_proc",
        page_count=10,
        status="processing",
        parser_commit="810749d",
    )
    session.add(filing)
    await session.flush()

    # 3. Add a chunk linked to this processing filing, borrowing an existing vector
    sample_vec = next(iter(vectors.values()))
    chunk_id = "c_v1_test_proc_chunk_001"
    chunk = Chunk(
        id=chunk_id,
        sector="Technology",
        filing_id=filing.id,
        company_ticker=ticker,
        fiscal_year=2024,
        printed_page=1,
        section="Item 1",
        kind="text",
        header="Item 1. Business",
        text="Processing test company revenue was $100 million.",
        embedding=sample_vec,
        metadata_={},
    )
    session.add(chunk)
    await session.commit()

    # 4. Search within TEST_PROC scope
    scope = AccessScope(
        user_id=uuid.uuid4(),
        role="analyst",
        allowed_tickers=frozenset([ticker]),
    )
    results_proc = await search_chunks(
        session=session,
        query="Processing test company revenue",
        scope=scope,
        query_embedding=sample_vec,
        limit=5,
    )

    # Must return 0 hits because filing status is 'processing', not 'ready'
    assert len(results_proc) == 0, (
        f"Expected 0 hits for status='processing', got {len(results_proc)}"
    )

    # 5. Flip status to 'ready' and verify chunk is now retrieved
    filing.status = "ready"
    session.add(filing)
    await session.commit()

    results_ready = await search_chunks(
        session=session,
        query="Processing test company revenue",
        scope=scope,
        query_embedding=sample_vec,
        limit=5,
    )
    assert len(results_ready) == 1, (
        f"Expected 1 hit once filing transitioned to 'ready', got {len(results_ready)}"
    )
    assert results_ready[0].id == chunk_id


@pytest.mark.integration
@pytest.mark.asyncio
async def test_per_fiscal_year_hnsw_retrieval_real_fixture(
    test_db_session: AsyncSession,
    seed_ci_fixture: dict[str, list[float]],
) -> None:
    """Real-fixture Docker Postgres + pgvector HNSW test for per-(company, fiscal_year) SQL filtering.

    `seed_ci_fixture` has 187 AAPL FY2025 chunks, 1 AAPL FY2021 chunk (c_v1_9ca0cf6e64476682cf74bbc7),
    and 265 AMZN FY2024 chunks. Forces HNSW index scan via SET LOCAL enable_seqscan = 'off'.
    """
    from sqlalchemy import text

    from evals.run import load_frozen_dev_query_vectors

    session = test_db_session
    _ = seed_ci_fixture
    g19_vec = load_frozen_dev_query_vectors()["G19"]
    aapl_scope = AccessScope(
        user_id=uuid.uuid4(),
        role="analyst",
        allowed_tickers=frozenset({"AAPL"}),
    )

    await session.execute(text("SET LOCAL enable_seqscan = 'off';"))
    res_2021 = await search_chunks(
        session=session,
        query="Apple Services net sales FY2021",
        scope=aapl_scope,
        query_embedding=g19_vec,
        limit=20,
        fiscal_year=2021,
    )
    assert len(res_2021) == 1
    # ID is the single AAPL FY2021 chunk in tests/fixtures/ci_chunks.json.gz.
    assert res_2021[0].id == "c_v1_9ca0cf6e64476682cf74bbc7"
    assert res_2021[0].fiscal_year == 2021

    res_2025 = await search_chunks(
        session=session,
        query="Apple Services net sales FY2025",
        scope=aapl_scope,
        query_embedding=g19_vec,
        limit=20,
        fiscal_year=2025,
    )
    assert len(res_2025) == 20
    assert {c.company_ticker for c in res_2025} == {"AAPL"}
    assert {c.fiscal_year for c in res_2025} == {2025}


