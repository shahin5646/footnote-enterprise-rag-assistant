import uuid
from datetime import date

import pytest
from sqlalchemy import delete, text
from sqlalchemy.exc import DBAPIError, IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth.scope import AccessScope
from app.db.models import Chunk, Company, Filing
from app.retrieval.queries import (
    full_text_search_chunks,
    hybrid_search_chunks,
    search_chunks,
)


@pytest.mark.integration
@pytest.mark.asyncio
async def test_two_tickers_scope_isolation(test_db_session: AsyncSession) -> None:
    """Test two tickers: one allowed returns rows, other returns strictly zero rows."""
    session = test_db_session

    # Seed companies
    tech_company_aapl = Company(
        ticker="AAPL",
        cik="0000320193",
        name="Apple Inc.",
        sector="Technology",
        fiscal_year_end_month=9,
    )
    tech_company_msft = Company(
        ticker="MSFT",
        cik="0000789019",
        name="Microsoft Corporation",
        sector="Technology",
        fiscal_year_end_month=6,
    )
    session.add_all([tech_company_aapl, tech_company_msft])
    await session.flush()

    # Seed filings
    filing_aapl = Filing(
        company_ticker="AAPL",
        form="10-K",
        fiscal_year=2025,
        period_end=date(2025, 9, 27),
        filing_date=date(2025, 10, 31),
        accession="0000320193-25-000079",
        content_hash="hash_aapl_2025",
        page_count=60,
        status="ready",
    )
    filing_msft = Filing(
        company_ticker="MSFT",
        form="10-K",
        fiscal_year=2025,
        period_end=date(2025, 6, 30),
        filing_date=date(2025, 7, 30),
        accession="0000950170-25-100235",
        content_hash="hash_msft_2025",
        page_count=100,
        status="ready",
    )
    session.add_all([filing_aapl, filing_msft])
    await session.flush()

    # Seed chunks
    chunk_aapl = Chunk(
        id="chunk_aapl_001",
        sector="Technology",
        filing_id=filing_aapl.id,
        company_ticker="AAPL",
        fiscal_year=2025,
        printed_page=23,
        section="Item 7",
        kind="text",
        header="Apple | 10-K | FY2025 | Item 7",
        text="iPhone net sales were $209,586 million in fiscal 2025.",
        embedding=[0.1] * 1536,
        metadata_={"source": "p.23"},
    )
    chunk_msft = Chunk(
        id="chunk_msft_001",
        sector="Technology",
        filing_id=filing_msft.id,
        company_ticker="MSFT",
        fiscal_year=2025,
        printed_page=45,
        section="Item 7",
        kind="text",
        header="Microsoft | 10-K | FY2025 | Item 7",
        text="Intelligent Cloud revenue grew 19% in fiscal 2025.",
        embedding=[0.2] * 1536,
        metadata_={"source": "p.45"},
    )
    session.add_all([chunk_aapl, chunk_msft])
    await session.commit()

    # Scope 1: Analyst allowed ONLY Apple
    aapl_only_scope = AccessScope(
        user_id=uuid.uuid4(),
        role="analyst",
        allowed_tickers=frozenset({"AAPL"}),
    )

    results_aapl = await search_chunks(
        session, "revenue", aapl_only_scope, query_embedding=[0.1] * 1536
    )
    tickers_retrieved = {c.company_ticker for c in results_aapl}
    assert "AAPL" in tickers_retrieved
    assert "MSFT" not in tickers_retrieved

    # Scope 2: Analyst allowed ONLY Microsoft
    msft_only_scope = AccessScope(
        user_id=uuid.uuid4(),
        role="analyst",
        allowed_tickers=frozenset({"MSFT"}),
    )

    results_msft = await search_chunks(
        session, "revenue", msft_only_scope, query_embedding=[0.2] * 1536
    )
    msft_tickers = {c.company_ticker for c in results_msft}
    assert "MSFT" in msft_tickers
    assert "AAPL" not in msft_tickers


@pytest.mark.integration
@pytest.mark.asyncio
async def test_on_delete_restrict_company(test_db_session: AsyncSession) -> None:
    """Condition 5: ON DELETE RESTRICT prevents deleting a company while chunks exist."""
    session = test_db_session

    company = Company(
        ticker="NVDA",
        cik="0001045810",
        name="NVIDIA Corporation",
        sector="Technology",
        fiscal_year_end_month=1,
    )
    session.add(company)
    await session.flush()

    filing = Filing(
        company_ticker="NVDA",
        form="10-K",
        fiscal_year=2025,
        period_end=date(2025, 1, 26),
        filing_date=date(2025, 2, 26),
        accession="0001045810-25-000023",
        content_hash="hash_nvda_2025",
        page_count=85,
        status="ready",
    )
    session.add(filing)
    await session.flush()

    chunk = Chunk(
        id="chunk_nvda_001",
        sector="Technology",
        filing_id=filing.id,
        company_ticker="NVDA",
        fiscal_year=2025,
        printed_page=12,
        section="Item 1",
        kind="text",
        header="NVIDIA | 10-K | FY2025 | Item 1",
        text="Data Center compute revenue grew significantly.",
        embedding=[0.3] * 1536,
        metadata_={},
    )
    session.add(chunk)
    await session.commit()

    # Attempt to delete company -> MUST raise IntegrityError because chunks restrict deletion
    with pytest.raises(IntegrityError):
        await session.execute(delete(Company).where(Company.ticker == "NVDA"))
        await session.commit()

    await session.rollback()


@pytest.mark.integration
@pytest.mark.asyncio
async def test_narrow_coverage_iterative_scan(test_db_session: AsyncSession) -> None:
    """Condition 4: Demonstrate that iterative scan recovers missing rows from clustered data

    when compared against exact search, and fails when iterative scan is off.
    """
    session = test_db_session

    # Seed companies
    companies = [
        Company(ticker="DOMINANT", cik="0000000001", name="Dominant Corp", sector="Technology", fiscal_year_end_month=12),
        Company(ticker="NARROW", cik="0000000002", name="Narrow Corp", sector="Technology", fiscal_year_end_month=12),
    ]
    session.add_all(companies)
    await session.flush()

    filing = Filing(
        company_ticker="NARROW",
        form="10-K",
        fiscal_year=2025,
        period_end=date(2025, 12, 31),
        filing_date=date(2026, 2, 1),
        accession="0000000002-26-000001",
        content_hash="hash_narrow",
        page_count=50,
        status="ready",
    )
    filing_dom = Filing(
        company_ticker="DOMINANT",
        form="10-K",
        fiscal_year=2025,
        period_end=date(2025, 12, 31),
        filing_date=date(2026, 2, 1),
        accession="0000000001-26-000001",
        content_hash="hash_dom",
        page_count=50,
        status="ready",
    )
    session.add_all([filing, filing_dom])
    await session.flush()

    # Clustered data: 100 dominant chunks tightly clustered near query [1.0, 0, 0...]
    # 5 narrow chunks slightly further away [0.5, 0.5, 0...]
    dominant_chunks = [
        Chunk(
            id=f"dom_chunk_{i}",
            sector="Technology",
            filing_id=filing_dom.id,
            company_ticker="DOMINANT",
            fiscal_year=2025,
            printed_page=i + 1,
            section="Item 7",
            header="Dominant | Item 7",
            text=f"Dominant revenue paragraph {i}",
            embedding=[0.99] + [0.01] * 1535,
            metadata_={},
        )
        for i in range(100)
    ]

    narrow_chunks = [
        Chunk(
            id=f"narrow_chunk_{j}",
            sector="Technology",
            filing_id=filing.id,
            company_ticker="NARROW",
            fiscal_year=2025,
            printed_page=j + 1,
            section="Item 7",
            header="Narrow | Item 7",
            text=f"Narrow target passage {j}",
            embedding=[0.5] * 2 + [0.0] * 1534,
            metadata_={},
        )
        for j in range(5)
    ]
    session.add_all(dominant_chunks + narrow_chunks)
    await session.commit()

    # Query with narrow scope allowing only NARROW
    narrow_scope = AccessScope(user_id=uuid.uuid4(), role="analyst", allowed_tickers=frozenset({"NARROW"}))
    query_vector = [1.0] + [0.0] * 1535

    # Force planner to use HNSW index by dropping B-tree index in this transaction
    await session.execute(text("DROP INDEX IF EXISTS ix_chunks_company_fy_page CASCADE;"))

    # 1. Exact scan reference (disabling index scan entirely, brute-force table scan)
    await session.execute(text("SET LOCAL enable_indexscan = 'off';"))
    await session.execute(text("SET LOCAL enable_bitmapscan = 'off';"))
    exact_results = await search_chunks(
        session, "target", narrow_scope, query_embedding=query_vector, limit=10, enable_iterative_scan=False
    )
    print(f"\n[DEMO] Exact scan (brute-force): retrieved {len(exact_results)} rows")
    assert len(exact_results) == 5

    # 2. Re-enable index scan with iterative scan explicitly OFF and ef_search=10
    # Demonstrates starvation: dominant cluster (100 vectors) saturates the HNSW queue,
    # and post-filtering on company_ticker = 'NARROW' drops all 10 candidates -> 0 rows returned!
    await session.execute(text("SET LOCAL enable_indexscan = 'on';"))
    await session.execute(text("SET LOCAL enable_seqscan = 'off';"))
    await session.execute(text("SET LOCAL hnsw.ef_search = 10;"))
    starved_results = await search_chunks(
        session, "target", narrow_scope, query_embedding=query_vector, limit=10, enable_iterative_scan=False
    )
    print(f"[DEMO] Index scan with hnsw.iterative_scan = 'off': retrieved {len(starved_results)} rows (starvation/failure)")
    assert len(starved_results) == 0

    # 3. Iterative scan ON ('relaxed_order') traverses past the dominant cluster
    # until limit matching rows are found, successfully recovering all 5 narrow targets!
    iterative_results = await search_chunks(
        session, "target", narrow_scope, query_embedding=query_vector, limit=10, enable_iterative_scan=True
    )
    print(f"[DEMO] Index scan with hnsw.iterative_scan = 'relaxed_order': retrieved {len(iterative_results)} rows (recovered)")
    assert len(iterative_results) == 5
    assert {c.company_ticker for c in iterative_results} == {"NARROW"}


@pytest.mark.integration
@pytest.mark.asyncio
async def test_hybrid_and_fulltext_scope_isolation(test_db_session: AsyncSession) -> None:
    """Verify that full_text_search_chunks and hybrid_search_chunks strictly enforce AccessScope."""
    session = test_db_session

    # Seed AAPL and MSFT companies
    company_aapl = Company(
        ticker="AAPL",
        cik="0000320193",
        name="Apple Inc.",
        sector="Technology",
        fiscal_year_end_month=9,
    )
    company_msft = Company(
        ticker="MSFT",
        cik="0000789019",
        name="Microsoft Corporation",
        sector="Technology",
        fiscal_year_end_month=6,
    )
    session.add_all([company_aapl, company_msft])
    await session.flush()

    filing_aapl = Filing(
        company_ticker="AAPL",
        form="10-K",
        fiscal_year=2025,
        period_end=date(2025, 9, 27),
        filing_date=date(2025, 10, 31),
        accession="0000320193-25-000079",
        content_hash="hash_aapl_scope_test",
        page_count=60,
        status="ready",
    )
    filing_msft = Filing(
        company_ticker="MSFT",
        form="10-K",
        fiscal_year=2025,
        period_end=date(2025, 6, 30),
        filing_date=date(2025, 7, 30),
        accession="0000950170-25-100235",
        content_hash="hash_msft_scope_test",
        page_count=85,
        status="ready",
    )
    session.add_all([filing_aapl, filing_msft])
    await session.flush()

    dummy_vec = [0.05] * 1536
    chunk_aapl = Chunk(
        id="c_v1_aapl_scope_test",
        sector="Technology",
        filing_id=filing_aapl.id,
        company_ticker="AAPL",
        fiscal_year=2025,
        printed_page=23,
        section="Item 7",
        kind="text",
        header="Apple Inc. | Form 10-K | FY2025 | Item 7",
        text="iPhone revenue grew strongly during fiscal 2025 in cloud markets.",
        embedding=dummy_vec,
    )
    chunk_msft = Chunk(
        id="c_v1_msft_scope_test",
        sector="Technology",
        filing_id=filing_msft.id,
        company_ticker="MSFT",
        fiscal_year=2025,
        printed_page=50,
        section="Item 8",
        kind="text",
        header="Microsoft Corp. | Form 10-K | FY2025 | Item 8",
        text="Cloud revenue grew strongly during fiscal 2025 across all segments.",
        embedding=dummy_vec,
    )
    session.add_all([chunk_aapl, chunk_msft])
    await session.commit()

    # Scope restricted strictly to AAPL
    aapl_scope = AccessScope(user_id=uuid.uuid4(), role="analyst", allowed_tickers=frozenset({"AAPL"}))

    # 1. Full-text search for "revenue grew cloud"
    ft_results = await full_text_search_chunks(session, "revenue grew cloud", aapl_scope, limit=5)
    assert len(ft_results) > 0
    assert all(c.company_ticker == "AAPL" for c in ft_results)
    assert not any(c.company_ticker == "MSFT" for c in ft_results)

    # 2. Hybrid search for "revenue grew cloud"
    hyb_results = await hybrid_search_chunks(
        session,
        "revenue grew cloud",
        aapl_scope,
        is_public_data=True,
        query_embedding=dummy_vec,
        limit=5,
    )
    assert len(hyb_results) > 0
    assert all(c.company_ticker == "AAPL" for c in hyb_results)
    assert not any(c.company_ticker == "MSFT" for c in hyb_results)


@pytest.mark.integration
@pytest.mark.asyncio
async def test_postgres_footnote_api_role_cannot_write_index_tables(
    test_db_session: AsyncSession,
) -> None:
    """Part B B2 (Postgres): footnote_api DB role can SELECT filings/chunks but cannot INSERT/UPDATE/DELETE."""
    session = test_db_session
    await session.execute(text("SET LOCAL ROLE footnote_api;"))

    # SELECT is allowed
    res = await session.execute(text("SELECT COUNT(*) FROM filings;"))
    assert res.scalar() is not None

    # INSERT / UPDATE / DELETE must fail with insufficient_privilege
    for write_stmt in (
        "INSERT INTO companies (ticker, cik, name, sector, fiscal_year_end_month) VALUES ('TEST', '9999999999', 'Test', 'Technology', 12)",
        "UPDATE filings SET status = 'error'",
        "DELETE FROM chunks",
    ):
        with pytest.raises(DBAPIError, match="permission denied"):
            await session.execute(text(write_stmt))
        await session.rollback()
        await session.execute(text("SET LOCAL ROLE footnote_api;"))


@pytest.mark.integration
@pytest.mark.asyncio
async def test_acl_change_within_limit(test_db_session: AsyncSession) -> None:
    """Integration (architecture §8a, Q6): DB analyst_coverage updates apply on the next request."""
    from app.auth.service import load_access_scope
    from app.db.models import AnalystCoverage, Profile

    session = test_db_session
    user_id = uuid.uuid4()
    session.add_all(
        [
            Company(ticker="AAPL", cik="0000320193", name="Apple Inc.", sector="Technology", fiscal_year_end_month=9),
            Company(ticker="MSFT", cik="0000789019", name="Microsoft Corporation", sector="Technology", fiscal_year_end_month=6),
        ]
    )
    await session.execute(
        text("INSERT INTO auth.users (id, email) VALUES (:uid, :email) ON CONFLICT (email) DO UPDATE SET id = EXCLUDED.id"),
        {"uid": user_id, "email": f"acl-{user_id.hex[:8]}@driftwood.example"},
    )
    session.add(Profile(id=user_id, role="analyst"))
    await session.flush()
    session.add(AnalystCoverage(profile_id=user_id, company_ticker="AAPL"))
    await session.commit()

    scope_1 = await load_access_scope(session, user_id=user_id)
    assert scope_1.allowed_tickers == frozenset({"AAPL"})

    await session.execute(delete(AnalystCoverage).where(AnalystCoverage.profile_id == user_id))
    session.add(AnalystCoverage(profile_id=user_id, company_ticker="MSFT"))
    await session.commit()

    scope_2 = await load_access_scope(session, user_id=user_id)
    assert scope_2.allowed_tickers == frozenset({"MSFT"})
    assert scope_2.allows_ticker("AAPL") is False


@pytest.mark.integration
@pytest.mark.asyncio
async def test_audit_log_is_append_only_postgres(test_db_session: AsyncSession) -> None:
    """Postgres BEFORE UPDATE/DELETE trigger rejects mutations on audit_log."""
    from app.audit.logger import write_audit_event

    session = test_db_session
    entry = await write_audit_event(
        session,
        actor_id=uuid.uuid4(),
        action="coverage_change",
        target_type="analyst",
        target_id="u1",
        metadata={"tickers": ["NVDA"]},
    )
    entry_id = entry.id
    await session.commit()

    with pytest.raises(DBAPIError, match="append-only"):
        await session.execute(
            text("UPDATE audit_log SET action = 'tampered' WHERE id = :id"),
            {"id": entry_id},
        )
    await session.rollback()

    with pytest.raises(DBAPIError, match="append-only"):
        await session.execute(text("DELETE FROM audit_log WHERE id = :id"), {"id": entry_id})
    await session.rollback()


@pytest.mark.integration
@pytest.mark.asyncio
async def test_withdrawn_filing_returns_zero_hits_postgres(test_db_session: AsyncSession) -> None:
    """Postgres end-to-end withdrawal removes chunks, invalidates answer_cache, and yields 0 hits."""
    from datetime import date

    from app.db.models import AnswerCache, Chunk, Company, Filing
    from app.ingestion.worker import withdraw_or_supersede_filing
    from app.retrieval.queries import vector_search_chunks

    session = test_db_session
    await session.merge(
        Company(
            ticker="AAPL",
            cik="0000320193",
            name="Apple Inc.",
            sector="Technology",
            fiscal_year_end_month=9,
        )
    )
    filing = Filing(
        company_ticker="AAPL",
        form="10-K",
        fiscal_year=2025,
        period_end=date(2025, 9, 27),
        filing_date=date(2025, 10, 31),
        accession="0000320193-25-999999",
        content_hash="abc123",
        page_count=1,
        status="ready",
    )
    session.add(filing)
    await session.flush()

    vec = [0.1] + [0.0] * 1535
    session.add(
        Chunk(
            id="c_withdraw_test_1",
            sector="Technology",
            filing_id=filing.id,
            company_ticker="AAPL",
            fiscal_year=2025,
            printed_page=23,
            section="MD&A",
            kind="text",
            header="Net sales",
            text="iPhone net sales withdrawal probe $209,586 million",
            embedding=vec,
            metadata_={"accession": "0000320193-25-999999"},
        )
    )
    filing_id = filing.id
    cache_key = f"k_withdraw_{filing_id}"
    session.add(
        AnswerCache(
            cache_key=cache_key,
            coverage_hash="cov_1",
            resolved_companies=["AAPL"],
            resolved_fiscal_years=[2025],
            question_text="Withdrawn test Q",
            answer_text="Withdrawn test A",
            citations=[],
            index_version="v1",
            prompt_version="v2",
            model_version="gpt-5.4-mini",
            is_valid=True,
        )
    )
    await session.commit()

    aapl_scope = AccessScope(
        user_id=uuid.uuid4(), role="analyst", allowed_tickers=frozenset({"AAPL"})
    )
    assert len(await full_text_search_chunks(session, "withdrawal probe", aapl_scope, limit=5)) == 1

    await withdraw_or_supersede_filing(
        session,
        accession="0000320193-25-999999",
        superseded_by_accession="0000320193-25-999998",
        reason="10-K/A supersession integration check",
    )
    await session.commit()

    assert len(await vector_search_chunks(session, "withdrawal", aapl_scope, is_public_data=True, query_embedding=vec, limit=5)) == 0
    assert len(await full_text_search_chunks(session, "withdrawal probe", aapl_scope, limit=5)) == 0
    valid_flag = (
        await session.execute(
            text("SELECT is_valid FROM answer_cache WHERE cache_key = :ck"),
            {"ck": cache_key},
        )
    ).scalar_one()
    assert valid_flag is False


@pytest.mark.integration
@pytest.mark.asyncio
async def test_postgres_read_login_role_inherits_select_and_rejects_writes(
    test_db_session: AsyncSession,
) -> None:
    """Login role footnote_reader inherits footnote_api SELECTs and rejects all writes at Postgres."""
    from sqlalchemy.engine import make_url
    from sqlalchemy.ext.asyncio import create_async_engine
    from sqlalchemy.pool import NullPool

    from app.core.config import settings

    session = test_db_session
    role_row = (
        await session.execute(
            text(
                "SELECT r.rolcanlogin, r.rolinherit, "
                "EXISTS ("
                "  SELECT 1 FROM pg_auth_members m "
                "  JOIN pg_roles grp ON grp.oid = m.roleid "
                "  WHERE m.member = r.oid AND grp.rolname = 'footnote_api'"
                ") AS inherits_api "
                "FROM pg_roles r WHERE r.rolname = 'footnote_reader'"
            )
        )
    ).first()
    assert role_row is not None
    assert role_row[0] is True
    assert role_row[1] is True
    assert role_row[2] is True

    ephemeral_pw = f"tmp_{uuid.uuid4().hex}"
    await session.execute(text(f"ALTER ROLE footnote_reader WITH PASSWORD '{ephemeral_pw}'"))
    await session.commit()

    base_url = settings.TEST_DATABASE_URL
    if base_url.startswith("postgresql://"):
        base_url = base_url.replace("postgresql://", "postgresql+asyncpg://", 1)
    elif base_url.startswith("postgresql+psycopg2://"):
        base_url = base_url.replace("postgresql+psycopg2://", "postgresql+asyncpg://", 1)

    reader_url = make_url(base_url).set(username="footnote_reader", password=ephemeral_pw)
    reader_engine = create_async_engine(reader_url, poolclass=NullPool)
    try:
        async with reader_engine.connect() as conn:
            tx_ro = (await conn.execute(text("SHOW transaction_read_only"))).scalar_one()
            assert tx_ro == "on"

            assert (await conn.execute(text("SELECT COUNT(*) FROM filings"))).scalar() is not None
            assert (await conn.execute(text("SELECT COUNT(*) FROM answer_cache"))).scalar() is not None

            for write_stmt in (
                "INSERT INTO companies (ticker, cik, name, sector, fiscal_year_end_month) VALUES ('TEST', '9999999999', 'Test', 'Technology', 12)",
                "INSERT INTO answer_cache (id, cache_key, coverage_hash, resolved_companies, resolved_fiscal_years, question_text, answer_text, citations, index_version, prompt_version, model_version, is_valid) VALUES (gen_random_uuid(), 'k_ro_probe', 'cov', '[\"AAPL\"]'::jsonb, '[2025]'::jsonb, 'q', 'a', '[]'::jsonb, 'v1', 'v1', 'm', true)",
                "UPDATE filings SET status = 'error'",
                "DELETE FROM chunks",
            ):
                with pytest.raises(DBAPIError, match="read-only transaction|permission denied"):
                    await conn.execute(text(write_stmt))
                await conn.rollback()
    finally:
        await reader_engine.dispose()
        await session.execute(text("ALTER ROLE footnote_reader WITH PASSWORD NULL"))
        await session.commit()


@pytest.mark.integration
@pytest.mark.asyncio
async def test_semantic_cache_pgvector_isolation_and_rls_reader(
    test_db_session: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Real Postgres pgvector HNSW semantic cache enforces scope/TTL isolation and RLS SELECT."""
    import math
    from datetime import UTC, datetime, timedelta

    from sqlalchemy import select
    from sqlalchemy.engine import make_url
    from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
    from sqlalchemy.pool import NullPool

    from app.cache.answer_cache import AnswerCacheService, CachedSentence
    from app.core.config import settings
    from app.db.models import AnswerCache
    from app.graph.nodes.analyze import analyze_question

    monkeypatch.setattr(settings, "SEMANTIC_CACHE_ENABLED", True)
    session = test_db_session
    partner_scope = AccessScope(user_id=uuid.uuid4(), role="partner", allowed_tickers=frozenset())
    analyst_scope = AccessScope(
        user_id=uuid.uuid4(), role="analyst", allowed_tickers=frozenset({"NVDA"})
    )

    def _vec(theta: float) -> list[float]:
        return [math.cos(theta), math.sin(theta)] + [0.0] * 1534

    svc = AnswerCacheService(
        redis_client=None,
        semantic_enabled=True,
        semantic_threshold=0.84,
        record_global_metrics=False,
    )
    baseline_q = "What export-control-related risks to its business did NVIDIA disclose in the 10-K covering the year ended January 28, 2024?"
    base_analyzed = analyze_question(baseline_q, scope=partner_scope)
    key = await svc.store(
        scope=partner_scope,
        analyzed=base_analyzed,
        sentences=[
            CachedSentence(
                text="NVIDIA disclosed export controls could limit manufacturing options.",
                citations=[
                    {
                        "company": "NVDA",
                        "form": "10-K",
                        "fiscal_year": 2024,
                        "page": 26,
                        "section": "Item 1A",
                    }
                ],
            )
        ],
        query_embedding=_vec(0.0),
        session=session,
    )
    assert key is not None

    # Read using least-privilege footnote_reader role under Postgres RLS.
    ephemeral_pw = f"tmp_{uuid.uuid4().hex}"
    await session.execute(text(f"ALTER ROLE footnote_reader WITH PASSWORD '{ephemeral_pw}'"))
    await session.commit()

    base_url = settings.TEST_DATABASE_URL
    if base_url.startswith("postgresql://"):
        base_url = base_url.replace("postgresql://", "postgresql+asyncpg://", 1)
    elif base_url.startswith("postgresql+psycopg2://"):
        base_url = base_url.replace("postgresql+psycopg2://", "postgresql+asyncpg://", 1)

    reader_url = make_url(base_url).set(username="footnote_reader", password=ephemeral_pw)
    reader_engine = create_async_engine(reader_url, poolclass=NullPool)
    reader_maker = async_sessionmaker(reader_engine, expire_on_commit=False)
    try:
        async with reader_maker() as r_sess:
            p1_analyzed = analyze_question(
                "How did NVIDIA describe export control threats to its operations in its FY2024 10-K?",
                scope=partner_scope,
            )
            hit = await svc.lookup_semantic(
                scope=partner_scope,
                analyzed=p1_analyzed,
                query_embedding=_vec(0.28),  # cos(0.28) ~= 0.9610 >= 0.93
                session=r_sess,
                write_session=session,
            )
            assert hit is not None
            assert hit.layer == "semantic"
            assert hit.similarity is not None and hit.similarity >= 0.93
            assert hit.sentences[0].citations[0]["page"] == 26

            # Identical embedding still MUST miss when ANY hard scope attribute differs!
            for probe_q, probe_scope in (
                (
                    "What export-control-related risks did NVIDIA disclose in its FY2023 10-K?",
                    partner_scope,
                ),
                (
                    "What export-control-related risks did Amazon disclose in its FY2024 10-K?",
                    partner_scope,
                ),
                (
                    "What export-control-related risks did NVIDIA disclose in its FY2024 10-Q?",
                    partner_scope,
                ),
                (
                    "According to NVIDIA's fiscal 2024 filing, how could shifts in U.S. export regulations hurt the company?",
                    partner_scope,
                ),
                (baseline_q, analyst_scope),
            ):
                analyzed_probe = analyze_question(probe_q, scope=probe_scope)
                assert (
                    await svc.lookup_semantic(
                        scope=probe_scope,
                        analyzed=analyzed_probe,
                        query_embedding=_vec(0.0),
                        session=r_sess,
                    )
                    is None
                ), f"pgvector failed to isolate hard scope for probe={probe_q}"

            # Prompt version isolation
            v4_svc = AnswerCacheService(
                redis_client=None,
                prompt_version="v4",
                semantic_enabled=True,
                semantic_threshold=0.93,
                record_global_metrics=False,
            )
            assert (
                await v4_svc.lookup_semantic(
                    scope=partner_scope,
                    analyzed=p1_analyzed,
                    query_embedding=_vec(0.0),
                    session=r_sess,
                )
                is None
            )

            # TTL expiration in real SQL WHERE created_at >= cutoff
            row = (
                await session.execute(select(AnswerCache).where(AnswerCache.cache_key == key))
            ).scalar_one()
            row.created_at = datetime.now(UTC) - timedelta(seconds=90_000)
            await session.commit()
            assert (
                await svc.lookup_semantic(
                    scope=partner_scope,
                    analyzed=p1_analyzed,
                    query_embedding=_vec(0.0),
                    session=r_sess,
                )
                is None
            )
    finally:
        await reader_engine.dispose()
        await session.execute(text("ALTER ROLE footnote_reader WITH PASSWORD NULL"))
        await session.commit()
