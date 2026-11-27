"""Acceptance checks for the Scope A LangGraph + LangChain migration ($0.00 offline)."""

from __future__ import annotations

import ast
import asyncio
import json
import uuid
from pathlib import Path
from typing import Any

import httpx
import pytest

from app.api.schemas import DoneEvent, NoticeEvent, SentenceEvent, StatusEvent
from app.auth.scope import AccessScope
from app.core.config import settings
from app.graph.graph import run_chat_graph
from app.graph.llm import GuardedOpenAIEmbeddings, build_chat_openai, extract_usage_counts
from app.graph.nodes.claim_check import load_claim_check_prompt, verify_claim_support
from app.graph.nodes.generate import generate_grounded_answer, stream_grounded_tokens
from app.graph.state import SubQuery
from app.resilience.retry import DeadlineExceededError, NonRetryableProviderError, RetryEvent
from evals.judge import SpendLimitExceededError, SpendTracker, evaluate_item_with_judge

BACKEND_SRC_DIR = Path(__file__).resolve().parents[2] / "src" / "app"


class _StubChunk:
    def __init__(self, cid: str, text: str, *, ticker: str = "AAPL", fy: int = 2025, page: int = 23) -> None:
        self.id = cid
        self.text = text
        self.header = f"{ticker} | 10-K | FY{fy} | Item 7"
        self.filing_id = f"f-{ticker.lower()}-{fy}"
        self.company_ticker = ticker
        self.fiscal_year = fy
        self.printed_page = page
        self.section = "Item 7"
        self.kind = "text"
        self.relevance_score = 0.92
        self.metadata_ = {
            "form": "10-K",
            "company_name": f"{ticker} Inc.",
            "source_type": "sec_edgar",
            "source_url": "https://www.sec.gov/edgar/test",
        }


def test_retrieval_and_grounding_free_of_langgraph_and_llm_imports() -> None:
    """Confirm retrieval/ and grounding/ never import langgraph, langchain*, openai, or app.graph."""
    forbidden_prefixes = ("langgraph", "langchain", "langchain_openai", "langchain_core", "openai", "app.graph")
    for subpkg in ("retrieval", "grounding"):
        pkg_dir = BACKEND_SRC_DIR / subpkg
        for py_file in pkg_dir.rglob("*.py"):
            tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=str(py_file))
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    for alias in node.names:
                        assert not alias.name.startswith(forbidden_prefixes), (
                            f"{py_file} imports forbidden module {alias.name}"
                        )
                elif isinstance(node, ast.ImportFrom) and node.module:
                    assert not node.module.startswith(forbidden_prefixes), (
                        f"{py_file} imports forbidden module {node.module}"
                    )


@pytest.mark.asyncio
async def test_assert_egress_allowed_wraps_all_langchain_clients_and_base_url(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Every ChatOpenAI and OpenAIEmbeddings path calls assert_egress_allowed (incl. OPENAI_BASE_URL)."""
    monkeypatch.setattr(settings, "OPENAI_BASE_URL", "https://gateway.example.invalid/v1")
    monkeypatch.setattr(settings, "OPENAI_API_KEY", "sk-test")

    called_http = False

    def _fail_if_called(request: httpx.Request) -> httpx.Response:
        nonlocal called_http
        called_http = True
        return httpx.Response(200, json={"data": [{"index": 0, "embedding": [0.1, 0.2]}]})

    async with httpx.AsyncClient(transport=httpx.MockTransport(_fail_if_called)) as client:
        with pytest.raises(PermissionError, match="unverified third-party gateway"):
            build_chat_openai("gpt-5.4-mini-2026-03-17", is_public_data=False, http_client=client)

        private_chunk = _StubChunk("c-priv", "Confidential note")
        private_chunk.metadata_ = {"source_type": "internal_notes", "is_public": False}

        with pytest.raises(PermissionError, match="unverified third-party gateway"):
            await generate_grounded_answer("Q?", [private_chunk], http_client=client)  # type: ignore[list-item]

        with pytest.raises(PermissionError, match="unverified third-party gateway"):
            async for _ in stream_grounded_tokens("Q?", [private_chunk], http_client=client):  # type: ignore[list-item]
                pass

        with pytest.raises(PermissionError, match="unverified third-party gateway"):
            await verify_claim_support("Claim", ["Passage"], is_public_data=False, http_client=client)

        with pytest.raises(PermissionError, match="unverified third-party gateway"):
            await evaluate_item_with_judge(
                item_id="EG01",
                question="Q",
                passages=["P"],
                answer="A",
                is_public_data=False,
                use_cache=False,
                http_client=client,
            )

        embedder = GuardedOpenAIEmbeddings(dimensions=2, http_client=client)
        with pytest.raises(PermissionError, match="unverified third-party gateway"):
            await embedder.embed_query("apple sales", is_public_data=False)
        assert called_http is False

        # Public SEC data IS permitted through custom OPENAI_BASE_URL
        seen_urls: list[str] = []

        def _ok_emb(request: httpx.Request) -> httpx.Response:
            seen_urls.append(str(request.url))
            return httpx.Response(
                200,
                json={"data": [{"index": 0, "embedding": [0.25, 0.75]}], "usage": {"prompt_tokens": 2}},
            )

        async with httpx.AsyncClient(transport=httpx.MockTransport(_ok_emb)) as ok_client:
            pub_emb = GuardedOpenAIEmbeddings(dimensions=2, http_client=ok_client)
            vec = await pub_emb.embed_query("apple sales", is_public_data=True)
            assert vec == [0.25, 0.75]
            assert seen_urls == ["https://gateway.example.invalid/v1/embeddings"]


@pytest.mark.asyncio
async def test_guarded_openai_embeddings_embed_query_applies_query_prefix(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """GuardedOpenAIEmbeddings.embed_query must prepend 'query: ' to match stored 'passage: ' vectors."""
    monkeypatch.setattr(settings, "OPENAI_BASE_URL", "https://api.openai.com/v1")
    monkeypatch.setattr(settings, "OPENAI_API_KEY", "sk-test")
    sent_inputs: list[str] = []

    def _capture_embed(request: httpx.Request) -> httpx.Response:
        payload = json.loads(request.content.decode("utf-8"))
        sent_inputs.extend(payload.get("input", []))
        return httpx.Response(
            200,
            json={"data": [{"index": 0, "embedding": [0.5, 0.5]}], "usage": {"prompt_tokens": 3}},
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(_capture_embed)) as client:
        emb = GuardedOpenAIEmbeddings(dimensions=2, http_client=client)
        vec = await emb.embed_query("Apple FY2025 revenue", is_public_data=True)
        assert vec == [0.5, 0.5]

    assert len(sent_inputs) == 1
    assert sent_inputs[0].startswith("query: ")
    assert sent_inputs[0] == "query: Apple FY2025 revenue"


@pytest.mark.asyncio
async def test_usage_metadata_feeds_spend_tracker_and_trips_max_spend(tmp_path: Path) -> None:
    """usage_metadata from LangChain ChatOpenAI flows cleanly into AnswerResult & SpendTracker."""
    def _handler(_req: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "id": "chatcmpl-usage",
                "model": "gpt-5.4-nano-2026-03-17",
                "choices": [
                    {
                        "finish_reason": "stop",
                        "message": {
                            "role": "assistant",
                            "content": json.dumps(
                                {
                                    "supported": True,
                                    "relevancy_score": 1.0,
                                    "quoted_evidence": "iPhone net sales were $209,586 million",
                                    "reason": "ok",
                                }
                            )
                        },
                    }
                ],
                "usage": {"prompt_tokens": 20000, "completion_tokens": 5000, "total_tokens": 25000},
            },
        )

    tracker = SpendTracker(max_spend_usd=0.005)
    async with httpx.AsyncClient(transport=httpx.MockTransport(_handler)) as client:
        with pytest.raises(SpendLimitExceededError, match="Spend brake tripped"):
            await evaluate_item_with_judge(
                item_id="SPEND01",
                question="What were Apple's iPhone net sales?",
                passages=["iPhone net sales were $209,586 million."],
                answer="iPhone net sales were $209,586 million.",
                judge_model="gpt-5.4-nano-2026-03-17",
                prompt_version="v2",
                use_cache=False,
                short_circuit_deterministic=False,
                spend_tracker=tracker,
                http_client=client,
                cache_dir=tmp_path,
            )
    assert tracker.prompt_tokens == 20000
    assert tracker.completion_tokens == 5000
    assert tracker.api_calls == 1

    # Also verify extract_usage_counts prefers AIMessage.usage_metadata
    from langchain_core.messages import AIMessage

    msg = AIMessage(
        content="ok",
        usage_metadata={"input_tokens": 111, "output_tokens": 22, "total_tokens": 133},
        response_metadata={"token_usage": {"prompt_tokens": 999, "completion_tokens": 999}},
    )
    in_tok, out_tok, norm = extract_usage_counts(msg)
    assert (in_tok, out_tok) == (111, 22)
    assert norm["total_tokens"] == 133


@pytest.mark.asyncio
async def test_langgraph_stream_event_sequence_parity_and_parallel_send() -> None:
    """New StateGraph + Send matches legacy StreamEvent sequence and runs sub-queries in parallel."""
    scope = AccessScope(
        user_id=uuid.uuid4(),
        role="analyst",
        allowed_tickers=frozenset({"AAPL", "MSFT"}),
    )
    c_aapl = _StubChunk(
        "c-aapl",
        "Apple total net sales were $416,161 million in fiscal 2025.",
        ticker="AAPL",
        fy=2025,
        page=23,
    )
    c_msft = _StubChunk(
        "c-msft",
        "Microsoft total revenue was $281,724 million in fiscal 2025.",
        ticker="MSFT",
        fy=2025,
        page=50,
    )

    active = 0
    max_concurrent = 0

    async def _parallel_retriever(sq: SubQuery, _sc: AccessScope) -> list[Any]:
        nonlocal active, max_concurrent
        active += 1
        max_concurrent = max(max_concurrent, active)
        await asyncio.sleep(0.02)
        active -= 1
        if sq.ticker == "AAPL":
            return [c_aapl]
        if sq.ticker == "MSFT":
            return []  # Force partial-evidence NoticeEvent parity too!
        return []

    async def _tokens(_attempt: int, _q: str, _chunks: list[Any]):
        yield "Apple net sales were $416,161 million in fiscal 2025 [P1]."

    events = [
        ev
        async for ev in run_chat_graph(
            "Compare Apple and Microsoft revenue in 2025",
            scope=scope,
            retriever=_parallel_retriever,
            token_stream_factory=_tokens,
            override_plan=[
                SubQuery(ticker="AAPL", fiscal_year=2025, query_text="Apple FY2025 revenue"),
                SubQuery(ticker="MSFT", fiscal_year=2025, query_text="Microsoft FY2025 revenue"),
            ],
        )
    ]

    # Confirmed parallel Send fan-out (>1 concurrent retrieve branch)
    assert max_concurrent == 2

    # Exact parity with legacy sequence: Analyzing -> Searching -> Notice(missing_evidence) -> Sentence -> Done
    summary = [(type(ev).__name__, getattr(ev, "kind", None), getattr(ev, "mode", None)) for ev in events]
    assert summary == [
        ("StatusEvent", None, None),
        ("StatusEvent", None, None),
        ("NoticeEvent", "missing_evidence", None),
        ("SentenceEvent", None, None),
        ("DoneEvent", None, "normal"),
    ]
    assert isinstance(events[0], StatusEvent) and events[0].message == "Analyzing question"
    assert isinstance(events[1], StatusEvent) and events[1].message.startswith("Searching ")
    assert isinstance(events[2], NoticeEvent) and "MSFT FY2025" in events[2].missing
    assert isinstance(events[3], SentenceEvent) and len(events[3].citations) == 1
    assert isinstance(events[4], DoneEvent) and events[4].cached is False

    # Also test full multi-filing evidence with both c_aapl & c_msft (0 missing_targets)
    async def _full_retriever(sq: SubQuery, _sc: AccessScope) -> list[Any]:
        return [c_aapl] if sq.ticker == "AAPL" else [c_msft]

    async def _full_tokens(_attempt: int, _q: str, _chunks: list[Any]):
        yield "Apple net sales were $416,161 million and Microsoft revenue was $281,724 million [P1] [P2]."

    full_events = [
        ev
        async for ev in run_chat_graph(
            "Compare Apple and Microsoft revenue in 2025",
            scope=scope,
            retriever=_full_retriever,
            token_stream_factory=_full_tokens,
            override_plan=[
                SubQuery(ticker="AAPL", fiscal_year=2025, query_text="Apple FY2025 revenue"),
                SubQuery(ticker="MSFT", fiscal_year=2025, query_text="Microsoft FY2025 revenue"),
            ],
        )
    ]
    assert [(type(e).__name__, getattr(e, "mode", None)) for e in full_events] == [
        ("StatusEvent", None),
        ("StatusEvent", None),
        ("SentenceEvent", None),
        ("DoneEvent", "normal"),
    ]
    assert isinstance(full_events[2], SentenceEvent) and len(full_events[2].citations) == 2


@pytest.mark.asyncio
async def test_claim_check_uses_versioned_yaml_prompt_and_retry_wrapper() -> None:
    """Gap 2 & 3: claim_check loads prompts/claim_check.v1.yaml and generate/claim_check retry 503->200."""
    sys_p, usr_t = load_claim_check_prompt("v1")
    assert "strict financial filing claim verifier" in sys_p
    assert "{sentence}" in usr_t and "{passages_block}" in usr_t

    async def _no_sleep(_sec: float) -> None:
        return None

    # 503, 503, then 200 on generate_grounded_answer (3 attempts via call_with_retry)
    gen_calls = {"n": 0}
    gen_events: list[RetryEvent] = []

    def _gen_handler(_req: httpx.Request) -> httpx.Response:
        gen_calls["n"] += 1
        if gen_calls["n"] < 3:
            return httpx.Response(503, json={"error": "unavailable"})
        return httpx.Response(
            200,
            json={
                "id": "chatcmpl-retry-ok",
                "model": "gpt-5.4-mini-2026-03-17",
                "choices": [
                    {
                        "finish_reason": "stop",
                        "message": {
                            "role": "assistant",
                            "content": "iPhone net sales were $209,586 million in fiscal 2025 [P1].",
                        },
                    }
                ],
                "usage": {"prompt_tokens": 50, "completion_tokens": 20, "total_tokens": 70},
            },
        )

    chunk = _StubChunk("c1", "iPhone net sales were $209,586 million in fiscal 2025.")
    async with httpx.AsyncClient(transport=httpx.MockTransport(_gen_handler)) as client:
        ans = await generate_grounded_answer(
            "What were Apple's iPhone net sales in fiscal 2025?",
            [chunk],  # type: ignore[list-item]
            http_client=client,
            retry_events=gen_events,
            sleep_fn=_no_sleep,
        )
    assert gen_calls["n"] == 3
    assert len(gen_events) == 2
    assert "209,586" in ans.answer

    # 400 on verify_claim_support fails immediately (1 call, 0 retries)
    claim_calls = {"n": 0}

    def _bad_req(_req: httpx.Request) -> httpx.Response:
        claim_calls["n"] += 1
        return httpx.Response(400, json={"error": "bad request"})

    async with httpx.AsyncClient(transport=httpx.MockTransport(_bad_req)) as bad_client:
        with pytest.raises(NonRetryableProviderError):
            await verify_claim_support(
                "iPhone sales were $209,586 million.",
                [chunk.text],
                is_public_data=True,
                http_client=bad_client,
                sleep_fn=_no_sleep,
            )
    assert claim_calls["n"] == 1


@pytest.mark.asyncio
async def test_evals_run_passes_guarded_langchain_embeddings(monkeypatch: pytest.MonkeyPatch) -> None:
    """Gap 1: evals/run.py passes GuardedOpenAIEmbeddings into search functions when query_vector is None."""
    from types import SimpleNamespace
    from unittest.mock import AsyncMock

    import evals.run as eval_run_mod

    seen_embedders: list[Any] = []

    async def _spy_vector_search(*, session, query, scope, limit, is_public_data, query_embedding, embedding_client=None):
        seen_embedders.append(embedding_client)
        return []

    monkeypatch.setattr(eval_run_mod, "vector_search_chunks", _spy_vector_search)
    fake_sess = SimpleNamespace(execute=AsyncMock())
    await eval_run_mod.evaluate_question(
        q={
            "id": "Q_EMB_TEST",
            "split": "dev",
            "question": "What were Apple's net sales?",
            "evidence": [{"ticker": "AAPL", "accession": "0000320193-25-000079", "page": 23}],
        },
        session=fake_sess,
        ingested_filings={"0000320193-25-000079"},
        mode="retrieval",
        retrieval_method="vector",
        query_vector=None,
    )
    assert len(seen_embedders) == 1
    assert isinstance(seen_embedders[0], GuardedOpenAIEmbeddings)


@pytest.mark.asyncio
async def test_guarded_openai_embeddings_retries_and_caps_total_time(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """GuardedOpenAIEmbeddings retries 5xx/timeout/connect with time cap and stops immediately on 402/429/4xx."""
    monkeypatch.setattr(settings, "OPENAI_BASE_URL", "https://api.openai.com/v1")
    monkeypatch.setattr(settings, "OPENAI_API_KEY", "sk-test")

    async def _no_sleep(_d: float) -> None:
        return None

    # 1. embed_query retries 503 -> 503 -> 200 (3 calls total, 2 retry events)
    q_calls = {"n": 0}
    q_events: list[RetryEvent] = []

    def _q_handler(_req: httpx.Request) -> httpx.Response:
        q_calls["n"] += 1
        if q_calls["n"] < 3:
            return httpx.Response(503, json={"error": "upstream unavailable"})
        return httpx.Response(200, json={"data": [{"index": 0, "embedding": [0.1, 0.9]}]})

    async with httpx.AsyncClient(transport=httpx.MockTransport(_q_handler)) as q_client:
        q_emb = GuardedOpenAIEmbeddings(
            dimensions=2,
            http_client=q_client,
            retry_events=q_events,
            sleep_fn=_no_sleep,
        )
        vec = await q_emb.embed_query("Apple net sales", is_public_data=True)
    assert vec == [0.1, 0.9]
    assert q_calls["n"] == 3
    assert [e.reason for e in q_events] == ["http_503", "http_503"]

    # 2. embed_batch retries ConnectError and ReadTimeout then succeeds
    b_calls = {"n": 0}
    b_events: list[RetryEvent] = []

    def _b_handler(_req: httpx.Request) -> httpx.Response:
        b_calls["n"] += 1
        if b_calls["n"] == 1:
            raise httpx.ConnectError("transient connect drop")
        if b_calls["n"] == 2:
            raise httpx.ReadTimeout("transient read timeout")
        return httpx.Response(
            200,
            json={
                "data": [
                    {"index": 0, "embedding": [0.2, 0.8]},
                    {"index": 1, "embedding": [0.3, 0.7]},
                ]
            },
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(_b_handler)) as b_client:
        b_emb = GuardedOpenAIEmbeddings(
            dimensions=2,
            http_client=b_client,
            retry_events=b_events,
            sleep_fn=_no_sleep,
        )
        vecs = await b_emb.embed_batch(["doc 1", "doc 2"], is_public_data=True)
    assert vecs == [[0.2, 0.8], [0.3, 0.7]]
    assert b_calls["n"] == 3
    assert len(b_events) == 2

    # 3. 402, 429, and 400 stop at once (1 call, 0 retries) on both embed_query and embed_batch
    for code in (402, 429, 400):
        stop_calls = {"n": 0}
        stop_events: list[RetryEvent] = []

        def _stop_handler(
            _req: httpx.Request,
            status_code: int = code,
            counter: dict[str, int] = stop_calls,
        ) -> httpx.Response:
            counter["n"] += 1
            return httpx.Response(status_code, json={"error": f"http {status_code}"})

        async with httpx.AsyncClient(transport=httpx.MockTransport(_stop_handler)) as s_client:
            s_emb = GuardedOpenAIEmbeddings(
                dimensions=2,
                http_client=s_client,
                retry_events=stop_events,
                sleep_fn=_no_sleep,
            )
            with pytest.raises(NonRetryableProviderError) as exc_info:
                await s_emb.embed_query("test", is_public_data=True)
            assert exc_info.value.status_code == code
            assert stop_calls["n"] == 1
            assert stop_events == []

            stop_calls["n"] = 0
            with pytest.raises(NonRetryableProviderError) as exc_batch:
                await s_emb.embed_batch(["test"], is_public_data=True)
            assert exc_batch.value.status_code == code
            assert stop_calls["n"] == 1
            assert stop_events == []

    # 4. Total retry-time cap (deadline_s) aborts retries cleanly
    fake_now = {"t": 0.0}

    async def _advance_sleep(delay: float) -> None:
        fake_now["t"] += delay

    cap_calls = {"n": 0}

    def _always_503(_req: httpx.Request) -> httpx.Response:
        cap_calls["n"] += 1
        return httpx.Response(503, json={"error": "still down"})

    async with httpx.AsyncClient(transport=httpx.MockTransport(_always_503)) as c_client:
        c_emb = GuardedOpenAIEmbeddings(
            dimensions=2,
            http_client=c_client,
            max_retries=5,
            deadline_s=1.0,
            sleep_fn=_advance_sleep,
            clock=lambda: fake_now["t"],
        )
        with pytest.raises(DeadlineExceededError):
            await c_emb.embed_query("deadline test", is_public_data=True)
    assert 2 <= cap_calls["n"] <= 3
    assert fake_now["t"] <= 1.0
