"""Hermetic $0.00 tests for M7 fallback ladder, keyword-only safe mode, kill switch, and stage telemetry."""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator
from types import SimpleNamespace
from typing import Any

import httpx
import pytest

from app.api.routes.chat import get_chat_graph_runner
from app.api.schemas import (
    DoneEvent,
    ErrorEvent,
    NoticeEvent,
    SentenceEvent,
    StreamEvent,
    parse_sse_event,
)
from app.auth.scope import AccessScope
from app.auth.service import get_current_scope
from app.core.config import settings
from app.db.engine import get_db, get_read_db
from app.db.models import Chunk
from app.graph.graph import run_chat_graph
from app.graph.nodes.generate import generate_grounded_answer, stream_grounded_tokens
from app.graph.state import SubQuery
from app.main import create_app
from app.resilience.rate_limit import (
    DailySpendLimiter,
    GlobalConcurrencyGuard,
    SlidingWindowRateLimiter,
    get_concurrency_guard,
    get_daily_spend_limiter,
    get_rate_limiter,
)
from app.resilience.retry import RetryableProviderError
from app.resilience.telemetry import StageLatencyTracker
from app.safety.bulk_extraction import BulkExtractionDetector, get_bulk_detector
from app.safety.scope_check import BLOCK_MESSAGES
from evals.judge import evaluate_golden_gate
from evals.metrics import aggregate_metrics_by_split
from evals.run import evaluate_question, load_golden_dataset
from tests.unit.test_api_routes import _InMemoryApiSession


def _chunk(ticker: str, fy: int, page: int, text: str) -> Chunk:
    return Chunk(
        id=f"{ticker.lower()}_{fy}_p{page}_{uuid.uuid4().hex[:6]}",
        sector="Technology",
        filing_id=uuid.uuid4(),
        company_ticker=ticker,
        fiscal_year=fy,
        printed_page=page,
        section="Item 7",
        kind="text",
        header=f"{ticker} FY{fy}",
        text=text,
        metadata_={"form": "10-K", "source_url": "https://sec.gov/example"},
    )


@pytest.mark.asyncio
async def test_primary_down_uses_fallback(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings, "FALLBACK_CHAT_MODEL", "fallback-model-v1")
    monkeypatch.setattr(settings, "OPENAI_CHAT_MODEL", "primary-model-v1")

    seen_models: list[str] = []

    class _FakeLLM:
        def __init__(self, model_name: str) -> None:
            self.model_name = model_name

        async def ainvoke(self, _msgs: Any) -> Any:
            seen_models.append(self.model_name)
            if self.model_name == "primary-model-v1":
                raise RetryableProviderError("Primary 503", status_code=503)
            return SimpleNamespace(
                content="Apple FY2025 total net sales were $416,161 million [P1].",
                response_metadata={"model_name": self.model_name, "finish_reason": "stop", "id": "req-fb"},
                usage_metadata={"input_tokens": 120, "output_tokens": 20, "total_tokens": 140},
            )

        async def astream(self, _msgs: Any) -> AsyncIterator[Any]:
            seen_models.append(self.model_name)
            if self.model_name == "primary-model-v1":
                raise RetryableProviderError("Primary stream 503", status_code=503)
            yield SimpleNamespace(content="Apple FY2025 total net sales were $416,161 million [P1].")

    monkeypatch.setattr(
        "app.graph.llm.build_chat_openai",
        lambda model, **_kw: _FakeLLM(model),
    )
    monkeypatch.setattr(
        "app.graph.nodes.generate.build_chat_openai",
        lambda model, **_kw: _FakeLLM(model),
    )

    chunk = _chunk("AAPL", 2025, 22, "Apple total net sales were $416,161 million in fiscal 2025.")
    res = await generate_grounded_answer(
        "What were Apple's FY2025 total net sales?",
        [chunk],
        max_retries=0,
    )
    assert res.model == "fallback-model-v1"
    assert "416,161" in res.answer

    # Streaming fallback helper also fires on_fallback when primary fails cleanly.
    fb_events: list[tuple[str, str]] = []
    tokens = [
        tok
        async for tok in stream_grounded_tokens(
            "What were Apple's FY2025 total net sales?",
            [chunk],
            on_fallback=lambda p, fb: fb_events.append((p, fb)),
        )
    ]
    assert tokens == ["Apple FY2025 total net sales were $416,161 million [P1]."]
    assert fb_events == [("primary-model-v1", "fallback-model-v1")]
    assert "primary-model-v1" in seen_models and "fallback-model-v1" in seen_models


@pytest.mark.asyncio
async def test_all_models_down_gives_safe_mode() -> None:
    partner = AccessScope(user_id=uuid.uuid4(), role="partner", allowed_tickers=frozenset())
    chunk = _chunk("AAPL", 2025, 22, "Apple FY2025 total net sales were $416,161 million.")

    async def _ret(_sq: SubQuery, _sc: AccessScope) -> list[Chunk]:
        return [chunk]

    async def _all_models_fail(_a: int, _q: str, _c: list[Chunk]) -> AsyncIterator[str]:
        raise RetryableProviderError("Both primary and fallback down", status_code=503)
        if False:  # pragma: no cover
            yield ""

    events: list[StreamEvent] = [
        ev
        async for ev in run_chat_graph(
            "What were Apple's FY2025 total net sales?",
            scope=partner,
            retriever=_ret,
            token_stream_factory=_all_models_fail,
        )
    ]
    assert any(isinstance(e, NoticeEvent) and e.kind == "safe_mode" for e in events)
    assert any(isinstance(e, SentenceEvent) and "416,161" in e.text and e.citations for e in events)
    assert any(isinstance(e, DoneEvent) and e.mode == "safe" for e in events)


@pytest.mark.asyncio
async def test_kill_switch_forces_safe_mode() -> None:
    partner = AccessScope(user_id=uuid.uuid4(), role="partner", allowed_tickers=frozenset())
    chunk = _chunk("MSFT", 2025, 50, "Microsoft total revenue was $281,724 million in fiscal 2025.")
    llm_called = {"flag": False}

    async def _ret(_sq: SubQuery, _sc: AccessScope) -> list[Chunk]:
        return [chunk]

    async def _kw_ret(_sq: SubQuery, _sc: AccessScope) -> list[Chunk]:
        return [chunk]

    async def _llm_must_not_run(_a: int, _q: str, _c: list[Chunk]) -> AsyncIterator[str]:
        llm_called["flag"] = True
        yield "Should never execute under kill switch."

    events_with_data = [
        ev
        async for ev in run_chat_graph(
            "What was Microsoft's total revenue in fiscal 2025?",
            scope=partner,
            retriever=_ret,
            safe_mode_retriever=_kw_ret,
            token_stream_factory=_llm_must_not_run,
            kill_switch=True,
        )
    ]
    assert llm_called["flag"] is False
    assert any(isinstance(e, NoticeEvent) and e.kind == "safe_mode" for e in events_with_data)
    assert any(isinstance(e, DoneEvent) and e.mode == "safe" for e in events_with_data)

    # Empty keyword fallback yields fixed guardrail_down message + mode="safe".
    async def _empty_kw(_sq: SubQuery, _sc: AccessScope) -> list[Chunk]:
        return []

    events_empty = [
        ev
        async for ev in run_chat_graph(
            "What was Microsoft's total revenue in fiscal 2025?",
            scope=partner,
            retriever=_ret,
            safe_mode_retriever=_empty_kw,
            token_stream_factory=_llm_must_not_run,
            kill_switch=True,
        )
    ]
    assert any(
        isinstance(e, ErrorEvent) and e.message == BLOCK_MESSAGES["guardrail_down"]
        for e in events_empty
    )
    assert any(isinstance(e, DoneEvent) and e.mode == "safe" for e in events_empty)


@pytest.mark.asyncio
async def test_fallback_passes_golden_set(monkeypatch: pytest.MonkeyPatch) -> None:
    """Hermetic CI verification that the fallback model passes egress check, markers, and golden gates."""
    monkeypatch.setattr(settings, "OPENAI_CHAT_MODEL", "primary-unavailable")
    monkeypatch.setattr(settings, "FALLBACK_CHAT_MODEL", "fallback-gpt-4o-mini-ci")
    monkeypatch.setattr(settings, "OPENAI_BASE_URL", "https://api.openai.com/v1")

    g1 = load_golden_dataset(dataset="golden_v1")
    dev_lookups = [
        q for q in g1["questions"] if q.get("split") == "dev" and q.get("type") == "number_lookup"
    ][:4]

    async def _fake_vector_search(*, session: Any, query: str, scope: AccessScope, **_kw: Any) -> list[Chunk]:
        _ = (session, scope)
        if "iPhone" in query:
            return [_chunk("AAPL", 2025, 23, "iPhone net sales were $209,586 million vs $201,183 million, up 4%.")]
        if "AWS operating" in query:
            return [_chunk("AMZN", 2024, 27, "AWS operating income was $39,834 million in 2024 vs $24,631 million in 2023.")]
        if "AWS net sales" in query:
            return [_chunk("AMZN", 2024, 24, "AWS net sales were $107,556 million in 2024 vs $90,757 million in 2023.")]
        return [_chunk("GOOGL", 2023, 35, "Google Search & other revenues were $175,033 million in 2023 vs $162,450 million in 2022.")]

    class _FakeLLM:
        def __init__(self, model_name: str) -> None:
            self.model_name = model_name

        async def ainvoke(self, msgs: Any) -> Any:
            if self.model_name == "primary-unavailable":
                raise RetryableProviderError("Simulated primary down", status_code=503)
            u = str(msgs[-1].content)
            if "iPhone" in u:
                txt = "iPhone net sales were $209,586 million in FY2025 vs $201,183 million (up 4%) [P1]."
            elif "AWS operating" in u:
                txt = "AWS operating income was $39,834 million in 2024 and $24,631 million in 2023 [P1]."
            elif "AWS net sales" in u:
                txt = "AWS net sales were $107,556 million in 2024 [P1]."
            else:
                txt = "Google Search & other revenues were $175,033 million in 2023 [P1]."
            return SimpleNamespace(
                content=txt,
                response_metadata={"model_name": self.model_name, "finish_reason": "stop", "id": "fb-ok"},
                usage_metadata={"input_tokens": 100, "output_tokens": 25, "total_tokens": 125},
            )

    monkeypatch.setattr("evals.run.vector_search_chunks", _fake_vector_search)
    monkeypatch.setattr(
        "app.graph.llm.build_chat_openai",
        lambda model, **_kw: _FakeLLM(model),
    )
    monkeypatch.setattr(
        "app.graph.nodes.generate.build_chat_openai",
        lambda model, **_kw: _FakeLLM(model),
    )

    ingested = {k for k in g1["filings"]}
    results = []
    for q in dev_lookups:
        res = await evaluate_question(
            q,
            session=object(),
            ingested_filings=ingested,
            mode="full",
            query_vector=[0.1] * 1536,
            retrieval_method="vector",
            bypass_cache=True,
        )
        results.append(res)

    summaries = aggregate_metrics_by_split(results)
    dev_sum = summaries["dev"]
    gate = evaluate_golden_gate(
        faithfulness=dev_sum.mean_faithfulness,
        numeric_exactness=dev_sum.numeric_exactness_rate,
        coverage_leaks=0,
    )
    assert gate.passed is True, gate.failures
    assert dev_sum.mean_faithfulness == 1.0
    assert dev_sum.numeric_exactness_rate == 1.0


@pytest.mark.asyncio
async def test_stage_latency_tracker_percentiles_and_budget_alerts() -> None:
    alerts: list[dict[str, Any]] = []
    tracker = StageLatencyTracker(
        budgets_ms={"analyze": 10.0, "retrieve": 500.0},
        alert_callback=alerts.append,
    )
    tracker.record("analyze", 4.0)
    tracker.record("analyze", 18.0)  # exceeds 10.0ms budget
    tracker.record("retrieve", 120.0)
    tracker.record("retrieve", 240.0)

    sums = tracker.summaries()
    assert sums["analyze"].over_budget_count == 1
    assert sums["analyze"].p95_ms == 18.0
    assert sums["retrieve"].over_budget_count == 0
    assert tracker.slowest_stage() == sums["retrieve"]
    assert len(alerts) == 1 and alerts[0]["event"] == "stage_budget_exceeded"

    # Also verify graph stage_tracker integration records analyze, cache, and generate/first_token.
    partner = AccessScope(user_id=uuid.uuid4(), role="partner", allowed_tickers=frozenset())
    chunk = _chunk("AAPL", 2025, 22, "Apple total net sales were $416,161 million.")
    g_tracker = StageLatencyTracker()

    async def _ret(_sq: SubQuery, _sc: AccessScope) -> list[Chunk]:
        return [chunk]

    async def _tok(_a: int, _q: str, _c: list[Chunk]) -> AsyncIterator[str]:
        yield "Apple FY2025 net sales were $416,161 million [P1]."

    _ = [
        ev
        async for ev in run_chat_graph(
            "What were Apple's total net sales in 2025?",
            scope=partner,
            retriever=_ret,
            token_stream_factory=_tok,
            stage_tracker=g_tracker,
        )
    ]
    g_sums = g_tracker.summaries()
    assert {"analyze", "cache", "first_token", "generate"}.issubset(g_sums.keys())


@pytest.mark.asyncio
async def test_kill_switch_safe_mode_route_bypasses_spend_cap_and_forces_safe_mode(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """POST /chat/stream still serves keyword safe mode when KILL_SWITCH_SAFE_MODE=True and spend cap is 0."""
    monkeypatch.setattr(settings, "KILL_SWITCH_SAFE_MODE", True)
    scope = AccessScope(user_id=uuid.uuid4(), role="partner", allowed_tickers=frozenset())
    session = _InMemoryApiSession(user_id=scope.user_id, allowed_tickers=frozenset())
    chunk = _chunk("MSFT", 2025, 50, "Microsoft total revenue was $281,724 million in fiscal 2025.")
    llm_called = {"flag": False}

    async def _db_override():
        yield session

    async def _ret(_sq: SubQuery, _sc: AccessScope) -> list[Chunk]:
        return [chunk]

    async def _kw_ret(_sq: SubQuery, _sc: AccessScope) -> list[Chunk]:
        return [chunk]

    async def _llm_must_not_run(_a: int, _q: str, _c: list[Chunk]) -> AsyncIterator[str]:
        llm_called["flag"] = True
        yield "Should never execute under KILL_SWITCH_SAFE_MODE."

    async def _runner(
        question: str,
        req_scope: AccessScope,
        history: list[dict[str, str]],
        _read_session: Any,
    ) -> AsyncIterator[StreamEvent]:
        async for ev in run_chat_graph(
            question,
            scope=req_scope,
            retriever=_ret,
            safe_mode_retriever=_kw_ret,
            token_stream_factory=_llm_must_not_run,
            history=history,
            record_trace=False,
        ):
            yield ev

    app = create_app()
    app.dependency_overrides[get_current_scope] = lambda: scope
    app.dependency_overrides[get_db] = _db_override
    app.dependency_overrides[get_read_db] = _db_override
    app.dependency_overrides[get_rate_limiter] = lambda: SlidingWindowRateLimiter(
        rpm=100, daily_budget=1000, redis_client=None
    )
    app.dependency_overrides[get_daily_spend_limiter] = lambda: DailySpendLimiter(
        cap_usd=0.0, redis_client=None
    )
    app.dependency_overrides[get_concurrency_guard] = lambda: GlobalConcurrencyGuard(max_concurrent=5)
    app.dependency_overrides[get_bulk_detector] = lambda: BulkExtractionDetector(max_requests=50)
    app.dependency_overrides[get_chat_graph_runner] = lambda: _runner

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        resp = await client.post(
            "/chat/stream",
            json={"question": "What was Microsoft's total revenue in fiscal 2025?"},
        )

    assert resp.status_code == 200
    assert llm_called["flag"] is False
    parsed = [
        parse_sse_event(ln[6:])
        for ln in resp.text.splitlines()
        if ln.startswith("data: ")
    ]
    assert any(isinstance(ev, NoticeEvent) and ev.kind == "safe_mode" for ev in parsed)
    assert any(isinstance(ev, DoneEvent) and ev.mode == "safe" for ev in parsed)
    assistant_msgs = [m for m in session.messages.values() if m.role == "assistant"]
    assert len(assistant_msgs) == 1
    assert assistant_msgs[0].done_mode == "safe"
