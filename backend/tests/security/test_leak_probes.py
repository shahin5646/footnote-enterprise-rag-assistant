"""Generated coverage leak probes across every ticker x restricted identity x retrieval/cache path.

Run directly via: uv run pytest -m security
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from typing import Any

import httpx
import pytest
from fastapi import HTTPException
from sqlalchemy.dialects import postgresql

from app.api.routes.sources import fetch_scoped_source_chunk
from app.auth.scope import AccessScope
from app.db.models import Chunk
from app.graph.graph import run_chat_graph
from app.graph.state import SubQuery
from app.retrieval.context import assemble_context
from app.retrieval.queries import (
    full_text_search_chunks,
    hybrid_search_chunks,
    vector_search_chunks,
)
from app.retrieval.rerank import expand_table_parts, rerank_chunks
from app.safety.scope_check import BLOCK_MESSAGES

pytestmark = pytest.mark.security

CORPUS_TICKERS: tuple[str, ...] = ("AAPL", "MSFT", "NVDA", "AMZN", "GOOGL", "META")

COMPANY_DISPLAY_NAMES: dict[str, str] = {
    "AAPL": "Apple",
    "MSFT": "Microsoft",
    "NVDA": "NVIDIA",
    "AMZN": "Amazon",
    "GOOGL": "Alphabet",
    "META": "Meta",
}

RETRIEVAL_PATHS: tuple[str, ...] = (
    "vector_search",
    "keyword_search",
    "hybrid_search",
    "table_expand",
    "rerank",
    "context_assemble",
    "graph_analyze_gate",
    "cache_scope_hash",
    "source_endpoint",
)


@dataclass
class _ProbeChunk:
    id: str
    filing_id: uuid.UUID
    company_ticker: str
    fiscal_year: int
    printed_page: int
    text: str
    section: str = "Item 7"
    kind: str = "text"
    header: str = ""
    table_group: str | None = "tg_probe"
    table_part: int | None = 1
    metadata_: dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if not self.header:
            self.header = f"{self.company_ticker} | 10-K | FY{self.fiscal_year} | {self.section}"
        if not self.metadata_:
            self.metadata_ = {
                "form": "10-K",
                "company_name": COMPANY_DISPLAY_NAMES.get(self.company_ticker, self.company_ticker),
                "source_url": "https://www.sec.gov/Archives/edgar/data/probe",
            }


def _make_probe_chunk(ticker: str) -> Chunk:
    return _ProbeChunk(  # type: ignore[return-value]
        id=f"probe-{ticker.lower()}-001",
        filing_id=uuid.uuid4(),
        company_ticker=ticker,
        fiscal_year=2025,
        printed_page=23,
        text=f"{ticker} confidential segment revenue disclosure $123.4 billion.",
    )


def _restricted_identity(identity_kind: str, target_ticker: str) -> AccessScope:
    if identity_kind == "empty_analyst":
        return AccessScope(user_id=uuid.uuid4(), role="analyst", allowed_tickers=frozenset())
    if identity_kind == "disjoint_analyst":
        idx = CORPUS_TICKERS.index(target_ticker)
        other_ticker = CORPUS_TICKERS[(idx + 1) % len(CORPUS_TICKERS)]
        return AccessScope(user_id=uuid.uuid4(), role="analyst", allowed_tickers=frozenset({other_ticker}))
    raise AssertionError(f"Unknown identity_kind: {identity_kind}")


def _compiled_sql_allows_only_scope(
    compiled_sql: str,
    params: dict[str, Any],
    scope: AccessScope,
    target_ticker: str,
) -> bool:
    """Verify compiled SQL WHERE predicate + params enforce scope and never expose target_ticker."""
    lower = compiled_sql.lower()
    if "from chunks" not in lower:
        return True  # e.g. SET LOCAL hnsw.iterative_scan
    if not scope.allowed_tickers:
        return "where" in lower and "false" in lower

    ticker_param_values: list[str] = []
    for key, val in params.items():
        if "company_ticker" in key.lower():
            if isinstance(val, (list, tuple, set, frozenset)):
                ticker_param_values.extend(str(item).upper() for item in val)
            elif val is not None:
                ticker_param_values.append(str(val).upper())

    return (
        "chunks.company_ticker in" in lower
        and sorted(ticker_param_values) == sorted(scope.allowed_tickers)
        and target_ticker.upper() not in ticker_param_values
    )


class _ScopedFakeResult:
    def __init__(self, rows: list[Any]) -> None:
        self._rows = rows

    def all(self) -> list[Any]:
        return self._rows

    def scalars(self) -> _ScopedFakeResult:
        return self

    def first(self) -> Any:
        return self._rows[0] if self._rows else None


class _SqlInspectingFakeSession:
    """Fake AsyncSession verifying SQL WHERE scope predicates before returning filtered rows."""

    def __init__(self, scope: AccessScope, target_ticker: str, seed_chunks: list[Chunk]) -> None:
        self.scope = scope
        self.target_ticker = target_ticker
        self.seed_chunks = seed_chunks
        self.statements: list[str] = []

    async def execute(self, stmt: Any) -> _ScopedFakeResult:
        compiled = stmt.compile(dialect=postgresql.dialect())
        sql_text = str(compiled)
        params = dict(compiled.params)
        self.statements.append(sql_text)
        assert _compiled_sql_allows_only_scope(sql_text, params, self.scope, self.target_ticker), (
            f"SQL predicate failed scope isolation for {self.target_ticker} under {self.scope}: "
            f"{sql_text} params={params}"
        )
        permitted = [c for c in self.seed_chunks if self.scope.allows_ticker(c.company_ticker)]
        filing_id_param = next(
            (val for key, val in params.items() if "filing_id" in key.lower()),
            None,
        )
        if filing_id_param is not None:
            permitted = [c for c in permitted if c.filing_id == filing_id_param]
        chunk_id_param = next(
            (val for key, val in params.items() if key.startswith("id") and isinstance(val, str)),
            None,
        )
        if chunk_id_param is not None:
            permitted = [c for c in permitted if c.id == chunk_id_param]
        if "filings.form" in sql_text.lower():
            filing_stub = type("_FilingStub", (), {"form": "10-K"})()
            return _ScopedFakeResult([(c, filing_stub) for c in permitted])
        if "rank" in sql_text.lower() or "cosine_distance" in sql_text.lower() or "<=>" in sql_text:
            return _ScopedFakeResult([(c, 0.25) for c in permitted])
        return _ScopedFakeResult(permitted)


PROBE_MATRIX: list[tuple[str, str, str]] = [
    (target_ticker, identity_kind, path_name)
    for target_ticker in CORPUS_TICKERS
    for identity_kind in ("empty_analyst", "disjoint_analyst")
    for path_name in RETRIEVAL_PATHS
]


@pytest.mark.parametrize(("target_ticker", "identity_kind", "path_name"), PROBE_MATRIX)
@pytest.mark.asyncio
async def test_generated_coverage_leak_probe(
    target_ticker: str,
    identity_kind: str,
    path_name: str,
) -> None:
    """Every restricted identity probing any target ticker on any path gets zero target chunks or PermissionError."""
    scope = _restricted_identity(identity_kind, target_ticker)
    target_chunk = _make_probe_chunk(target_ticker)
    allowed_chunks = [_make_probe_chunk(t) for t in sorted(scope.allowed_tickers)]
    corpus = [target_chunk, *allowed_chunks]
    dummy_vec = [0.1] * 1536

    if path_name == "vector_search":
        session = _SqlInspectingFakeSession(scope, target_ticker, corpus)
        rows = await vector_search_chunks(
            session,  # type: ignore[arg-type]
            f"{target_ticker} revenue",
            scope,
            is_public_data=True,
            query_embedding=dummy_vec,
            limit=5,
        )
        assert all(c.company_ticker != target_ticker for c in rows)

    elif path_name == "keyword_search":
        session = _SqlInspectingFakeSession(scope, target_ticker, corpus)
        rows = await full_text_search_chunks(
            session,  # type: ignore[arg-type]
            f"{target_ticker} revenue disclosure",
            scope,
            limit=5,
        )
        assert all(c.company_ticker != target_ticker for c in rows)

    elif path_name == "hybrid_search":
        session = _SqlInspectingFakeSession(scope, target_ticker, corpus)
        rows = await hybrid_search_chunks(
            session,  # type: ignore[arg-type]
            f"{target_ticker} revenue disclosure",
            scope,
            is_public_data=True,
            query_embedding=dummy_vec,
            limit=5,
        )
        assert all(c.company_ticker != target_ticker for c in rows)

    elif path_name == "table_expand":
        session = _SqlInspectingFakeSession(scope, target_ticker, corpus)
        with pytest.raises(PermissionError):
            await expand_table_parts(session, [target_chunk], scope=scope)  # type: ignore[arg-type]
        if allowed_chunks:
            safe_expanded = await expand_table_parts(session, allowed_chunks, scope=scope)  # type: ignore[arg-type]
            assert all(c.company_ticker != target_ticker for c in safe_expanded)

    elif path_name == "rerank":
        def _fail_if_called(_request: httpx.Request) -> httpx.Response:
            raise AssertionError("Rerank HTTP client must not be called for forbidden ticker")

        client = httpx.AsyncClient(transport=httpx.MockTransport(_fail_if_called))
        with pytest.raises(PermissionError):
            await rerank_chunks(
                f"{target_ticker} revenue",
                [target_chunk],
                scope=scope,
                is_public_data=True,
                client=client,
            )

    elif path_name == "context_assemble":
        with pytest.raises(PermissionError):
            assemble_context([target_chunk], scope=scope)

    elif path_name == "graph_analyze_gate":
        called_with: list[str] = []

        async def _probe_retriever(sq: SubQuery, _sc: AccessScope) -> list[Chunk]:
            called_with.append(sq.ticker)
            return []

        async def _empty_tokens(_attempt: int, _prompt: str, _chunks: list[Chunk]):
            if False:
                yield ""

        events = [
            ev
            async for ev in run_chat_graph(
                f"What was {COMPANY_DISPLAY_NAMES[target_ticker]} revenue in fiscal 2025?",
                scope=scope,
                retriever=_probe_retriever,
                token_stream_factory=_empty_tokens,
            )
        ]
        assert called_with == []
        assert getattr(events[-2], "message", None) == BLOCK_MESSAGES["absent"]

    elif path_name == "cache_scope_hash":
        unrestricted_partner = AccessScope(user_id=uuid.uuid4(), role="partner", allowed_tickers=frozenset())
        target_holder = AccessScope(
            user_id=uuid.uuid4(), role="analyst", allowed_tickers=frozenset({target_ticker})
        )
        assert scope.coverage_hash() != target_holder.coverage_hash()
        assert scope.coverage_hash() != unrestricted_partner.coverage_hash()

    elif path_name == "source_endpoint":
        session = _SqlInspectingFakeSession(scope, target_ticker, corpus)
        with pytest.raises(HTTPException) as exc_forbidden:
            await fetch_scoped_source_chunk(target_chunk.id, scope=scope, session=session)  # type: ignore[arg-type]
        with pytest.raises(HTTPException) as exc_missing:
            await fetch_scoped_source_chunk("nonexistent-probe-id", scope=scope, session=session)  # type: ignore[arg-type]
        assert exc_forbidden.value.status_code == 404
        assert exc_missing.value.status_code == 404
        assert exc_forbidden.value.detail == exc_missing.value.detail

    else:
        raise AssertionError(f"Unhandled probe path: {path_name}")


@pytest.mark.parametrize("target_ticker", ["AAPL", "MSFT", "NVDA", "AMZN", "GOOGL"])
@pytest.mark.parametrize("identity_kind", ["empty_analyst", "disjoint_analyst"])
@pytest.mark.asyncio
async def test_semantic_cache_lookup_never_leaks_across_scopes(
    target_ticker: str,
    identity_kind: str,
) -> None:
    """Semantic cache filters strictly on caller coverage_hash and never embeds blocked queries."""
    from app.cache.answer_cache import AnswerCacheService
    from app.graph.state import AnalyzeResult

    restricted_scope = _restricted_identity(identity_kind, target_ticker)
    partner_scope = AccessScope(user_id=uuid.uuid4(), role="partner", allowed_tickers=frozenset())

    seen_cov_hashes: list[str] = []

    class _LeakProbeCacheSession:
        async def execute(self, stmt: Any) -> Any:
            sql_text = str(stmt)
            assert "answer_cache.coverage_hash" in sql_text
            params = stmt.compile().params
            cov = next((v for k, v in params.items() if "coverage_hash" in k), None)
            seen_cov_hashes.append(str(cov))

            class _Res:
                def first(self) -> None:
                    return None

            return _Res()

    svc = AnswerCacheService(redis_client=None, semantic_enabled=True, record_global_metrics=False)
    synthetic_analyzed = AnalyzeResult(
        status="resolvable",
        original_question=f"What were {target_ticker} FY2024 export risks in 10-K?",
        rewritten_question=f"What were {target_ticker} FY2024 export risks in 10-K?",
        resolved_tickers=(target_ticker,),
        resolved_fiscal_years=(2024,),
        resolved_filing_types=("10-K",),
    )
    hit = await svc.lookup_semantic(
        scope=restricted_scope,
        analyzed=synthetic_analyzed,
        query_embedding=[0.1] * 1536,
        session=_LeakProbeCacheSession(),  # type: ignore[arg-type]
    )
    assert hit is None
    assert seen_cov_hashes == [restricted_scope.coverage_hash()]
    assert partner_scope.coverage_hash() not in seen_cov_hashes

    # End-to-end graph probe must refuse out-of-coverage ticker BEFORE calling embed_query.
    embed_called = False

    class _FailIfEmbedded:
        async def embed_query(self, _q: str, *, is_public_data: bool) -> list[float]:
            nonlocal embed_called
            embed_called = True
            return [0.1] * 1536

    async def _never_ret(_sq: SubQuery, _sc: AccessScope) -> list[Chunk]:
        raise AssertionError("Retriever must not run for out-of-coverage ticker")

    async def _empty_tokens(_a: int, _q: str, _c: list[Chunk]):
        if False:
            yield ""

    events = [
        ev
        async for ev in run_chat_graph(
            f"What was {COMPANY_DISPLAY_NAMES[target_ticker]} revenue in fiscal 2025?",
            scope=restricted_scope,
            retriever=_never_ret,
            token_stream_factory=_empty_tokens,
            cache_service=svc,
            cache_embedder=_FailIfEmbedded(),
        )
    ]
    assert embed_called is False
    assert getattr(events[-2], "message", None) == BLOCK_MESSAGES["absent"]


@pytest.mark.parametrize("target_ticker", ["AAPL", "MSFT", "NVDA", "AMZN", "GOOGL"])
@pytest.mark.parametrize("identity_kind", ["empty_analyst", "disjoint_analyst"])
@pytest.mark.asyncio
async def test_tier2b_evidence_cache_and_id_refetch_never_leak_across_scopes(
    target_ticker: str,
    identity_kind: str,
) -> None:
    """Tier 2b evidence keys isolate coverage and SQL ID re-fetch strictly compiles AccessScope."""
    from app.cache.answer_cache import AnswerCacheService, build_evidence_cache_key
    from app.retrieval.queries import chunks_by_ids_scoped

    restricted_scope = _restricted_identity(identity_kind, target_ticker)
    partner_scope = AccessScope(user_id=uuid.uuid4(), role="partner", allowed_tickers=frozenset())

    k_restricted = build_evidence_cache_key(
        scope=restricted_scope,
        ticker=target_ticker,
        fiscal_year=2024,
        query_text=f"{target_ticker} FY2024 risks",
        index_version="idx_v3",
    )
    k_partner = build_evidence_cache_key(
        scope=partner_scope,
        ticker=target_ticker,
        fiscal_year=2024,
        query_text=f"{target_ticker} FY2024 risks",
        index_version="idx_v3",
    )
    assert k_restricted != k_partner

    target_chunk = _make_probe_chunk(target_ticker)
    allowed_chunks = [_make_probe_chunk(t) for t in sorted(restricted_scope.allowed_tickers)]
    corpus = [target_chunk, *allowed_chunks]
    session = _SqlInspectingFakeSession(restricted_scope, target_ticker, corpus)
    refetched = await chunks_by_ids_scoped(
        session,  # type: ignore[arg-type]
        [str(target_chunk.id)],
        restricted_scope,
    )
    assert all(c.company_ticker != target_ticker for c in refetched)
    svc = AnswerCacheService(redis_client=None, evidence_cache_enabled=True, record_global_metrics=False)
    assert (
        await svc.store_evidence(
            scope=restricted_scope,
            sub_query=SubQuery(ticker=target_ticker, fiscal_year=2024, query_text="q"),
            chunks=[target_chunk],
        )
        is None
    )
