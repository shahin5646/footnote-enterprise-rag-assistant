"""Unit and regression tests for the 2026 retrieval reorder, hybrid RRF, sub-query focus, and Tier 2b cache."""

from __future__ import annotations

import asyncio
import json
import uuid
from collections.abc import AsyncIterator
from types import SimpleNamespace

import pytest

from app.api.schemas import DoneEvent, NoticeEvent, SentenceEvent
from app.auth.scope import AccessScope
from app.cache.answer_cache import (
    AnswerCacheService,
    build_evidence_cache_key,
    get_cache_metrics,
    reset_cache_metrics,
)
from app.core.config import settings
from app.db.models import Chunk
from app.graph.graph import run_chat_graph
from app.graph.nodes.subquery_rewrite import (
    focus_subqueries,
    sanitize_keyword_query,
    should_rewrite_subqueries,
)
from app.graph.state import SubQuery
from app.graph.tools import ALLOWED_GRAPH_TOOLS
from app.retrieval.context import estimate_chunk_tokens
from app.retrieval.rerank import RerankOutcome
from tests.unit.test_m7_cache import _FakeRedisServer


def _make_chunk(
    cid: str,
    ticker: str,
    fy: int,
    page: int,
    text: str,
    *,
    table_group: str | None = None,
    table_part: int | None = None,
    similarity: float = 0.70,
    relevance: float | None = None,
) -> Chunk:
    ch = Chunk(
        id=cid,
        sector="Consumer Cyclical" if ticker == "AMZN" else "Technology",
        company_ticker=ticker,
        fiscal_year=fy,
        printed_page=page,
        section="Item 7",
        kind="table" if table_group else "text",
        table_group=table_group,
        table_part=table_part,
        header=f"{ticker} | 10-K | FY{fy} | Item 7",
        text=text,
        metadata_={
            "form": "10-K",
            "accession": f"0001018724-{fy % 100:02d}-000010",
            "source_url": f"https://www.sec.gov/Archives/edgar/data/{ticker}/{fy}.htm",
        },
    )
    ch.similarity_score = similarity
    ch.relevance_score = relevance
    return ch


async def _tokens(parts: list[str]) -> AsyncIterator[str]:
    for p in parts:
        yield p


@pytest.mark.asyncio
async def test_2026_reorder_prevents_pre_rerank_4000_token_starvation_regression() -> None:
    """Reproduces the 60->11 FY2022 drop bug: rerank must see full per-target pools before 4k budget & expansion."""
    scope = AccessScope(user_id=uuid.uuid4(), role="partner", allowed_tickers=frozenset())
    filler = "Amazon capital investments infrastructure summary line item discussion. " * 26  # ~2,000 chars (~500 tok)

    pools: dict[int, list[Chunk]] = {}
    for fy in (2022, 2023, 2024):
        yr_chunks: list[Chunk] = []
        for idx in range(15):
            if fy == 2022 and idx == 10:
                yr_chunks.append(
                    _make_chunk(
                        "c_fy22_gold_tbl_p1",
                        "AMZN",
                        2022,
                        64,
                        "FY2022 AWS operating income was $22,841 million and purchases of property and equipment were $63,645 million.",
                        table_group="tbl_cf_22",
                        table_part=1,
                        similarity=0.61,
                    )
                )
            else:
                yr_chunks.append(
                    _make_chunk(
                        f"c_{fy}_{idx}",
                        "AMZN",
                        fy,
                        10 + idx,
                        f"FY{fy} filler item {idx}: {filler}",
                        similarity=0.75 - (idx * 0.01),
                    )
                )
        pools[fy] = yr_chunks

    fy22_sibling_p2 = _make_chunk(
        "c_fy22_gold_tbl_p2",
        "AMZN",
        2022,
        64,
        "FY2022 capital expenditures net of proceeds were $58,321 million.",
        table_group="tbl_cf_22",
        table_part=2,
        similarity=0.50,
    )

    rerank_input_counts: list[int] = []
    expanded_input_ids: list[str] = []

    async def _retriever(sq: SubQuery, _sc: AccessScope) -> list[Chunk]:
        return list(pools[sq.fiscal_year or 2024])

    async def _reranker(query: str, chunks: list[Chunk], _sc: AccessScope) -> RerankOutcome:
        rerank_input_counts.append(len(chunks))
        kept: list[Chunk] = []
        for idx, ch in enumerate(chunks):
            # In FY2022, only index 10 clears 0.40 threshold (indices 0..9 would have filled the old 4k pre-rerank window!)
            if ch.id == "c_fy22_gold_tbl_p1":
                ch.relevance_score = 0.88
                ch.similarity_score = 0.88
                kept.append(ch)
            elif ch.fiscal_year in (2023, 2024) and idx in (0, 1):
                ch.relevance_score = 0.85 - (idx * 0.05)
                ch.similarity_score = ch.relevance_score
                kept.append(ch)
        kept.sort(key=lambda c: float(c.relevance_score or 0.0), reverse=True)
        return RerankOutcome(chunks=kept, latency_ms=2.0, metadata={})

    async def _table_expander(chunks: list[Chunk], _sc: AccessScope) -> list[Chunk]:
        expanded_input_ids.extend(ch.id for ch in chunks)
        out: list[Chunk] = []
        for ch in chunks:
            out.append(ch)
            if ch.id == "c_fy22_gold_tbl_p1":
                out.append(fy22_sibling_p2)
        return out

    captured_final: list[Chunk] = []
    events = [
        ev
        async for ev in run_chat_graph(
            "Compare Amazon capital expenditures and AWS operating income in FY2022, FY2023, and FY2024.",
            scope=scope,
            retriever=_retriever,
            reranker=_reranker,
            table_expander=_table_expander,
            token_stream_factory=lambda _a, _q, _c: _tokens(
                ["FY2022 AWS operating income was $22,841 million and purchases of property and equipment were $63,645 million [P1]."]
            ),
            on_final_chunks=lambda chs: captured_final.__setitem__(slice(None), list(chs)),
            token_budget=4000,
        )
    ]

    # All 15 chunks per year reached Cohere Rerank (no 4,000-token starvation before rerank).
    assert rerank_input_counts == [15, 15, 15]
    # Table expansion ran strictly AFTER rerank/balance on only the 5 winning chunks, not all 45 raw candidates.
    assert set(expanded_input_ids) == {"c_fy22_gold_tbl_p1", "c_2023_0", "c_2023_1", "c_2024_0", "c_2024_1"}
    # FY2022 survived AND pulled sibling table part 2 contiguously after part 1.
    final_ids = [ch.id for ch in captured_final]
    assert "c_fy22_gold_tbl_p1" in final_ids
    assert "c_fy22_gold_tbl_p2" in final_ids
    assert final_ids.index("c_fy22_gold_tbl_p1") < final_ids.index("c_fy22_gold_tbl_p2")
    assert sum(estimate_chunk_tokens(c) for c in captured_final) <= 4000
    assert not any(isinstance(e, NoticeEvent) and e.kind == "missing_evidence" for e in events)
    assert any(isinstance(e, SentenceEvent) for e in events)
    assert isinstance(events[-1], DoneEvent)


@pytest.mark.asyncio
async def test_subquery_rewriter_conditional_and_safe_preserves_scope(monkeypatch: pytest.MonkeyPatch) -> None:
    """Conditional rewriter runs only on verbose/multi-target queries and never adds unauthorized tickers."""
    import app.graph.nodes.subquery_rewrite as sr_mod

    assert "subquery_rewrite" in ALLOWED_GRAPH_TOOLS
    monkeypatch.setattr(settings, "SUBQUERY_REWRITE_ENABLED", True)
    monkeypatch.setattr(settings, "SUBQUERY_REWRITE_MIN_CHARS", 120)

    short_sq = [SubQuery(ticker="AAPL", fiscal_year=2025, query_text="Apple iPhone FY2025 sales?")]
    assert should_rewrite_subqueries("Apple iPhone FY2025 sales?", short_sq) is False

    multi_sq = [
        SubQuery(ticker="AMZN", fiscal_year=2022, query_text="verbose query"),
        SubQuery(ticker="AMZN", fiscal_year=2024, query_text="verbose query"),
    ]
    assert should_rewrite_subqueries("Compare AMZN CapEx across FY2022 and FY2024.", multi_sq) is True

    # Sanitize dangling quotes safely for websearch_to_tsquery
    assert sanitize_keyword_query('AWS OR "operating income', "fallback") == "AWS OR operating income"

    fake_json = json.dumps(
        {
            "targets": [
                {
                    "ticker": "AMZN",
                    "fiscal_year": 2022,
                    "semantic_query": "Amazon FY2022 AWS operating income and capital expenditures",
                    "keyword_query": '"AWS" OR "operating income" OR "capital expenditures"',
                },
                {
                    "ticker": "META",  # injected unauthorized company -> must be ignored!
                    "fiscal_year": 2024,
                    "semantic_query": "Meta revenue",
                    "keyword_query": "Meta",
                },
            ]
        }
    )
    called_egress: list[bool] = []

    async def _fake_invoke(_model: str, _msgs: list[object], **kwargs: object) -> SimpleNamespace:
        called_egress.append(bool(kwargs.get("is_public_data")))
        return SimpleNamespace(
            content=fake_json,
            usage_metadata={"input_tokens": 90, "output_tokens": 45, "total_tokens": 135},
        )

    monkeypatch.setattr(sr_mod, "invoke_chat_with_retry", _fake_invoke)
    usages: list[dict[str, object]] = []
    focused = await focus_subqueries(
        "Based on Amazon FY2022 and FY2024 annual reports, compare AWS operating income and CapEx.",
        multi_sq,
        is_public_data=True,
        on_usage=usages.append,
    )
    assert called_egress == [True]
    assert len(focused) == 2
    assert [sq.ticker for sq in focused] == ["AMZN", "AMZN"]
    assert focused[0].query_text == "Amazon FY2022 AWS operating income and capital expenditures"
    assert focused[0].cache_key_query == "verbose query"
    assert focused[0].keyword_query == '"AWS" OR "operating income" OR "capital expenditures"'
    # Unmatched target FY2024 kept deterministic fallback keyword_query safely
    assert focused[1].fiscal_year == 2024
    assert focused[1].keyword_query
    assert usages and usages[0]["total_tokens"] == 135


@pytest.mark.asyncio
async def test_build_production_retriever_uses_hybrid_rrf_without_pre_rerank_table_expand(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """build_production_retriever runs Vector + FTS + RRF without eager expand_table_parts by default."""
    from app.api.routes import chat as chat_routes

    scope = AccessScope(user_id=uuid.uuid4(), role="analyst", allowed_tickers=frozenset({"AMZN"}))
    c_vec_only = _make_chunk("c1", "AMZN", 2022, 20, "Vector hit only")
    c_both = _make_chunk("c2", "AMZN", 2022, 64, "AWS operating income and CapEx table")
    c_kw_only = _make_chunk("c3", "AMZN", 2022, 65, "Purchases of property and equipment")

    seen_kw_queries: list[str] = []
    expand_calls = 0

    async def _vec(*_a: object, **_kw: object) -> list[Chunk]:
        return [c_vec_only, c_both]

    async def _fts(_session: object, query: str, *_a: object, **_kw: object) -> list[Chunk]:
        seen_kw_queries.append(query)
        return [c_both, c_kw_only]

    async def _exp(*_a: object, **_kw: object) -> list[Chunk]:
        nonlocal expand_calls
        expand_calls += 1
        return []

    monkeypatch.setattr(chat_routes, "vector_search_chunks", _vec)
    monkeypatch.setattr(chat_routes, "full_text_search_chunks", _fts)
    monkeypatch.setattr(chat_routes, "expand_table_parts", _exp)

    retriever = chat_routes.build_production_retriever(
        object(),  # type: ignore[arg-type]
        question="Long narrative query",
        embedder=object(),  # type: ignore[arg-type]
    )
    out = await retriever(
        SubQuery(ticker="AMZN", fiscal_year=2022, query_text="Amazon FY2022 AWS CapEx", keyword_query='"AWS" OR "CapEx"'),
        scope,
    )
    assert expand_calls == 0
    assert seen_kw_queries == ['"AWS" OR "CapEx"']
    # RRF promotes c_both to #1 because it ranked in both vector (#2) and keyword (#1)
    assert [c.id for c in out] == ["c2", "c1", "c3"]


@pytest.mark.asyncio
async def test_tier2b_evidence_cache_hit_miss_scope_withdrawal_invalidation_and_bypass(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Tier 2b caches chunk IDs+scores only, enforces AccessScope via SQL re-fetch, purges on withdrawal/invalidation, and honors bypass."""
    monkeypatch.setattr(settings, "TIER2B_EVIDENCE_CACHE_ENABLED", True)
    reset_cache_metrics()

    fake_redis = _FakeRedisServer()
    redis_client = await fake_redis.start()
    try:
        cache_svc = AnswerCacheService(
            redis_client=redis_client,
            semantic_enabled=False,
            evidence_cache_enabled=True,
            record_global_metrics=True,
        )
        partner = AccessScope(user_id=uuid.uuid4(), role="partner", allowed_tickers=frozenset())
        amzn_analyst = AccessScope(user_id=uuid.uuid4(), role="analyst", allowed_tickers=frozenset({"AMZN"}))
        aapl_analyst = AccessScope(user_id=uuid.uuid4(), role="analyst", allowed_tickers=frozenset({"AAPL"}))

        # Coverage isolation in evidence key
        k_partner = build_evidence_cache_key(
            scope=partner, ticker="AMZN", fiscal_year=2022, query_text="q", index_version="idx_v3"
        )
        k_amzn = build_evidence_cache_key(
            scope=amzn_analyst, ticker="AMZN", fiscal_year=2022, query_text="q", index_version="idx_v3"
        )
        k_aapl = build_evidence_cache_key(
            scope=aapl_analyst, ticker="AMZN", fiscal_year=2022, query_text="q", index_version="idx_v3"
        )
        assert len({k_partner, k_amzn, k_aapl}) == 3

        chunk_live = _make_chunk(
            "c_amzn_22_gold",
            "AMZN",
            2022,
            64,
            "SECRET_TEXT_SHOULD_NOT_BE_IN_REDIS AWS operating income $22,841 million.",
        )

        retrieve_calls = 0
        rerank_calls = 0
        rewrite_calls = 0
        sql_refetch_active = True

        async def _rewriter(_q: str, sqs: list[SubQuery]) -> list[SubQuery]:
            nonlocal rewrite_calls
            rewrite_calls += 1
            return [
                SubQuery(
                    ticker=sq.ticker,
                    fiscal_year=sq.fiscal_year,
                    query_text=f"rewritten_{rewrite_calls} {sq.query_text}",
                    keyword_query="AWS",
                    cache_key_query=sq.query_text,
                )
                for sq in sqs
            ]

        async def _ret(_sq: SubQuery, _sc: AccessScope) -> list[Chunk]:
            nonlocal retrieve_calls
            retrieve_calls += 1
            return [chunk_live]

        async def _rerank(_q: str, chunks: list[Chunk], _sc: AccessScope) -> RerankOutcome:
            nonlocal rerank_calls
            rerank_calls += 1
            for ch in chunks:
                ch.relevance_score = 0.91
                ch.similarity_score = 0.91
            return RerankOutcome(chunks=chunks, latency_ms=1.0, metadata={}, fallback_used=False)

        async def _ev_loader(cids: list[str], sc: AccessScope, fy: int | None) -> list[Chunk]:
            assert sc.allows_ticker("AMZN")
            assert fy == 2022
            if not sql_refetch_active:
                return []  # Simulates withdrawn/unready filing!
            return [
                _make_chunk(
                    cid,
                    "AMZN",
                    2022,
                    64,
                    "AWS operating income was $22,841 million in FY2022.",
                )
                for cid in cids
            ]

        q_text = "What was AWS operating income in AMZN FY2022 10-K?"
        # 1. Cold run: retrieves & reranks, writes ONLY chunk IDs + scores into Redis (no text)
        ev1 = [
            e
            async for e in run_chat_graph(
                q_text,
                scope=amzn_analyst,
                retriever=_ret,
                reranker=_rerank,
                subquery_rewriter=_rewriter,
                cache_service=cache_svc,
                evidence_loader=_ev_loader,
                token_stream_factory=lambda _a, _q, _c: _tokens(
                    ["AWS operating income was $22,841 million in FY2022 [P1]."]
                ),
            )
        ]
        assert any(isinstance(e, SentenceEvent) for e in ev1)
        assert retrieve_calls == 1 and rerank_calls == 1 and rewrite_calls == 1
        assert cache_svc.stats.evidence_misses == 1
        evid_keys = [k for k in fake_redis.kv if k.startswith("fn:evid:v1:")]
        assert len(evid_keys) == 1
        assert "SECRET_TEXT_SHOULD_NOT_BE_IN_REDIS" not in fake_redis.kv[evid_keys[0]]

        # 2. Simulate Tier 1 miss (new exact entry flushed/expired or bypass Tier 1 only via direct Tier 2b test)
        # Delete only fn:cache:v1:* while keeping fn:evid:v1:* to isolate Tier 2b hit behavior
        for k in [k for k in list(fake_redis.kv) if k.startswith("fn:cache:v1:")]:
            fake_redis.kv.pop(k, None)

        ev2 = [
            e
            async for e in run_chat_graph(
                q_text,
                scope=amzn_analyst,
                retriever=_ret,
                reranker=_rerank,
                subquery_rewriter=_rewriter,
                cache_service=cache_svc,
                evidence_loader=_ev_loader,
                token_stream_factory=lambda _a, _q, _c: _tokens(
                    ["AWS operating income was $22,841 million in FY2022 [P1]."]
                ),
            )
        ]
        assert any(isinstance(e, SentenceEvent) for e in ev2)
        # Tier 2b hit skips retriever, reranker, AND LLM subquery_rewriter!
        assert retrieve_calls == 1 and rerank_calls == 1 and rewrite_calls == 1
        assert cache_svc.stats.evidence_hits == 1
        assert get_cache_metrics().evidence_hits == 1

        # 3. Eval bypass skips Tier 2b cleanly
        await asyncio.gather(
            cache_svc.lookup_evidence(
                scope=amzn_analyst,
                sub_query=SubQuery(ticker="AMZN", fiscal_year=2022, query_text=q_text),
                bypass_cache=True,
            )
        )
        _ = [
            e
            async for e in run_chat_graph(
                q_text,
                scope=amzn_analyst,
                retriever=_ret,
                reranker=_rerank,
                cache_service=cache_svc,
                evidence_loader=_ev_loader,
                bypass_cache=True,
                token_stream_factory=lambda _a, _q, _c: _tokens(
                    ["AWS operating income was $22,841 million in FY2022 [P1]."]
                ),
            )
        ]
        assert retrieve_calls == 2 and rerank_calls == 2

        # 4. Withdrawn filing: SQL re-fetch returns empty -> forces live scoped re-run cleanly
        for k in [k for k in list(fake_redis.kv) if k.startswith("fn:cache:v1:")]:
            fake_redis.kv.pop(k, None)
        sql_refetch_active = False
        _ = [
            e
            async for e in run_chat_graph(
                q_text,
                scope=amzn_analyst,
                retriever=_ret,
                reranker=_rerank,
                cache_service=cache_svc,
                evidence_loader=_ev_loader,
                token_stream_factory=lambda _a, _q, _c: _tokens(
                    ["AWS operating income was $22,841 million in FY2022 [P1]."]
                ),
            )
        ]
        assert retrieve_calls == 3 and rerank_calls == 3

        # 5. Ticker invalidation cleans fn:evid:v1:* registered in fn:cache:tkr:AMZN
        await cache_svc.invalidate_tickers(["AMZN"])
        assert not any(k.startswith("fn:evid:v1:") for k in fake_redis.kv)
    finally:
        await fake_redis.stop()


@pytest.mark.asyncio
async def test_request_cached_embedder_and_parallel_factory_retrieval(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """_RequestCachedEmbedder avoids redundant OpenAI calls and factory retriever overlaps vector/FTS."""
    from app.api.routes import chat as chat_routes

    calls = 0

    class _SlowEmbedder:
        async def embed_query(self, query: str, *, is_public_data: bool) -> list[float]:
            nonlocal calls
            assert is_public_data is True
            calls += 1
            await asyncio.sleep(0.02)
            return [0.25] * 1536

    cached = chat_routes._RequestCachedEmbedder(_SlowEmbedder())
    v1, v2 = await asyncio.gather(
        cached.embed_query("  NVIDIA FY2024 export risks  ", is_public_data=True),
        cached.embed_query("NVIDIA   FY2024 export risks", is_public_data=True),
    )
    v3 = await cached.embed_query("NVIDIA FY2024 export risks", is_public_data=True)
    assert calls == 1
    assert v1 == v2 == v3
    assert cached.peek("NVIDIA FY2024 export risks") == v1

    active_sessions = 0
    max_concurrent_sessions = 0

    class _FactoryCtx:
        async def __aenter__(self) -> object:
            nonlocal active_sessions, max_concurrent_sessions
            active_sessions += 1
            max_concurrent_sessions = max(max_concurrent_sessions, active_sessions)
            return object()

        async def __aexit__(self, *_args: object) -> None:
            nonlocal active_sessions
            active_sessions -= 1

    async def _vec(_s: object, _q: str, _sc: AccessScope, **_kw: object) -> list[Chunk]:
        await asyncio.sleep(0.03)
        return [_make_chunk("cv1", "NVDA", 2024, 27, "Vector passage")]

    async def _fts(_s: object, _q: str, _sc: AccessScope, **_kw: object) -> list[Chunk]:
        await asyncio.sleep(0.03)
        return [_make_chunk("cf1", "NVDA", 2024, 10, "Keyword passage")]

    monkeypatch.setattr(chat_routes, "vector_search_chunks", _vec)
    monkeypatch.setattr(chat_routes, "full_text_search_chunks", _fts)

    retriever = chat_routes.build_production_retriever(
        None,
        question="NVIDIA FY2024 export risks",
        embedder=cached,
        read_session_factory=lambda: _FactoryCtx(),  # type: ignore[arg-type,return-value]
    )
    scope = AccessScope(user_id=uuid.uuid4(), role="analyst", allowed_tickers=frozenset({"NVDA"}))
    out = await retriever(
        SubQuery(ticker="NVDA", fiscal_year=2024, query_text="NVIDIA FY2024 export risks"),
        scope,
    )
    assert max_concurrent_sessions == 2
    assert {c.id for c in out} == {"cv1", "cf1"}


@pytest.mark.asyncio
async def test_retrieval_and_source_queries_defer_heavy_embedding_and_tsv_columns() -> None:
    """Retrieval, Tier 2b hydration, table expansion, and source lookup never fetch embedding or tsv."""
    import re
    from unittest.mock import MagicMock

    from fastapi import HTTPException
    from sqlalchemy.dialects import postgresql

    from app.api.routes.sources import fetch_scoped_source_chunk
    from app.retrieval.queries import (
        chunks_by_ids_scoped,
        full_text_search_chunks,
        search_chunks,
    )
    from app.retrieval.rerank import expand_table_parts

    captured_stmts: list[object] = []

    class _RecordingSession:
        async def execute(self, stmt: object) -> MagicMock:
            captured_stmts.append(stmt)
            res = MagicMock()
            res.all.return_value = []
            res.first.return_value = None
            res.scalars.return_value.all.return_value = []
            return res

    session = _RecordingSession()
    scope = AccessScope(user_id=uuid.uuid4(), role="analyst", allowed_tickers=frozenset({"AAPL"}))

    await search_chunks(session, "revenue", scope, query_embedding=[0.0] * 1536, fiscal_year=2025)  # type: ignore[arg-type]
    await full_text_search_chunks(session, "revenue", scope, fiscal_year=2025)  # type: ignore[arg-type]
    await chunks_by_ids_scoped(session, ["c1"], scope, fiscal_year=2025)  # type: ignore[arg-type]

    tbl_chunk = _make_chunk("c1", "AAPL", 2025, 23, "Table row", table_group="tg1", table_part=1)
    tbl_chunk.filing_id = uuid.uuid4()
    await expand_table_parts(session, [tbl_chunk], scope=scope)  # type: ignore[arg-type]

    with pytest.raises(HTTPException):
        await fetch_scoped_source_chunk("c1", scope=scope, session=session)  # type: ignore[arg-type]

    select_stmts = [
        str(s.compile(dialect=postgresql.dialect()))  # type: ignore[attr-defined]
        for s in captured_stmts
        if not str(s).lstrip().upper().startswith("SET LOCAL")
    ]
    assert len(select_stmts) == 5
    for sql in select_stmts:
        projection = re.split(r"\bFROM\b", sql, maxsplit=1)[0]
        stripped = projection.replace("ts_rank_cd(chunks.tsv,", "ts_rank_cd(")
        assert not re.search(r"\bchunks\.embedding\b(?!\s*<=>)", stripped)
        assert "chunks.tsv" not in stripped
        assert "chunks.text" in projection
