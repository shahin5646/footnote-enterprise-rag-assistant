"""Integration tests for M0.5 Scoped Vector Search."""

import uuid
from datetime import date

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth.scope import AccessScope
from app.db.models import Chunk, Company, Filing
from app.retrieval.queries import search_chunks, vector_search_chunks


@pytest.mark.integration
@pytest.mark.asyncio
async def test_scoped_vector_search_ticker_filtering(test_db_session: AsyncSession) -> None:
    """Evidence for M0.5:

    - A scope with Apple returns Apple chunks.
    - A scope without Apple returns strictly zero chunks.
    - vector_search_chunks works end-to-end with embed_query.
    """
    session = test_db_session

    company_aapl = Company(
        ticker="AAPL",
        cik="0000320193",
        name="Apple Inc.",
        sector="Technology",
        fiscal_year_end_month=9,
    )
    session.add(company_aapl)
    await session.flush()

    filing_aapl = Filing(
        company_ticker="AAPL",
        form="10-K",
        fiscal_year=2025,
        period_end=date(2025, 9, 27),
        filing_date=date(2025, 10, 31),
        accession="0000320193-25-000079",
        content_hash="hash_aapl_m05",
        page_count=60,
        status="ready",
    )
    session.add(filing_aapl)
    await session.flush()

    chunk_aapl = Chunk(
        id="chunk_aapl_m05_001",
        sector="Technology",
        filing_id=filing_aapl.id,
        company_ticker="AAPL",
        fiscal_year=2025,
        printed_page=23,
        section="Item 7",
        kind="text",
        header="Apple Inc. | 10-K | FY2025 | Item 7",
        text="iPhone net sales were $209,586 million in fiscal 2025.",
        embedding=[0.05] * 1536,
        metadata_={"source": "p.23"},
    )
    session.add(chunk_aapl)
    await session.commit()

    # Case 1: Scope with Apple returns Apple chunk
    scope_with_apple = AccessScope(
        user_id=uuid.uuid4(),
        role="analyst",
        allowed_tickers=frozenset({"AAPL"}),
    )

    results_allowed = await search_chunks(
        session,
        query="iPhone net sales",
        scope=scope_with_apple,
        query_embedding=[0.05] * 1536,
        limit=5,
    )
    assert len(results_allowed) == 1
    assert results_allowed[0].company_ticker == "AAPL"
    assert "209,586" in results_allowed[0].text

    # Case 2: Scope without Apple returns strictly 0 chunks
    scope_without_apple = AccessScope(
        user_id=uuid.uuid4(),
        role="analyst",
        allowed_tickers=frozenset({"MSFT", "GOOGL"}),
    )

    results_disallowed = await search_chunks(
        session,
        query="iPhone net sales",
        scope=scope_without_apple,
        query_embedding=[0.05] * 1536,
        limit=5,
    )
    assert len(results_disallowed) == 0

    # Case 3: vector_search_chunks end-to-end with mock embedder
    class MockEmbeddingClient:
        async def embed_query(self, query: str, *, is_public_data: bool) -> list[float]:
            assert is_public_data is True
            return [0.05] * 1536

    mock_client = MockEmbeddingClient()
    results_vector = await vector_search_chunks(
        session=session,
        query="iPhone net sales",
        scope=scope_with_apple,
        is_public_data=True,
        embedding_client=mock_client,  # type: ignore[arg-type]
        limit=5,
    )
    assert len(results_vector) == 1
    assert results_vector[0].company_ticker == "AAPL"
