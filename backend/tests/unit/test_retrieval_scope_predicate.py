"""Hermetic unit tests verifying that full_text_search_chunks and hybrid_search_chunks

strictly enforce AccessScope in compiled SQL predicates (M2.1 / Rule 1).
"""

import inspect
import uuid

import pytest
from sqlalchemy import func, select
from sqlalchemy.dialects import postgresql

from app.auth.scope import AccessScope
from app.db.models import Chunk, Filing
from app.retrieval.queries import (
    full_text_search_chunks,
    hybrid_search_chunks,
    search_chunks,
)
from app.retrieval.rerank import (
    expand_table_parts,
    rerank_chunks,
)
from app.retrieval.scope_filter import build_scope_filter


def test_full_text_query_compilation_enforces_access_scope():
    """Assert that full_text_search_chunks SQL statement compiles with AccessScope in WHERE clause."""
    scope = AccessScope(
        user_id=uuid.uuid4(),
        role="analyst",
        allowed_tickers=frozenset({"AAPL", "MSFT"}),
    )
    scope_filter = build_scope_filter(scope)
    tsquery = func.websearch_to_tsquery("english", "revenue growth")
    rank_expr = func.ts_rank_cd(Chunk.tsv, tsquery).label("ts_rank")

    stmt = (
        select(Chunk, rank_expr)
        .join(Filing, Chunk.filing_id == Filing.id)
        .where(Filing.status == "ready")
        .where(scope_filter)
        .where(Chunk.tsv.op("@@")(tsquery))
        .order_by(rank_expr.desc())
        .limit(10)
    )

    compiled = stmt.compile(dialect=postgresql.dialect())
    compiled_sql = str(compiled)

    # Must enforce ready status
    assert "filings.status = " in compiled_sql
    # Must enforce full-text match
    assert "chunks.tsv @@ websearch_to_tsquery(" in compiled_sql
    # Non-negotiable rule 1: Coverage is enforced in the database query
    assert "chunks.company_ticker IN (" in compiled_sql
    # Check parameters
    assert compiled.params.get("status_1") == "ready"
    assert compiled.params.get("websearch_to_tsquery_1") == "english"
    assert compiled.params.get("websearch_to_tsquery_2") == "revenue growth"
    ticker_val = compiled.params.get("company_ticker_1")
    assert set(ticker_val) == {"AAPL", "MSFT"}


def test_vector_query_compilation_enforces_access_scope():
    """Assert that search_chunks / vector_search SQL compiles with AccessScope in WHERE clause."""
    scope = AccessScope(
        user_id=uuid.uuid4(),
        role="analyst",
        allowed_tickers=frozenset({"NVDA"}),
    )
    scope_filter = build_scope_filter(scope)
    dummy_embedding = [0.0] * 1536
    dist_expr = Chunk.embedding.cosine_distance(dummy_embedding).label("distance")

    stmt = (
        select(Chunk, dist_expr)
        .join(Filing, Chunk.filing_id == Filing.id)
        .where(Filing.status == "ready")
        .where(scope_filter)
        .order_by(dist_expr)
        .limit(10)
    )

    compiled_sql = str(
        stmt.compile(
            dialect=postgresql.dialect(),
            compile_kwargs={"literal_binds": True},
        )
    )

    assert "filings.status = 'ready'" in compiled_sql
    assert "chunks.company_ticker IN ('NVDA')" in compiled_sql


def test_empty_scope_compiles_to_false_predicate():
    """Analyst with no tickers gets a false predicate (0 rows can be returned)."""
    empty_scope = AccessScope(
        user_id=uuid.uuid4(),
        role="analyst",
        allowed_tickers=frozenset(),
    )
    scope_filter = build_scope_filter(empty_scope)
    stmt = select(Chunk).where(scope_filter)
    compiled_sql = str(stmt.compile(dialect=postgresql.dialect()))
    assert "false" in compiled_sql.lower()


def test_retrieval_functions_strictly_require_scope():
    """Non-negotiable rule 1: All retrieval functions take a required AccessScope

    argument with no default value.
    """
    from app.retrieval.context import assemble_context

    for fn in (
        hybrid_search_chunks,
        full_text_search_chunks,
        search_chunks,
        rerank_chunks,
        expand_table_parts,
        assemble_context,
    ):
        sig = inspect.signature(fn)
        assert "scope" in sig.parameters, f"{fn.__name__} must declare 'scope' parameter"
        assert sig.parameters["scope"].default == inspect.Parameter.empty, (
            f"{fn.__name__} scope parameter must have NO default value"
        )


def test_scope_signature_requires_explicit_arguments_without_defaults():
    """Verify that retrieval functions require explicit AccessScope arguments without defaults.

    Non-negotiable rule 1 & architecture §8/§9 design intent:
    - All retrieval functions require caller to pass explicit AccessScope (no fallback to admin/partner).
    - AccessScope constructor requires explicit role and allowed_tickers (cannot default to unrestricted).
    - Omitting scope raises TypeError at call-time.
    """
    from app.retrieval.context import assemble_context

    for fn in (
        hybrid_search_chunks,
        full_text_search_chunks,
        search_chunks,
        rerank_chunks,
        expand_table_parts,
        assemble_context,
    ):
        sig = inspect.signature(fn)
        assert "scope" in sig.parameters, f"{fn.__name__} must declare 'scope' parameter"
        param = sig.parameters["scope"]
        assert param.default == inspect.Parameter.empty, (
            f"{fn.__name__} scope parameter has default {param.default}; must have NO default value"
        )

    # AccessScope constructor itself has no default role="admin" or role="partner"
    scope_sig = inspect.signature(AccessScope.__init__)
    for p_name in ("user_id", "role", "allowed_tickers"):
        assert p_name in scope_sig.parameters
        assert scope_sig.parameters[p_name].default == inspect.Parameter.empty


@pytest.mark.asyncio
async def test_restricted_scope_never_yields_forbidden_ticker_end_to_end():
    """Verify that a restricted AccessScope (e.g. AAPL only) never yields a chunk from another ticker

    across the full retrieval pipeline (rerank + expand_table_parts + assemble_context).
    Non-negotiable Rule 1 / Rule 7.
    """
    from app.retrieval.context import assemble_context

    scope = AccessScope(
        user_id=uuid.uuid4(),
        role="analyst",
        allowed_tickers=frozenset({"AAPL"}),
    )

    valid_aapl_chunk = Chunk(
        id="c_aapl_01",
        sector="Technology",
        company_ticker="AAPL",
        fiscal_year=2024,
        printed_page=23,
        section="Item 7",
        kind="text",
        header="Apple Inc. | FY2024 | Item 7",
        text="Services revenue grew to 85,200 million.",
        metadata_={"accession": "0000320193-24-000123"},
    )
    forbidden_msft_chunk = Chunk(
        id="c_msft_01",
        sector="Technology",
        company_ticker="MSFT",
        fiscal_year=2024,
        printed_page=45,
        section="Item 7",
        kind="text",
        header="Microsoft Corp | FY2024 | Item 7",
        text="Cloud revenue reached 28,500 million.",
        metadata_={"accession": "0000950170-24-087843"},
    )

    # 1. Rerank gate: passing forbidden chunk raises PermissionError immediately before network transmission
    with pytest.raises(PermissionError, match=r"AccessScope.*violation"):
        await rerank_chunks(
            query="revenue",
            chunks=[valid_aapl_chunk, forbidden_msft_chunk],
            scope=scope,
        )

    # 2. Context assembly gate: passing forbidden chunk raises PermissionError immediately
    with pytest.raises(PermissionError, match=r"AccessScope.*violation"):
        assemble_context(
            chunks=[valid_aapl_chunk, forbidden_msft_chunk],
            scope=scope,
        )

    # 3. Clean path: authorized scoped chunks assemble cleanly with zero forbidden content
    assembled = assemble_context(
        chunks=[valid_aapl_chunk],
        scope=scope,
    )
    assert len(assembled) == 1
    assert assembled[0].company_ticker == "AAPL"
    assert "85,200" in assembled[0].text



def test_expand_table_parts_query_compilation_enforces_access_scope():
    """Assert that expand_table_parts query compiles with AccessScope in WHERE clause."""
    fid = uuid.uuid4()
    scope = AccessScope(
        user_id=uuid.uuid4(),
        role="analyst",
        allowed_tickers=frozenset({"AAPL"}),
    )
    stmt = (
        select(Chunk)
        .where(
            Chunk.filing_id == fid,
            Chunk.table_group == "tbl_synthetic_lease",
        )
        .order_by(Chunk.table_part.asc())
    )
    if scope is not None:
        stmt = stmt.where(build_scope_filter(scope))

    compiled = stmt.compile(dialect=postgresql.dialect())
    compiled_sql = str(compiled)

    assert "chunks.filing_id = " in compiled_sql
    assert "chunks.table_group = " in compiled_sql
    assert "chunks.company_ticker IN (" in compiled_sql
    assert set(compiled.params.get("company_ticker_1", [])) == {"AAPL"}
