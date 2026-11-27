"""Unit tests for Cohere rerank-v3.5 implementation (Milestone 2.2)."""

from __future__ import annotations

import uuid
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import httpx
import pytest

from app.auth.scope import AccessScope
from app.core.config import settings
from app.db.models import Chunk
from app.retrieval.rerank import (
    COST_PER_SEARCH_UNIT_USD,
    SPEND_CEILING_USD,
    RerankBudgetExceededError,
    RerankError,
    enforce_access_scope_on_chunks,
    expand_table_parts,
    format_chunk_document,
    get_cumulative_rerank_spend,
    rerank_chunks,
    reset_cumulative_rerank_spend,
)


def make_dummy_chunk(
    chunk_id: str,
    ticker: str,
    fy: int,
    page: int,
    section: str,
    text: str,
    header: str | None = None,
) -> Chunk:
    c = Chunk(
        id=chunk_id,
        sector="Technology",
        company_ticker=ticker,
        fiscal_year=fy,
        printed_page=page,
        section=section,
        kind="text",
        header=header if header is not None else f"{ticker} | 10-K | FY{fy} | {section}",
        text=text,
    )
    return c


def test_format_chunk_document_includes_breadcrumb_header() -> None:
    """Verify format_chunk_document explicitly includes breadcrumb header."""
    c = make_dummy_chunk(
        chunk_id="c1",
        ticker="NVDA",
        fy=2024,
        page=10,
        section="Item 1A",
        text="Export controls may affect operations.",
        header="NVIDIA CORP | 10-K | FY2024 | Item 1A. Risk Factors",
    )
    doc = format_chunk_document(c)
    assert doc.startswith("NVIDIA CORP | 10-K | FY2024 | Item 1A. Risk Factors\n\n")
    assert "Export controls may affect operations." in doc


def test_format_chunk_document_fallback_header() -> None:
    """Verify fallback header formatting when chunk.header is empty."""
    c = make_dummy_chunk(
        chunk_id="c2",
        ticker="AAPL",
        fy=2025,
        page=23,
        section="Item 7",
        text="iPhone sales were $209,586 million.",
        header="",
    )
    doc = format_chunk_document(c)
    assert doc.startswith("AAPL | 10-K | FY2025 | Item 7\n\n")


@pytest.mark.asyncio
async def test_rerank_egress_guard_blocks_non_public_data(monkeypatch: pytest.MonkeyPatch) -> None:
    """Verify egress guard stops outbound transmission of non-public data through proxy."""
    monkeypatch.setattr(settings, "OPENAI_BASE_URL", "https://proxy.example.com/v1")
    scope = AccessScope(user_id=uuid.uuid4(), role="analyst", allowed_tickers=frozenset({"AAPL"}))
    c = make_dummy_chunk("c1", "AAPL", 2025, 23, "Item 7", "Secret internal draft")

    with pytest.raises(PermissionError, match="Refusing to send non-public data"):
        await rerank_chunks(
            query="internal test",
            chunks=[c],
            scope=scope,
            is_public_data=False,
        )


@pytest.mark.asyncio
async def test_rerank_stops_on_http_402() -> None:
    """Verify immediate stop on HTTP 402 Payment Required."""
    reset_cumulative_rerank_spend()
    scope = AccessScope(user_id=uuid.uuid4(), role="analyst", allowed_tickers=frozenset({"AAPL"}))

    def mock_transport(request: httpx.Request) -> httpx.Response:
        return httpx.Response(status_code=402, text='{"message": "Payment Required: Quota exhausted"}')

    client = httpx.AsyncClient(transport=httpx.MockTransport(mock_transport))
    c = make_dummy_chunk("c1", "AAPL", 2025, 23, "Item 7", "text")

    with pytest.raises(RerankError, match="HTTP 402 Payment Required"):
        await rerank_chunks(query="test", chunks=[c], scope=scope, client=client)


@pytest.mark.asyncio
async def test_rerank_stops_on_http_429() -> None:
    """Verify immediate stop on HTTP 429 Rate Limit Exceeded."""
    reset_cumulative_rerank_spend()
    scope = AccessScope(user_id=uuid.uuid4(), role="analyst", allowed_tickers=frozenset({"AAPL"}))

    def mock_transport(request: httpx.Request) -> httpx.Response:
        return httpx.Response(status_code=429, text='{"message": "Rate Limit Exceeded"}')

    client = httpx.AsyncClient(transport=httpx.MockTransport(mock_transport))
    c = make_dummy_chunk("c1", "AAPL", 2025, 23, "Item 7", "text")

    with pytest.raises(RerankError, match="HTTP 429 Rate Limit Exceeded"):
        await rerank_chunks(query="test", chunks=[c], scope=scope, client=client)


@pytest.mark.asyncio
async def test_rerank_spend_ceiling_enforced(monkeypatch: pytest.MonkeyPatch) -> None:
    """Verify spend ceiling strictly halts before executing a call that would exceed ceiling."""
    reset_cumulative_rerank_spend()
    scope = AccessScope(user_id=uuid.uuid4(), role="analyst", allowed_tickers=frozenset({"AAPL"}))
    import app.retrieval.rerank as rr_mod

    # Force cumulative spend right at ceiling
    monkeypatch.setattr(rr_mod, "_CUMULATIVE_RERANK_SPEND_USD", SPEND_CEILING_USD)
    c = make_dummy_chunk("c1", "AAPL", 2025, 23, "Item 7", "text")

    with pytest.raises(RerankBudgetExceededError, match="Spend ceiling exceeded"):
        await rerank_chunks(query="test", chunks=[c], scope=scope)


@pytest.mark.asyncio
async def test_rerank_reordering_with_mock() -> None:
    """Verify candidate chunks are re-ordered strictly by Cohere relevance score descending."""
    reset_cumulative_rerank_spend()
    scope = AccessScope(user_id=uuid.uuid4(), role="analyst", allowed_tickers=frozenset({"NVDA"}))

    c1 = make_dummy_chunk("c1", "NVDA", 2025, 10, "Item 1A", "FY2025 export controls")
    c2 = make_dummy_chunk("c2", "NVDA", 2024, 10, "Item 1A", "FY2024 export controls")
    c3 = make_dummy_chunk("c3", "NVDA", 2023, 10, "Item 1A", "FY2023 export controls")

    # Mock response where index 1 (c2, FY2024) is top-1 (score 0.98), index 0 (c1) is 0.75, index 2 is 0.10
    mock_response_data = {
        "id": "mock-rerank-id",
        "results": [
            {"index": 1, "relevance_score": 0.985},
            {"index": 0, "relevance_score": 0.752},
            {"index": 2, "relevance_score": 0.103},
        ],
        "meta": {
            "billed_units": {"search_units": 1},
        },
    }

    def mock_transport(request: httpx.Request) -> httpx.Response:
        return httpx.Response(status_code=200, json=mock_response_data)

    client = httpx.AsyncClient(transport=httpx.MockTransport(mock_transport))
    reranked, latency_ms, meta = await rerank_chunks(
        query="NVIDIA fiscal 2024 export controls",
        chunks=[c1, c2, c3],
        scope=scope,
        top_n=2,
        relevance_threshold=None,
        client=client,
    )

    assert len(reranked) == 3  # returned in mock results
    assert reranked[0].id == "c2"  # c2 promoted to top-1
    assert reranked[0].fiscal_year == 2024
    assert reranked[0].relevance_score == 0.985
    assert reranked[1].id == "c1"
    assert reranked[2].id == "c3"
    assert latency_ms >= 0.0
    assert meta["search_units"] == 1
    assert meta["spend_usd"] == COST_PER_SEARCH_UNIT_USD
    assert get_cumulative_rerank_spend() == COST_PER_SEARCH_UNIT_USD


@pytest.mark.asyncio
async def test_relevance_threshold_filters_low_scores() -> None:
    """Verify relevance_threshold (pre-registered 0.40) filters chunks below floor."""
    reset_cumulative_rerank_spend()
    scope = AccessScope(user_id=uuid.uuid4(), role="analyst", allowed_tickers=frozenset({"AAPL"}))

    c1 = make_dummy_chunk("c1", "AAPL", 2025, 23, "Item 7", "Passage 1 high")
    c2 = make_dummy_chunk("c2", "AAPL", 2025, 24, "Item 7", "Passage 2 mid")
    c3 = make_dummy_chunk("c3", "AAPL", 2025, 25, "Item 7", "Passage 3 low")
    c4 = make_dummy_chunk("c4", "AAPL", 2025, 26, "Item 7", "Passage 4 noise")

    mock_response_data = {
        "id": "mock-rerank-threshold",
        "results": [
            {"index": 0, "relevance_score": 0.885},
            {"index": 1, "relevance_score": 0.652},
            {"index": 2, "relevance_score": 0.380},  # below 0.40
            {"index": 3, "relevance_score": 0.120},  # below 0.40
        ],
        "meta": {"billed_units": {"search_units": 1}},
    }

    def mock_transport(request: httpx.Request) -> httpx.Response:
        return httpx.Response(status_code=200, json=mock_response_data)

    client = httpx.AsyncClient(transport=httpx.MockTransport(mock_transport))
    reranked, _, _ = await rerank_chunks(
        query="Apple revenue",
        chunks=[c1, c2, c3, c4],
        scope=scope,
        top_n=4,
        relevance_threshold=0.40,
        client=client,
    )

    assert len(reranked) == 2
    assert [c.id for c in reranked] == ["c1", "c2"]
    assert all(c.relevance_score >= 0.40 for c in reranked)


@pytest.mark.asyncio
async def test_post_rerank_scope_recheck_blocks_forbidden_ticker() -> None:
    """Verify post-rerank AccessScope verification prevents forbidden company leakage."""
    reset_cumulative_rerank_spend()

    scope = AccessScope(
        user_id=uuid.uuid4(),
        role="analyst",
        allowed_tickers=frozenset({"AAPL"}),
    )

    c1 = make_dummy_chunk("c1", "AAPL", 2025, 23, "Item 7", "Apple passage")
    c2 = make_dummy_chunk("c2", "NVDA", 2025, 10, "Item 1A", "Forbidden NVIDIA passage")

    mock_response_data = {
        "id": "mock-rerank-scope",
        "results": [
            {"index": 1, "relevance_score": 0.950},  # NVDA returned first
            {"index": 0, "relevance_score": 0.850},
        ],
        "meta": {"billed_units": {"search_units": 1}},
    }

    def mock_transport(request: httpx.Request) -> httpx.Response:
        return httpx.Response(status_code=200, json=mock_response_data)

    client = httpx.AsyncClient(transport=httpx.MockTransport(mock_transport))
    with pytest.raises(PermissionError, match=r"AccessScope.*violation.*NVDA"):
        await rerank_chunks(
            query="test query",
            chunks=[c1, c2],
            scope=scope,
            client=client,
        )


@pytest.mark.asyncio
async def test_table_part_expansion_synthetic_multi_part() -> None:
    """Verify expand_table_parts fetches all sibling parts in table_part ascending order."""
    fid = uuid.uuid4()
    scope = AccessScope(
        user_id=uuid.uuid4(),
        role="analyst",
        allowed_tickers=frozenset({"AAPL"}),
    )

    part1 = make_dummy_chunk("c_part1", "AAPL", 2025, 50, "Item 8", "Part 1 table text")
    part1.filing_id = fid
    part1.table_group = "tbl_synthetic_lease"
    part1.table_part = 1

    part2 = make_dummy_chunk("c_part2", "AAPL", 2025, 51, "Item 8", "Part 2 table text")
    part2.filing_id = fid
    part2.table_group = "tbl_synthetic_lease"
    part2.table_part = 2

    part3 = make_dummy_chunk("c_part3", "AAPL", 2025, 52, "Item 8", "Part 3 table text")
    part3.filing_id = fid
    part3.table_group = "tbl_synthetic_lease"
    part3.table_part = 3

    standalone = make_dummy_chunk("c_standalone", "AAPL", 2025, 23, "Item 7", "Standalone text")
    standalone.filing_id = fid
    standalone.table_group = None
    standalone.table_part = None

    # Mock AsyncSession where querying tbl_synthetic_lease returns all 3 parts
    mock_result = MagicMock()
    mock_result.scalars.return_value.all.return_value = [part1, part2, part3]

    session = AsyncMock()
    session.execute.return_value = mock_result

    # Suppose reranker returned only part2 followed by standalone chunk
    input_chunks = [part2, standalone]
    expanded = await expand_table_parts(session, input_chunks, scope=scope)

    assert len(expanded) == 4
    # All three table parts must appear contiguously in ascending part order
    assert [c.id for c in expanded[:3]] == ["c_part1", "c_part2", "c_part3"]
    assert [c.table_part for c in expanded[:3]] == [1, 2, 3]
    # Followed by standalone chunk
    assert expanded[3].id == "c_standalone"
    session.execute.assert_called_once()


@pytest.mark.asyncio
async def test_table_part_expansion_forbidden_ticker_raises_permission_error() -> None:
    """Verify expand_table_parts post-expansion re-check raises PermissionError on forbidden ticker."""
    fid = uuid.uuid4()
    scope = AccessScope(
        user_id=uuid.uuid4(),
        role="analyst",
        allowed_tickers=frozenset({"AAPL"}),
    )

    part1 = make_dummy_chunk("c_part1", "AAPL", 2025, 50, "Item 8", "Part 1 table text")
    part1.filing_id = fid
    part1.table_group = "tbl_synthetic"
    part1.table_part = 1

    # Sibling chunk with forbidden ticker (e.g. data anomaly or injection)
    forbidden_sibling = make_dummy_chunk("c_part2", "MSFT", 2025, 51, "Item 8", "Forbidden MSFT sibling")
    forbidden_sibling.filing_id = fid
    forbidden_sibling.table_group = "tbl_synthetic"
    forbidden_sibling.table_part = 2

    mock_result = MagicMock()
    mock_result.scalars.return_value.all.return_value = [part1, forbidden_sibling]

    session = AsyncMock()
    session.execute.return_value = mock_result

    with pytest.raises(PermissionError, match="AccessScope post-expansion violation.*MSFT"):
        await expand_table_parts(session, [part1], scope=scope)


@pytest.mark.asyncio
async def test_rerank_chunks_omitting_scope_raises_type_error() -> None:
    """Verify omitting required scope argument in rerank_chunks raises TypeError."""
    c = make_dummy_chunk("c1", "AAPL", 2025, 23, "Item 7", "text")
    with pytest.raises(TypeError):
        # type: ignore[call-arg]
        await rerank_chunks(query="test", chunks=[c])  # type: ignore[call-arg]


@pytest.mark.asyncio
async def test_expand_table_parts_omitting_scope_raises_type_error() -> None:
    """Verify omitting required scope argument in expand_table_parts raises TypeError."""
    session = AsyncMock()
    c = make_dummy_chunk("c1", "AAPL", 2025, 23, "Item 7", "text")
    with pytest.raises(TypeError):
        # type: ignore[call-arg]
        await expand_table_parts(session, [c])  # type: ignore[call-arg]


def test_enforce_scope_missing_ticker_raises_permission_error() -> None:
    """Verify that a missing or empty company_ticker is an explicit access control failure."""
    scope = AccessScope(
        user_id=uuid.uuid4(),
        role="analyst",
        allowed_tickers=frozenset({"AAPL"}),
    )
    # Chunk with company_ticker=None
    c_none = make_dummy_chunk("c_none", "AAPL", 2025, 23, "Item 7", "text")
    c_none.company_ticker = None  # type: ignore[assignment]
    with pytest.raises(PermissionError, match="missing a valid company_ticker"):
        enforce_access_scope_on_chunks([c_none], scope=scope, context_label="test")

    # Chunk with empty string company_ticker
    c_empty = make_dummy_chunk("c_empty", "   ", 2025, 23, "Item 7", "text")
    with pytest.raises(PermissionError, match="missing a valid company_ticker"):
        enforce_access_scope_on_chunks([c_empty], scope=scope, context_label="test")


def test_enforce_scope_unrestricted_admin_passes() -> None:
    """Verify that only an unrestricted admin scope permits any company_ticker to pass."""
    admin_scope = AccessScope(
        user_id=uuid.uuid4(),
        role="admin",
        allowed_tickers=frozenset(),
    )
    assert admin_scope.is_unrestricted

    c1 = make_dummy_chunk("c1", "AAPL", 2025, 23, "Item 7", "Apple")
    c2 = make_dummy_chunk("c2", "NVDA", 2025, 10, "Item 1A", "NVIDIA")
    c3 = make_dummy_chunk("c3", "MSFT", 2025, 50, "Item 8", "Microsoft")

    # Admin scope allows all chunks regardless of ticker
    passed = enforce_access_scope_on_chunks([c1, c2, c3], scope=admin_scope, context_label="admin_test")
    assert len(passed) == 3


@pytest.mark.asyncio
async def test_expand_table_parts_end_to_end_exit_gate_recheck() -> None:
    """Confirm one exit function (enforce_access_scope_on_chunks) applies the final re-check after expand_table_parts."""
    fid = uuid.uuid4()
    analyst_scope = AccessScope(
        user_id=uuid.uuid4(),
        role="analyst",
        allowed_tickers=frozenset({"AAPL"}),
    )

    part1 = make_dummy_chunk("c_part1", "AAPL", 2025, 50, "Item 8", "Part 1")
    part1.filing_id = fid
    part1.table_group = "tbl_test"
    part1.table_part = 1

    # Sibling with missing ticker
    bad_part = make_dummy_chunk("c_bad", "AAPL", 2025, 51, "Item 8", "Part 2 bad")
    bad_part.filing_id = fid
    bad_part.table_group = "tbl_test"
    bad_part.table_part = 2
    bad_part.company_ticker = None  # type: ignore[assignment]

    mock_result = MagicMock()
    mock_result.scalars.return_value.all.return_value = [part1, bad_part]
    session = AsyncMock()
    session.execute.return_value = mock_result

    with pytest.raises(PermissionError, match="missing a valid company_ticker"):
        await expand_table_parts(session, [part1], scope=analyst_scope)


@pytest.mark.asyncio
async def test_probe_reranker_input(monkeypatch: pytest.MonkeyPatch) -> None:
    """With a mocked HTTP client, capture the exact payload sent to Cohere and

    assert it contains only chunks the scope allows (AAPL-only scope -> zero MSFT text).
    Non-negotiable Rule 1 / Rule 6.
    """
    captured_payload: dict[str, Any] = {}

    async def mock_post(_url: str, **kwargs: Any) -> httpx.Response:
        nonlocal captured_payload
        captured_payload = kwargs.get("json", {})
        docs = captured_payload.get("documents", [])
        results = [
            {"index": i, "relevance_score": 0.85 - (i * 0.05)}
            for i in range(len(docs))
        ]
        resp_data = {
            "results": results,
            "meta": {"billed_units": {"search_units": 1}},
        }
        return httpx.Response(200, json=resp_data)

    mock_client = AsyncMock(spec=httpx.AsyncClient)
    mock_client.post.side_effect = mock_post

    scope = AccessScope(
        user_id=uuid.uuid4(),
        role="analyst",
        allowed_tickers=frozenset({"AAPL"}),
    )

    valid_chunk1 = make_dummy_chunk(
        "c_aapl_1", "AAPL", 2024, 23, "Item 7", "Apple iPhone revenue reached record levels.",
    )
    valid_chunk2 = make_dummy_chunk(
        "c_aapl_2", "AAPL", 2024, 35, "Item 8", "Services net sales were $85,200 million.",
    )

    # 1. Clean run with allowed AAPL chunks: verify captured payload
    reranked, _latency, _meta = await rerank_chunks(
        query="Apple Services net sales",
        chunks=[valid_chunk1, valid_chunk2],
        scope=scope,
        client=mock_client,
    )

    assert len(reranked) == 2
    assert "documents" in captured_payload
    docs = captured_payload["documents"]
    assert len(docs) == 2
    for doc in docs:
        assert "Apple" in doc or "AAPL" in doc
        assert "MSFT" not in doc
        assert "Microsoft" not in doc

    # 2. Injection probe: attempt to pass forbidden MSFT chunk into rerank_chunks
    forbidden_chunk = make_dummy_chunk(
        "c_msft_1", "MSFT", 2024, 45, "Item 7", "Confidential Microsoft Cloud segment results.",
    )

    captured_payload.clear()
    mock_client.post.reset_mock()

    with pytest.raises(PermissionError, match=r"AccessScope.*violation"):
        await rerank_chunks(
            query="Cloud revenue",
            chunks=[valid_chunk1, forbidden_chunk],
            scope=scope,
            client=mock_client,
        )

    # Assert that mock_client.post was NEVER called for forbidden payload
    assert not mock_client.post.called
    assert captured_payload == {}


@pytest.mark.asyncio
async def test_reranker_fallback_returns_vector_order_and_event() -> None:
    """Reranker outage falls back strictly to in-scope vector order and emits reranker_fallback."""
    from app.api.schemas import DoneEvent, NoticeEvent, SentenceEvent
    from app.graph.graph import run_chat_graph
    from app.graph.state import SubQuery
    from app.retrieval.rerank import rerank_chunks_with_fallback

    scope = AccessScope(user_id=uuid.uuid4(), role="analyst", allowed_tickers=frozenset({"AAPL"}))
    c1 = make_dummy_chunk("c1", "AAPL", 2025, 23, "Item 7", "iPhone net sales were $209,586 million.")
    c2 = make_dummy_chunk("c2", "AAPL", 2025, 24, "Item 7", "Services net sales were $96,169 million.")
    forbidden = make_dummy_chunk("c3", "MSFT", 2025, 10, "Item 7", "Azure cloud.")

    def _failing_handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(503, text="upstream unavailable")

    failing_client = httpx.AsyncClient(transport=httpx.MockTransport(_failing_handler))
    outcome = await rerank_chunks_with_fallback(
        "Apple sales",
        [c1, c2],
        scope,
        top_n=1,
        client=failing_client,
    )
    assert outcome.fallback_used is True
    assert outcome.event_name == "reranker_fallback"
    assert outcome.chunks == [c1]
    assert outcome.metadata.get("event") == "reranker_fallback"

    # Security violation must NEVER fall back silently
    with pytest.raises(PermissionError, match=r"AccessScope.*violation"):
        await rerank_chunks_with_fallback(
            "Apple sales",
            [c1, forbidden],
            scope,
            client=failing_client,
        )

    async def _retriever(_sq: SubQuery, _sc: AccessScope) -> list[Chunk]:
        return [c1, c2]

    async def _tokens(_attempt: int, _prompt: str, _chunks: list[Chunk]):
        yield "iPhone net sales were $209,586 million in fiscal 2025 [P1]."

    events = [
        ev
        async for ev in run_chat_graph(
            "What were Apple's iPhone net sales in fiscal 2025?",
            scope=scope,
            retriever=_retriever,
            token_stream_factory=_tokens,
            reranker=lambda q, ch, sc: rerank_chunks_with_fallback(q, ch, sc, top_n=2, client=failing_client),
        )
    ]
    assert any(isinstance(e, NoticeEvent) and e.kind == "degraded" for e in events)
    assert any(isinstance(e, SentenceEvent) for e in events)
    assert isinstance(events[-1], DoneEvent) and events[-1].mode == "fallback"


def test_select_balanced_reranked_chunks_identity_for_single_target() -> None:
    """For single-target queries, select_balanced_reranked_chunks is exact identity chunks[:max_chunks]."""
    from app.graph.state import SubQuery
    from app.retrieval.rerank import select_balanced_reranked_chunks

    chunks = [
        make_dummy_chunk(f"c{i}", "AAPL", 2025, 20 + i, "Item 7", f"Passage {i}")
        for i in range(15)
    ]
    # Deliberately give non-monotonic relevance_scores so any unintended re-sort would fail.
    for i, c in enumerate(chunks):
        c.relevance_score = float(i) / 20.0

    single_sq = [SubQuery(ticker="AAPL", fiscal_year=2025, query_text="Apple net sales")]
    selected = select_balanced_reranked_chunks(chunks, single_sq, max_chunks=10)
    assert [c.id for c in selected] == [c.id for c in chunks[:10]]
    assert selected == chunks[:10]

    selected_empty_sq = select_balanced_reranked_chunks(chunks, [], max_chunks=10)
    assert [c.id for c in selected_empty_sq] == [c.id for c in chunks[:10]]


@pytest.mark.asyncio
async def test_rerank_retries_5xx_timeout_connect_counts_spend_and_caps_time() -> None:
    """Rerank retries 5xx/timeout/connect only, counts every attempt in spend, and caps total time."""
    from app.resilience.retry import RetryEvent

    scope = AccessScope(user_id=uuid.uuid4(), role="analyst", allowed_tickers=frozenset({"AAPL"}))
    c1 = make_dummy_chunk("c1", "AAPL", 2025, 23, "Item 7", "iPhone sales $209,586 million.")
    c2 = make_dummy_chunk("c2", "AAPL", 2025, 24, "Item 7", "Services sales $96,169 million.")

    async def _no_sleep(_d: float) -> None:
        return None

    # 1. 503 -> 503 -> 200 executes 3 calls and counts all 3 attempts in spend counter
    reset_cumulative_rerank_spend()
    calls = {"n": 0}
    events: list[RetryEvent] = []

    def _retry_503(_req: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        if calls["n"] < 3:
            return httpx.Response(503, text="upstream down")
        return httpx.Response(
            200,
            json={
                "results": [{"index": 1, "relevance_score": 0.95}],
                "meta": {"billed_units": {"search_units": 1}},
            },
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(_retry_503)) as client:
        reranked, _, meta = await rerank_chunks(
            query="Apple services",
            chunks=[c1, c2],
            scope=scope,
            top_n=1,
            client=client,
            retry_events=events,
            sleep_fn=_no_sleep,
        )
    assert [c.id for c in reranked] == ["c2"]
    assert calls["n"] == 3
    assert len(events) == 2
    assert meta["spend_usd"] == pytest.approx(3 * COST_PER_SEARCH_UNIT_USD)
    assert get_cumulative_rerank_spend() == pytest.approx(3 * COST_PER_SEARCH_UNIT_USD)

    # 2. ConnectError -> ReadTimeout -> 200 also retries and counts every attempt
    reset_cumulative_rerank_spend()
    t_calls = {"n": 0}
    t_events: list[RetryEvent] = []

    def _retry_transport(_req: httpx.Request) -> httpx.Response:
        t_calls["n"] += 1
        if t_calls["n"] == 1:
            raise httpx.ConnectError("connect drop")
        if t_calls["n"] == 2:
            raise httpx.ReadTimeout("read timeout")
        return httpx.Response(
            200,
            json={
                "results": [{"index": 0, "relevance_score": 0.91}],
                "meta": {"billed_units": {"search_units": 1}},
            },
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(_retry_transport)) as client:
        reranked2, _, _ = await rerank_chunks(
            query="Apple iPhone",
            chunks=[c1, c2],
            scope=scope,
            top_n=1,
            client=client,
            retry_events=t_events,
            sleep_fn=_no_sleep,
        )
    assert [c.id for c in reranked2] == ["c1"]
    assert t_calls["n"] == 3
    assert len(t_events) == 2
    assert get_cumulative_rerank_spend() == pytest.approx(3 * COST_PER_SEARCH_UNIT_USD)

    # 3. 402, 429, and 400 stop at once (1 call, 0 retries)
    for code in (402, 429, 400):
        reset_cumulative_rerank_spend()
        stop_calls = {"n": 0}
        stop_events: list[RetryEvent] = []

        def _stop_handler(
            _req: httpx.Request,
            status_code: int = code,
            counter: dict[str, int] = stop_calls,
        ) -> httpx.Response:
            counter["n"] += 1
            return httpx.Response(status_code, text=f"client error {status_code}")

        async with httpx.AsyncClient(transport=httpx.MockTransport(_stop_handler)) as s_client:
            with pytest.raises(RerankError):
                await rerank_chunks(
                    query="test",
                    chunks=[c1],
                    scope=scope,
                    client=s_client,
                    retry_events=stop_events,
                    sleep_fn=_no_sleep,
                )
        assert stop_calls["n"] == 1
        assert stop_events == []

    # 4. Total retry-time cap aborts retries cleanly
    reset_cumulative_rerank_spend()
    fake_now = {"t": 0.0}

    async def _advance_sleep(delay: float) -> None:
        fake_now["t"] += delay

    cap_calls = {"n": 0}

    def _slow_503(_req: httpx.Request) -> httpx.Response:
        cap_calls["n"] += 1
        return httpx.Response(503, text="still down")

    async with httpx.AsyncClient(transport=httpx.MockTransport(_slow_503)) as cap_client:
        with pytest.raises(RerankError, match="deadline"):
            await rerank_chunks(
                query="deadline test",
                chunks=[c1],
                scope=scope,
                client=cap_client,
                max_retries=5,
                deadline_s=1.0,
                sleep_fn=_advance_sleep,
                clock=lambda: fake_now["t"],
            )
    assert 2 <= cap_calls["n"] <= 3
    assert fake_now["t"] <= 1.0
    assert get_cumulative_rerank_spend() == pytest.approx(cap_calls["n"] * COST_PER_SEARCH_UNIT_USD)


@pytest.mark.asyncio
async def test_rerank_spend_ceiling_halts_mid_retry(monkeypatch: pytest.MonkeyPatch) -> None:
    """When retry spend hits SPEND_CEILING_USD, rerank raises RerankBudgetExceededError immediately."""
    import app.retrieval.rerank as rr_mod

    reset_cumulative_rerank_spend()
    monkeypatch.setattr(rr_mod, "_CUMULATIVE_RERANK_SPEND_USD", SPEND_CEILING_USD - COST_PER_SEARCH_UNIT_USD)
    scope = AccessScope(user_id=uuid.uuid4(), role="analyst", allowed_tickers=frozenset({"AAPL"}))
    c1 = make_dummy_chunk("c1", "AAPL", 2025, 23, "Item 7", "iPhone sales.")

    calls = {"n": 0}

    async def _no_sleep(_d: float) -> None:
        return None

    def _always_503(_req: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        return httpx.Response(503, text="down")

    async with httpx.AsyncClient(transport=httpx.MockTransport(_always_503)) as client:
        with pytest.raises(RerankBudgetExceededError):
            await rerank_chunks(
                query="test",
                chunks=[c1],
                scope=scope,
                client=client,
                max_retries=3,
                sleep_fn=_no_sleep,
            )
    assert calls["n"] == 1
    assert get_cumulative_rerank_spend() == pytest.approx(SPEND_CEILING_USD)


