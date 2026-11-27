"""Offline tests for M6 Step 1: SQL ticker narrowing, year-range fixes, and forced cap trips."""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator
from typing import Any
from unittest.mock import AsyncMock

import pytest

from app.api.routes import chat as chat_routes
from app.api.schemas import (
    DoneEvent,
    IdkEvent,
    NoticeEvent,
    SentenceEvent,
    StatusEvent,
    StreamEvent,
)
from app.auth.scope import AccessScope, narrow_scope_for_subquery
from app.db.models import Chunk
from app.graph.graph import run_chat_graph
from app.graph.nodes.analyze import analyze_question
from app.graph.state import SubQuery
from app.grounding.stream_validator import ClaimSupportResult
from app.retrieval.rerank import RerankOutcome


def _make_chunk(
    ticker: str,
    fiscal_year: int,
    printed_page: int,
    text: str,
) -> Chunk:
    return Chunk(
        id=f"{ticker.lower()}_{fiscal_year}_p{printed_page}_{uuid.uuid4().hex[:6]}",
        sector="Information Technology",
        filing_id=uuid.uuid4(),
        company_ticker=ticker,
        fiscal_year=fiscal_year,
        printed_page=printed_page,
        section="Item 7",
        kind="text",
        header=f"{ticker} FY{fiscal_year}",
        text=text,
        metadata_={
            "company_ticker": ticker,
            "form": "10-K",
            "fiscal_year": fiscal_year,
            "printed_page": printed_page,
            "source_url": f"https://www.sec.gov/{ticker.lower()}_{fiscal_year}",
        },
    )


@pytest.mark.security
def test_narrow_to_tickers_enforces_strict_subset_invariant() -> None:
    partner_scope = AccessScope(
        user_id=uuid.uuid4(),
        role="partner",
        allowed_tickers=frozenset(),
    )
    narrowed_partner = narrow_scope_for_subquery(partner_scope, "msft")
    assert narrowed_partner.is_unrestricted is False
    assert narrowed_partner.role == "analyst"
    assert narrowed_partner.allowed_tickers == frozenset({"MSFT"})

    analyst_scope = AccessScope(
        user_id=uuid.uuid4(),
        role="analyst",
        allowed_tickers=frozenset({"AAPL", "NVDA"}),
    )
    narrowed_analyst = analyst_scope.narrow_to_tickers(["aapl"])
    assert narrowed_analyst.allowed_tickers == frozenset({"AAPL"})
    assert narrowed_analyst.is_unrestricted is False

    # Never allow widening beyond existing coverage or narrowing to empty set.
    with pytest.raises(PermissionError):
        narrow_scope_for_subquery(analyst_scope, "MSFT")
    with pytest.raises(PermissionError):
        analyst_scope.narrow_to_tickers(["AAPL", "MSFT"])
    with pytest.raises(PermissionError):
        analyst_scope.narrow_to_tickers([])
    with pytest.raises(PermissionError):
        narrow_scope_for_subquery(analyst_scope, "")


@pytest.mark.security
@pytest.mark.asyncio
async def test_sql_narrowing_never_widens_and_disallowed_ticker_leaks_nothing() -> None:
    aapl_only_scope = AccessScope(
        user_id=uuid.uuid4(),
        role="analyst",
        allowed_tickers=frozenset({"AAPL"}),
    )
    seen_calls: list[tuple[str, frozenset[str], bool]] = []
    aapl_chunk = _make_chunk("AAPL", 2024, 23, "Apple FY2024 total net sales were $391,035 million.")

    async def _retriever(sq: SubQuery, sc: AccessScope) -> list[Chunk]:
        seen_calls.append((sq.ticker, sc.allowed_tickers, sc.is_unrestricted))
        if sq.ticker == "AAPL":
            return [aapl_chunk]
        raise AssertionError(f"Disallowed ticker {sq.ticker} should never reach retriever")

    async def _tokens(_attempt: int, _q: str, _chunks: list[Chunk]) -> AsyncIterator[str]:
        yield "Apple FY2024 total net sales were $391,035 million [P1]."

    # Case 1: Mixed allowed + disallowed tickers in one prompt must leak ZERO MSFT hints.
    events_mixed: list[StreamEvent] = [
        ev
        async for ev in run_chat_graph(
            "Compare Apple and Microsoft FY2024 total revenue.",
            scope=aapl_only_scope,
            retriever=_retriever,
            token_stream_factory=_tokens,
            claim_verifier=None,
        )
    ]
    assert seen_calls == [("AAPL", frozenset({"AAPL"}), False)]
    notices = [ev for ev in events_mixed if isinstance(ev, NoticeEvent)]
    assert not any(n.kind == "missing_evidence" for n in notices)
    serialized_all = " ".join(ev.model_dump_json() for ev in events_mixed)
    assert "MSFT" not in serialized_all
    assert "Microsoft" not in serialized_all

    # Case 2: Pure disallowed ticker must return absent without calling retriever.
    seen_calls.clear()
    events_blocked = [
        ev
        async for ev in run_chat_graph(
            "What was Microsoft's FY2024 total revenue?",
            scope=aapl_only_scope,
            retriever=_retriever,
            token_stream_factory=_tokens,
            claim_verifier=None,
        )
    ]
    assert seen_calls == []
    assert any(isinstance(ev, IdkEvent) for ev in events_blocked)
    serialized_blocked = " ".join(ev.model_dump_json() for ev in events_blocked)
    assert "MSFT" not in serialized_blocked
    assert "Microsoft" not in serialized_blocked


@pytest.mark.security
@pytest.mark.asyncio
async def test_override_plan_with_disallowed_ticker_raises_permission_error() -> None:
    aapl_only_scope = AccessScope(
        user_id=uuid.uuid4(),
        role="analyst",
        allowed_tickers=frozenset({"AAPL"}),
    )
    called = False

    async def _retriever(_sq: SubQuery, _sc: AccessScope) -> list[Chunk]:
        nonlocal called
        called = True
        return []

    async def _tokens(_attempt: int, _q: str, _chunks: list[Chunk]) -> AsyncIterator[str]:
        yield "Should not execute."

    with pytest.raises(PermissionError):
        async for _ in run_chat_graph(
            "What was Apple revenue in 2024?",
            scope=aapl_only_scope,
            retriever=_retriever,
            token_stream_factory=_tokens,
            override_plan=[SubQuery(ticker="MSFT", fiscal_year=2024, query_text="revenue")],
        ):
            pass
    assert called is False


@pytest.mark.security
@pytest.mark.asyncio
async def test_multicompany_partner_passes_distinct_single_ticker_scopes() -> None:
    partner_scope = AccessScope(
        user_id=uuid.uuid4(),
        role="partner",
        allowed_tickers=frozenset(),
    )
    seen_scopes: dict[str, AccessScope] = {}
    aapl_chunk = _make_chunk("AAPL", 2024, 21, "Apple FY2024 net sales were $391,035 million.")
    msft_chunk = _make_chunk("MSFT", 2024, 30, "Microsoft FY2024 revenue was $245,122 million.")

    async def _retriever(sq: SubQuery, sc: AccessScope) -> list[Chunk]:
        seen_scopes[sq.ticker] = sc
        return [aapl_chunk] if sq.ticker == "AAPL" else [msft_chunk]

    async def _tokens(_attempt: int, _q: str, _chunks: list[Chunk]) -> AsyncIterator[str]:
        yield "Apple net sales were $391,035 million [P1]."
        yield " Microsoft revenue was $245,122 million [P2]."

    events = [
        ev
        async for ev in run_chat_graph(
            "Compare Apple and Microsoft revenue in 2024.",
            scope=partner_scope,
            retriever=_retriever,
            token_stream_factory=_tokens,
        )
    ]
    assert set(seen_scopes) == {"AAPL", "MSFT"}
    assert seen_scopes["AAPL"].allowed_tickers == frozenset({"AAPL"})
    assert seen_scopes["AAPL"].is_unrestricted is False
    assert seen_scopes["MSFT"].allowed_tickers == frozenset({"MSFT"})
    assert seen_scopes["MSFT"].is_unrestricted is False
    assert any(isinstance(ev, DoneEvent) and ev.mode == "normal" for ev in events)


@pytest.mark.security
@pytest.mark.asyncio
async def test_chat_route_retriever_passes_narrowed_scope_to_vector_search(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    partner_scope = AccessScope(user_id=uuid.uuid4(), role="partner", allowed_tickers=frozenset())
    captured_vector_scopes: list[AccessScope] = []
    captured_expand_scopes: list[AccessScope] = []
    aapl_chunk = _make_chunk("AAPL", 2024, 21, "Apple FY2024 total net sales were $391,035 million.")
    nvda_chunk = _make_chunk("NVDA", 2024, 52, "NVIDIA FY2024 total revenue was $60,922 million.")

    async def _fake_vector_search(
        _session: Any,
        _query: str,
        scope: AccessScope,
        **_kwargs: Any,
    ) -> list[Chunk]:
        captured_vector_scopes.append(scope)
        if scope.allowed_tickers == frozenset({"AAPL"}):
            return [aapl_chunk]
        if scope.allowed_tickers == frozenset({"NVDA"}):
            return [nvda_chunk]
        raise AssertionError(f"Expected single-ticker narrowed SQL scope, got {scope}")

    async def _fake_expand(
        _session: Any,
        chunks: list[Chunk],
        *,
        scope: AccessScope,
    ) -> list[Chunk]:
        captured_expand_scopes.append(scope)
        return chunks

    async def _fake_stream(*_args: Any, **_kwargs: Any) -> AsyncIterator[str]:
        yield "Apple FY2024 net sales were $391,035 million [P1]."

    async def _fake_rerank(_q: str, chunks: list[Chunk], _scope: AccessScope, **_kwargs: Any) -> RerankOutcome:
        return RerankOutcome(chunks=chunks, fallback_used=False, latency_ms=1.0, metadata={})

    class _FakeExecResult:
        def all(self) -> list[tuple[str, int]]:
            return [("AAPL", 2025), ("NVDA", 2025)]

    class _FakeSession:
        async def execute(self, _stmt: Any) -> _FakeExecResult:
            return _FakeExecResult()

    monkeypatch.setattr(chat_routes, "GuardedOpenAIEmbeddings", lambda: object())
    monkeypatch.setattr(chat_routes, "vector_search_chunks", _fake_vector_search)
    monkeypatch.setattr(chat_routes, "full_text_search_chunks", AsyncMock(return_value=[]))
    monkeypatch.setattr(chat_routes, "expand_table_parts", _fake_expand)
    monkeypatch.setattr(chat_routes, "stream_grounded_tokens", _fake_stream)
    monkeypatch.setattr(chat_routes, "rerank_chunks_with_fallback", _fake_rerank)
    monkeypatch.setattr(
        chat_routes,
        "verify_claim_support",
        AsyncMock(return_value=ClaimSupportResult(supported=True, reason="mock", claim_check_ms=1.0)),
    )

    events = [
        ev
        async for ev in chat_routes._default_graph_runner(
            "Compare Apple and NVIDIA FY2024 revenue.",
            partner_scope,
            [],
            _FakeSession(),  # type: ignore[arg-type]
        )
    ]
    assert {sc.allowed_tickers for sc in captured_vector_scopes} == {
        frozenset({"AAPL"}),
        frozenset({"NVDA"}),
    }
    assert all(not sc.is_unrestricted for sc in captured_vector_scopes)
    assert {sc.allowed_tickers for sc in captured_expand_scopes} == {
        frozenset({"AAPL"}),
        frozenset({"NVDA"}),
    }
    assert any(isinstance(ev, DoneEvent) for ev in events)


def test_analyze_year_range_extraction_edge_cases() -> None:
    partner = AccessScope(user_id=uuid.uuid4(), role="partner", allowed_tickers=frozenset())

    res_from_to = analyze_question(
        "Compare Apple total net sales from 2021 to 2025.",
        scope=partner,
    )
    assert res_from_to.resolved_fiscal_years == (2021, 2022, 2023, 2024, 2025)

    res_fy_to = analyze_question(
        "How did Microsoft revenue change FY2021 to FY2025?",
        scope=partner,
    )
    assert res_fy_to.resolved_fiscal_years == (2021, 2022, 2023, 2024, 2025)

    res_between = analyze_question(
        "How did NVIDIA net income change between 2021 and 2025?",
        scope=partner,
    )
    assert res_between.resolved_fiscal_years == (2021, 2022, 2023, 2024, 2025)

    res_between_fy = analyze_question(
        "Track Alphabet revenue between FY2022 and FY2024.",
        scope=partner,
    )
    assert res_between_fy.resolved_fiscal_years == (2022, 2023, 2024)

    # Discrete years connected with "and" WITHOUT "between" must NOT expand intermediate years.
    res_discrete = analyze_question(
        "Compare Apple net sales in 2021 and 2025.",
        scope=partner,
    )
    assert res_discrete.resolved_fiscal_years == (2021, 2025)

    # Reverse or over-cap ranges must never invent intermediate bogus years.
    res_reverse = analyze_question(
        "Compare Apple revenue from 2025 to 2021.",
        scope=partner,
    )
    assert res_reverse.resolved_fiscal_years == (2025, 2021)

    res_over_cap = analyze_question(
        "Track Apple net sales from 2005 to 2025.",
        scope=partner,
    )
    assert res_over_cap.resolved_fiscal_years == (2005, 2025)


@pytest.mark.asyncio
async def test_forced_time_limit_in_merge_marks_answer_incomplete() -> None:
    partner = AccessScope(user_id=uuid.uuid4(), role="partner", allowed_tickers=frozenset())
    chunk = _make_chunk("AAPL", 2025, 23, "Apple FY2025 iPhone net sales were $209,586 million.")

    ticks = iter([10.0, 10.1, 12.0, 12.5])

    def _clock() -> float:
        return next(ticks, 13.0)

    async def _retriever(_sq: SubQuery, _sc: AccessScope) -> list[Chunk]:
        return [chunk]

    async def _tokens(_attempt: int, _q: str, _chunks: list[Chunk]) -> AsyncIterator[str]:
        yield "Apple FY2025 iPhone net sales were $209,586 million [P1]."

    events = [
        ev
        async for ev in run_chat_graph(
            "Compare Apple revenue in 2024 and 2025.",
            scope=partner,
            retriever=_retriever,
            token_stream_factory=_tokens,
            max_seconds=0.5,
            time_fn=_clock,
        )
    ]
    notices = [ev for ev in events if isinstance(ev, NoticeEvent)]
    done_events = [ev for ev in events if isinstance(ev, DoneEvent)]
    assert any(n.kind == "degraded" and "time limit" in n.message.lower() for n in notices)
    assert len(done_events) == 1
    assert done_events[0].mode == "fallback"


@pytest.mark.asyncio
async def test_forced_time_limit_mid_generation_marks_answer_incomplete() -> None:
    partner = AccessScope(user_id=uuid.uuid4(), role="partner", allowed_tickers=frozenset())
    chunk = _make_chunk(
        "AAPL",
        2025,
        23,
        "Apple FY2025 iPhone net sales were $209,586 million and Mac sales were $33,708 million.",
    )

    # First two checks succeed (initial t_start + merge check), then exceeds max_seconds during stream.
    ticks = iter([100.0, 100.1, 100.2, 100.3, 105.0, 106.0])

    def _clock() -> float:
        return next(ticks, 110.0)

    async def _retriever(_sq: SubQuery, _sc: AccessScope) -> list[Chunk]:
        return [chunk]

    async def _tokens(_attempt: int, _q: str, _chunks: list[Chunk]) -> AsyncIterator[str]:
        yield "Apple iPhone net sales were $209,586 million [P1]. "
        yield "Apple Mac net sales were $33,708 million [P1]."

    events = [
        ev
        async for ev in run_chat_graph(
            "What were Apple's FY2025 product net sales?",
            scope=partner,
            retriever=_retriever,
            token_stream_factory=_tokens,
            max_seconds=1.0,
            time_fn=_clock,
        )
    ]
    notices = [ev for ev in events if isinstance(ev, NoticeEvent)]
    done_events = [ev for ev in events if isinstance(ev, DoneEvent)]
    assert any(n.kind == "degraded" and "incomplete" in n.message.lower() for n in notices)
    assert len(done_events) == 1
    assert done_events[0].mode == "fallback"


@pytest.mark.asyncio
async def test_forced_token_cap_marks_answer_incomplete() -> None:
    partner = AccessScope(user_id=uuid.uuid4(), role="partner", allowed_tickers=frozenset())
    chunk = _make_chunk(
        "AAPL",
        2025,
        23,
        "Apple FY2025 iPhone net sales were $209,586 million and total net sales were $416,161 million.",
    )

    async def _retriever(_sq: SubQuery, _sc: AccessScope) -> list[Chunk]:
        return [chunk]

    async def _tokens(_attempt: int, _q: str, _chunks: list[Chunk]) -> AsyncIterator[str]:
        yield "Apple iPhone net sales were $209,586 million [P1]. "
        yield "Total net sales reached $416,161 million across all segments in fiscal 2025 [P1]."

    events = [
        ev
        async for ev in run_chat_graph(
            "Summarize Apple FY2025 sales.",
            scope=partner,
            retriever=_retriever,
            token_stream_factory=_tokens,
            max_generation_tokens=12,
        )
    ]
    sentences = [ev for ev in events if isinstance(ev, SentenceEvent)]
    notices = [ev for ev in events if isinstance(ev, NoticeEvent)]
    done_events = [ev for ev in events if isinstance(ev, DoneEvent)]
    # First sentence is <= 12 words and streams; second overflows token cap and aborts safely.
    assert len(sentences) == 1
    assert any(n.kind == "withheld" and "token cap" in n.message.lower() for n in notices)
    assert len(done_events) == 1
    assert done_events[0].mode == "fallback"


@pytest.mark.asyncio
async def test_multicompany_subquery_isolation_and_display_cleanup() -> None:
    """Multi-company planning strips rival tickers from FTS queries and strips/dedups emitted sentences."""
    partner = AccessScope(user_id=uuid.uuid4(), role="partner", allowed_tickers=frozenset())
    analyzed = analyze_question(
        "Compare Amazon's and Alphabet's total revenue for 2024.",
        scope=partner,
    )
    assert [(sq.ticker, sq.fiscal_year) for sq in analyzed.sub_queries] == [
        ("AMZN", 2024),
        ("GOOGL", 2024),
    ]
    amzn_q = analyzed.sub_queries[0].query_text.lower()
    googl_q = analyzed.sub_queries[1].query_text.lower()
    assert "amazon" in amzn_q and "alphabet" not in amzn_q
    assert "alphabet" in googl_q and "amazon" not in googl_q

    amzn_chunk = _make_chunk("AMZN", 2024, 24, "Total net sales were $637,959 million in 2024.")
    googl_chunk = _make_chunk("GOOGL", 2024, 35, "Consolidated revenues were $350,018 million in 2024.")

    async def _retriever(sq: SubQuery, _sc: AccessScope) -> list[Chunk]:
        return [amzn_chunk] if sq.ticker == "AMZN" else [googl_chunk]

    async def _tokens(_attempt: int, _q: str, _chunks: list[Chunk]) -> AsyncIterator[str]:
        yield (
            "Amazon net sales were $637,959 million and Alphabet revenues were "
            "$350,018 million in fiscal 2024 [P1][P2]. "
            "Amazon net sales were $637,959 million and Alphabet revenues were "
            "$350,018 million in fiscal 2024 [P1][P2]."
        )

    events = [
        ev
        async for ev in run_chat_graph(
            "Compare Amazon's and Alphabet's total revenue for 2024.",
            scope=partner,
            retriever=_retriever,
            token_stream_factory=_tokens,
        )
    ]
    sent_evs = [ev for ev in events if isinstance(ev, SentenceEvent)]
    assert len(sent_evs) == 1
    assert "[P" not in sent_evs[0].text
    assert sent_evs[0].text.endswith("2024.")
    assert len(sent_evs[0].citations) == 2


def test_g19_phrasings_extract_both_years_and_plan_per_filing() -> None:
    """All G19 phrasing variants must extract 2021 and 2025 and plan per-(ticker, fy) sub-queries."""
    partner = AccessScope(user_id=uuid.uuid4(), role="partner", allowed_tickers=frozenset())
    prompts = [
        "What was the dollar increase in Apple's Services net sales between fiscal 2021 and fiscal 2025?",
        "How much did Apple's Services net sales grow from fiscal 2021 to fiscal 2025?",
        "Apple Services net sales FY21 vs FY25",
        "Change in Apple's Services revenue from 2021 to 2025",
    ]
    for prompt in prompts:
        res = analyze_question(prompt, scope=partner)
        assert res.status == "resolvable", prompt
        assert res.resolved_tickers == ("AAPL",)
        assert 2021 in res.resolved_fiscal_years and 2025 in res.resolved_fiscal_years
        pairs = {(sq.ticker, sq.fiscal_year) for sq in res.sub_queries}
        assert ("AAPL", 2021) in pairs and ("AAPL", 2025) in pairs


@pytest.mark.asyncio
async def test_production_retriever_passes_fiscal_year_to_sql_and_status_emits_scope_on_withheld(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """SQL vector search receives fiscal_year per sub-query; StatusEvent carries planner scope; NoticeEvent hides gates and feeds trace."""
    partner = AccessScope(user_id=uuid.uuid4(), role="partner", allowed_tickers=frozenset())
    captured_fys: list[int | None] = []
    c21 = _make_chunk("AAPL", 2021, 29, "Services net sales were $68,425 million in FY2021.")
    c25 = _make_chunk("AAPL", 2025, 29, "Services net sales were $109,158 million in FY2025.")

    async def _fake_vector_search(
        _session: Any,
        _query: str,
        scope: AccessScope,
        *,
        fiscal_year: int | None = None,
        **_kwargs: Any,
    ) -> list[Chunk]:
        assert scope.allowed_tickers == frozenset({"AAPL"})
        captured_fys.append(fiscal_year)
        if fiscal_year == 2021:
            return [c21]
        if fiscal_year == 2025:
            return [c25]
        return []

    async def _fake_expand(_session: Any, chunks: list[Chunk], *, scope: AccessScope) -> list[Chunk]:
        return chunks

    async def _fake_rerank(_q: str, chunks: list[Chunk], _sc: AccessScope, **_kw: Any) -> RerankOutcome:
        return RerankOutcome(chunks=chunks, fallback_used=False, latency_ms=1.0, metadata={})

    monkeypatch.setattr(chat_routes, "vector_search_chunks", _fake_vector_search)
    monkeypatch.setattr(chat_routes, "full_text_search_chunks", AsyncMock(return_value=[]))
    monkeypatch.setattr(chat_routes, "expand_table_parts", _fake_expand)

    retriever = chat_routes.build_production_retriever(
        object(),  # type: ignore[arg-type]
        question="Apple Services net sales FY21 vs FY25",
        embedder=object(),  # type: ignore[arg-type]
    )

    traces: list[dict[str, Any]] = []

    async def _tokens(_attempt: int, _q: str, _chunks: list[Chunk]) -> AsyncIterator[str]:
        yield (
            "Apple Services net sales increased by $99,999 million from $68,425 million in fiscal 2021 "
            "to $109,158 million in fiscal 2025 [P1] [P2]."
        )

    events = [
        ev
        async for ev in run_chat_graph(
            "What was the dollar increase in Apple's Services net sales between fiscal 2021 and fiscal 2025?",
            scope=partner,
            retriever=retriever,
            token_stream_factory=_tokens,
            reranker=_fake_rerank,
            on_validation_trace=traces.append,
        )
    ]
    assert set(captured_fys) == {2021, 2025}
    status_with_scope = [ev for ev in events if isinstance(ev, StatusEvent) and ev.scope is not None]
    assert len(status_with_scope) == 1
    assert status_with_scope[0].scope is not None
    assert status_with_scope[0].scope.tickers == ["AAPL"]
    assert status_with_scope[0].scope.fiscal_years == [2021, 2025]

    notices = [ev for ev in events if isinstance(ev, NoticeEvent) and ev.kind == "withheld"]
    assert len(notices) == 1
    assert notices[0].gate is None
    assert notices[0].reason == "ungrounded number"
    assert any("68,425" in fig for fig in notices[0].verified_figures)
    assert any("109,158" in fig for fig in notices[0].verified_figures)

    assert len(traces) == 1
    assert traces[0]["validation_gate"] == "stream_validator"
    assert "$99,999" in traces[0]["sentence"]
    assert "$99,999" in traces[0]["generated_text"]
    assert traces[0]["unverified_numbers"] == ["$99,999"]


@pytest.mark.asyncio
async def test_balanced_rerank_prevents_single_year_starvation_and_traces_idk() -> None:
    """Multi-year rerank keeps both FY2021 and FY2025 top chunks; empty/threshold IDK emits trace + distinct reason."""
    from app.retrieval.rerank import select_balanced_reranked_chunks

    partner = AccessScope(user_id=uuid.uuid4(), role="partner", allowed_tickers=frozenset())
    fy25_chunks = [
        _make_chunk("AAPL", 2025, 23 + (i % 5), f"FY2025 Services net sales item {i} $109,158 million.")
        for i in range(10)
    ]
    for i, c in enumerate(fy25_chunks):
        c.relevance_score = 0.87 - (i * 0.02)
    fy21_chunks = [
        _make_chunk("AAPL", 2021, 21 + i, f"FY2021 Services net sales item {i} $68,425 million.")
        for i in range(5)
    ]
    for i, c in enumerate(fy21_chunks):
        c.relevance_score = 0.53 - (i * 0.02)

    pooled = sorted(fy25_chunks + fy21_chunks, key=lambda c: float(c.relevance_score or 0.0), reverse=True)
    sqs = [
        SubQuery(ticker="AAPL", fiscal_year=2021, query_text="q"),
        SubQuery(ticker="AAPL", fiscal_year=2025, query_text="q"),
    ]
    kept = select_balanced_reranked_chunks(pooled, sqs, max_chunks=10)
    assert len(kept) == 10
    assert sum(1 for c in kept if c.fiscal_year == 2021) == 5
    assert sum(1 for c in kept if c.fiscal_year == 2025) == 5

    # Case A: covered query with 0 retrieved chunks -> distinct message + retrieval trace (no text)
    retrieval_traces: list[dict[str, Any]] = []

    async def _empty_retriever(_sq: SubQuery, _sc: AccessScope) -> list[Chunk]:
        return []

    async def _tokens(_a: int, _q: str, _c: list[Chunk]) -> AsyncIterator[str]:
        yield "Unused."

    ev_empty = [
        ev
        async for ev in run_chat_graph(
            "What were Apple's Services net sales in FY2021 and FY2025?",
            scope=partner,
            retriever=_empty_retriever,
            token_stream_factory=_tokens,
            on_retrieval_trace=retrieval_traces.append,
        )
    ]
    idks = [ev for ev in ev_empty if isinstance(ev, IdkEvent)]
    assert len(idks) == 1
    assert "didn't find passages matching that wording" in idks[0].message
    assert idks[0].message != "I couldn't find that in the filings I can access."
    assert len(retrieval_traces) == 1
    assert retrieval_traces[0]["reason"] == "retrieval_empty"
    assert retrieval_traces[0]["kept_ids"] == []
    assert "text" not in str(retrieval_traces[0]).lower()

    # Case B: rerank drops all chunks below relevance threshold -> distinct plain-language message + trace
    retrieval_traces.clear()

    async def _one_chunk_retriever(sq: SubQuery, _sc: AccessScope) -> list[Chunk]:
        c = _make_chunk(sq.ticker, sq.fiscal_year or 2025, 23, "Low relevance paragraph.")
        c.similarity_score = 0.61
        return [c]

    async def _empty_rerank(_q: str, _chunks: list[Chunk], _sc: AccessScope, **_kw: Any) -> RerankOutcome:
        return RerankOutcome(chunks=[], fallback_used=False, latency_ms=2.0, metadata={})

    ev_thresh = [
        ev
        async for ev in run_chat_graph(
            "What were Apple's Services net sales in FY2025?",
            scope=partner,
            retriever=_one_chunk_retriever,
            token_stream_factory=_tokens,
            reranker=_empty_rerank,
            on_retrieval_trace=retrieval_traces.append,
        )
    ]
    idks_thresh = [ev for ev in ev_thresh if isinstance(ev, IdkEvent)]
    assert len(idks_thresh) == 1
    assert "none of the passages matched closely enough to answer reliably" in idks_thresh[0].message.lower()
    assert "relevance threshold" not in idks_thresh[0].message.lower()
    assert len(retrieval_traces) == 1
    assert retrieval_traces[0]["reason"] == "rerank_threshold_empty"

