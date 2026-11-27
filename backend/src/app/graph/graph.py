"""End-to-end async Footnote chat workflow implemented with LangGraph StateGraph + Send (§5, §17)."""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import AsyncIterator, Awaitable, Callable, Sequence
from contextlib import AbstractAsyncContextManager, AsyncExitStack
from dataclasses import dataclass
from typing import Any

import httpx
from langgraph.config import get_stream_writer
from langgraph.graph import END, START, StateGraph
from langgraph.graph.state import CompiledStateGraph
from langgraph.types import Send
from pydantic import BaseModel, ConfigDict, SkipValidation
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.schemas import (
    CitationPayload,
    ClarifyEvent,
    DoneEvent,
    DoneMode,
    ErrorEvent,
    IdkEvent,
    NoticeEvent,
    NoticeKind,
    RefusalEvent,
    ResolvedPlanScope,
    SentenceEvent,
    StatusEvent,
    StreamEvent,
)
from app.auth.scope import AccessScope, narrow_scope_for_subquery
from app.cache.answer_cache import (
    AnswerCacheService,
    CachedSentence,
    EquivalenceChecker,
    canonicalize_cache_query,
)
from app.core.config import settings
from app.db.models import Chunk
from app.graph.nodes.analyze import MAX_PLAN_SUB_QUERIES, analyze_question, analyze_question_async
from app.graph.nodes.generate import scan_and_flag_hostile_passages
from app.graph.nodes.merge import merge_subquery_evidence
from app.graph.nodes.retrieve import SubQueryEvidence, SubQueryRetriever, retrieve_for_subquery
from app.graph.state import ChatGraphState, SubQuery
from app.graph.tools import assert_tool_allowed
from app.grounding.citations import format_citation_from_chunk
from app.grounding.stream_validator import (
    ClaimSupportVerifier,
    clean_sentence_for_display,
    stream_validated_sentences,
)
from app.resilience.retry import (
    CircuitBreakerOpenError,
    NonRetryableProviderError,
    RetryableProviderError,
)
from app.resilience.telemetry import StageLatencyTracker
from app.retrieval.context import DEFAULT_CONTEXT_TOKEN_BUDGET, assemble_context
from app.retrieval.rerank import (
    RerankOutcome,
    enforce_access_scope_on_chunks,
    select_balanced_reranked_chunks,
)
from app.safety.scope_check import BLOCK_MESSAGES, ScopeClassifier, format_block_message
from app.tracing.langfuse import record_langfuse_trace

ChunkReranker = Callable[[str, list[Chunk], AccessScope], Awaitable[RerankOutcome]]
SubQueryRewriter = Callable[[str, list[SubQuery]], Awaitable[list[SubQuery]]]
EvidenceLoader = Callable[[list[str], AccessScope, int | None], Awaitable[Sequence[Chunk]]]
TableExpander = Callable[[list[Chunk], AccessScope], Awaitable[list[Chunk]]]
MAX_GRAPH_STEPS: int = 12
logger = logging.getLogger(__name__)


class _RetrieveBranchInput(BaseModel):
    model_config = ConfigDict(arbitrary_types_allowed=True)

    sub_query: SubQuery
    sub_query_idx: int
    scope: SkipValidation[AccessScope]
    filing_types: tuple[str, ...] = ()
    bypass_cache: bool = False
    has_override_plan: bool = False


def validate_subquery_plan(sub_queries: list[SubQuery], *, max_cap: int = MAX_PLAN_SUB_QUERIES) -> None:
    """Reject plans exceeding the Part B3/B4 sub-query cap."""
    if len(sub_queries) > max_cap:
        raise ValueError(
            f"Sub-query plan size {len(sub_queries)} exceeds MAX_PLAN_SUB_QUERIES={max_cap}."
        )


def _chunk_to_citation_payload(chunk: Any) -> CitationPayload:
    meta = getattr(chunk, "metadata_", None) if hasattr(chunk, "metadata_") else None
    meta_dict = meta if isinstance(meta, dict) else {}
    ticker = str(getattr(chunk, "company_ticker", meta_dict.get("company_ticker", "")) or "")
    form = str(meta_dict.get("form", "10-K"))
    fy = int(getattr(chunk, "fiscal_year", meta_dict.get("fiscal_year", 0)) or 0)
    page = int(getattr(chunk, "printed_page", meta_dict.get("printed_page", 0)) or 0)
    section = str(getattr(chunk, "section", meta_dict.get("section", "")) or "")
    source_url = str(meta_dict.get("source_url", ""))
    return CitationPayload(
        chunk_id=str(getattr(chunk, "id", "")),
        company=ticker,
        form=form,
        fiscal_year=fy,
        printed_page=page,
        source_url=source_url,
        label=format_citation_from_chunk(chunk),
        section=section,
    )


def _build_retrieval_trace(
    *,
    reason: str,
    ordered_results: Sequence[SubQueryEvidence],
    kept_chunks: Sequence[Any],
    missing_targets: Sequence[str] = (),
    pre_rerank_chunks: Sequence[Any] = (),
) -> dict[str, Any]:
    """Summarize retrieval outcome with counts, scores, and chunk IDs only (zero filing text)."""
    return {
        "reason": reason,
        "missing_targets": list(missing_targets),
        "sub_queries": [
            {
                "ticker": res.sub_query.ticker,
                "fiscal_year": res.sub_query.fiscal_year,
                "count": len(res.chunks),
                "error": res.error,
                "ids": [str(getattr(c, "id", "")) for c in res.chunks],
                "vector_scores": [
                    round(float(s), 6) if (s := getattr(c, "similarity_score", None)) is not None else None
                    for c in res.chunks
                ],
            }
            for res in ordered_results
        ],
        "pre_rerank_count": len(pre_rerank_chunks),
        "kept_count": len(kept_chunks),
        "kept_ids": [str(getattr(c, "id", "")) for c in kept_chunks],
        "kept_scores": [
            {
                "id": str(getattr(c, "id", "")),
                "ticker": str(getattr(c, "company_ticker", "")),
                "fiscal_year": getattr(c, "fiscal_year", None),
                "vector_score": (
                    round(float(vs), 6)
                    if (vs := getattr(c, "similarity_score", None)) is not None
                    else None
                ),
                "rerank_score": (
                    round(float(rs), 6)
                    if (rs := getattr(c, "relevance_score", None)) is not None
                    else None
                ),
            }
            for c in kept_chunks
        ],
    }


def _citation_map_for_chunks(chunks: list[Chunk]) -> dict[str, CitationPayload]:
    mapping: dict[str, CitationPayload] = {}
    for ch in chunks:
        label = format_citation_from_chunk(ch)
        if label not in mapping:
            mapping[label] = _chunk_to_citation_payload(ch)
    return mapping


def _format_subquery_targets(sub_queries: Sequence[SubQuery]) -> list[str]:
    return [
        f"{sq.ticker} FY{sq.fiscal_year}".strip() if sq.fiscal_year else sq.ticker
        for sq in sub_queries
    ]


def _find_rerank_dropped_targets(
    planned: Sequence[SubQuery],
    pre_chunks: Sequence[Chunk],
    post_chunks: Sequence[Chunk],
) -> list[str]:
    dropped: list[str] = []
    for sq in planned:
        ticker_upper = sq.ticker.upper()
        had_pre = any(
            str(c.company_ticker).upper() == ticker_upper
            and (sq.fiscal_year is None or c.fiscal_year == sq.fiscal_year)
            for c in pre_chunks
        )
        has_post = any(
            str(c.company_ticker).upper() == ticker_upper
            and (sq.fiscal_year is None or c.fiscal_year == sq.fiscal_year)
            for c in post_chunks
        )
        if had_pre and not has_post:
            lbl = f"{sq.ticker} FY{sq.fiscal_year}".strip() if sq.fiscal_year else sq.ticker
            if lbl not in dropped:
                dropped.append(lbl)
    return dropped


def _validation_short_reason(ev: Any) -> str:
    raw_reason = ev.failure_reason or ""
    if raw_reason == "ungrounded_number":
        return "ungrounded number"
    if raw_reason == "missing_citation" or raw_reason.startswith("invalid_citation"):
        return "missing citation"
    if raw_reason.startswith("wrong_fiscal_year"):
        return "fiscal year mismatch"
    if ev.claim_check_ms is not None:
        return "claim support check"
    return "verification check"


def _ordered_subquery_results(
    subquery_results: Sequence[tuple[int, SubQueryEvidence]],
) -> list[SubQueryEvidence]:
    return [item[1] for item in sorted(subquery_results, key=lambda pair: pair[0])]


def _emit_incomplete_cap(
    writer: Callable[[Any], None],
    *,
    kind: NoticeKind,
    message: str,
    trace_id: str | None = None,
) -> None:
    writer(NoticeEvent(kind=kind, message=message))
    writer(DoneEvent(cached=False, mode="fallback", trace_id=trace_id))


def _emit_empty_retrieval_idk(
    writer: Callable[[Any], None],
    *,
    reason: str,
    block_key: str,
    suggestion: str,
    ordered_results: Sequence[SubQueryEvidence],
    missing_targets: Sequence[str],
    pre_rerank_chunks: Sequence[Any] = (),
    on_retrieval_trace: Callable[[dict[str, Any]], None] | None = None,
) -> None:
    if on_retrieval_trace is not None:
        on_retrieval_trace(
            _build_retrieval_trace(
                reason=reason,
                ordered_results=ordered_results,
                kept_chunks=[],
                missing_targets=missing_targets,
                pre_rerank_chunks=pre_rerank_chunks,
            )
        )
    target_label = ", ".join(missing_targets) if missing_targets else "covered"
    writer(
        IdkEvent(
            message=format_block_message(block_key, targets=target_label),
            suggestion=suggestion,
        )
    )
    writer(DoneEvent(cached=False, mode="normal", trace_id=None))


def _emit_missing_evidence_notice(
    writer: Callable[[Any], None],
    *,
    reason: str,
    message_prefix: str,
    ordered_results: Sequence[SubQueryEvidence],
    kept_chunks: Sequence[Any],
    missing_targets: list[str],
    pre_rerank_chunks: Sequence[Any] = (),
    on_retrieval_trace: Callable[[dict[str, Any]], None] | None = None,
) -> None:
    if on_retrieval_trace is not None:
        on_retrieval_trace(
            _build_retrieval_trace(
                reason=reason,
                ordered_results=ordered_results,
                kept_chunks=kept_chunks,
                missing_targets=missing_targets,
                pre_rerank_chunks=pre_rerank_chunks,
            )
        )
    writer(
        NoticeEvent(
            kind="missing_evidence",
            message=f"{message_prefix}: {', '.join(missing_targets)}.",
            missing=missing_targets,
        )
    )


def _warn_rerank_dropped_targets(
    writer: Callable[[Any], None],
    *,
    planned_sub_queries: Sequence[SubQuery],
    pre_chunks: Sequence[Chunk],
    post_chunks: Sequence[Chunk],
    ordered_results: Sequence[SubQueryEvidence],
    on_retrieval_trace: Callable[[dict[str, Any]], None] | None = None,
) -> None:
    if len(planned_sub_queries) <= 1:
        return
    dropped = _find_rerank_dropped_targets(planned_sub_queries, pre_chunks, post_chunks)
    if dropped:
        _emit_missing_evidence_notice(
            writer,
            reason="rerank_target_dropped",
            message_prefix="Missing evidence after relevance filtering for",
            ordered_results=ordered_results,
            kept_chunks=post_chunks,
            missing_targets=dropped,
            pre_rerank_chunks=pre_chunks,
            on_retrieval_trace=on_retrieval_trace,
        )


def _emit_validation_notice(
    writer: Callable[[Any], None],
    ev: Any,
    verified_figures: Sequence[str],
    on_validation_trace: Callable[[dict[str, Any]], None] | None,
) -> None:
    gate_name = "claim_verifier" if ev.claim_check_ms is not None else "stream_validator"
    combined_verified = list(verified_figures)
    for fig in ev.grounded_figures:
        if fig not in combined_verified:
            combined_verified.append(fig)
    if on_validation_trace is not None:
        on_validation_trace(
            {
                "event": "notice",
                "validation_gate": gate_name,
                "notice_kind": ev.notice_kind,
                "failure_reason": ev.failure_reason,
                "unverified_numbers": list(ev.unverified_numbers),
                "retried": ev.retried,
                "claim_check_ms": ev.claim_check_ms,
                "sentence": ev.withheld_sentence,
                "generated_text": ev.generated_text,
                "computed_facts": list(ev.computed_facts),
                "verified_figures": combined_verified,
            }
        )
    if ev.notice_kind == "guardrail_down":
        writer(ErrorEvent(code="guardrail_down", message=ev.text))
    else:
        writer(
            NoticeEvent(
                kind="withheld",
                message=ev.text,
                withheld_count=1,
                reason=_validation_short_reason(ev),
                verified_figures=combined_verified,
            )
        )


def _emit_safe_mode_from_chunks(
    writer: Callable[[Any], None],
    *,
    chunks: list[Chunk],
    scope: AccessScope,
    reason_msg: str,
) -> None:
    scoped = (
        enforce_access_scope_on_chunks(chunks, scope=scope, context_label="safe_mode")
        if chunks
        else []
    )
    if not scoped:
        writer(ErrorEvent(code="guardrail_down", message=BLOCK_MESSAGES["guardrail_down"]))
        writer(DoneEvent(cached=False, mode="safe", trace_id=None))
        return

    writer(NoticeEvent(kind="safe_mode", message=reason_msg))
    cit_map = _citation_map_for_chunks(scoped)
    for ch in scoped[:4]:
        label = format_citation_from_chunk(ch)
        snippet = " ".join((ch.text or "").split())[:220]
        payloads = [cit_map[label]] if label in cit_map else []
        writer(SentenceEvent(text=f"{ch.header or ch.company_ticker}: {snippet}.", citations=payloads))
    writer(DoneEvent(cached=False, mode="safe", trace_id=None))


async def _expand_table_chunks(
    chunks: list[Chunk],
    *,
    scope: AccessScope,
    table_expander: TableExpander,
) -> list[Chunk]:
    assert_tool_allowed("expand_table_parts")
    # Preserve rank scores so contiguous sibling table parts stay together under ordering.
    base_score_by_group: dict[tuple[Any, str], float] = {}
    ticker_order: list[str] = []
    by_ticker: dict[str, list[Chunk]] = {}
    for ch in chunks:
        tkr = str(getattr(ch, "company_ticker", "") or "").upper()
        if tkr not in by_ticker:
            ticker_order.append(tkr)
            by_ticker[tkr] = []
        by_ticker[tkr].append(ch)
        tg = getattr(ch, "table_group", None)
        fid = getattr(ch, "filing_id", None)
        sc_val = getattr(ch, "relevance_score", None)
        if sc_val is None:
            sc_val = getattr(ch, "similarity_score", None)
        if tg and sc_val is not None:
            gkey = (fid, str(tg))
            if gkey not in base_score_by_group:
                base_score_by_group[gkey] = float(sc_val)

    async def _expand_one_ticker(tkr: str) -> list[Chunk]:
        sub_scope = narrow_scope_for_subquery(scope, tkr) if tkr else scope
        exp_part = list(await table_expander(by_ticker[tkr], sub_scope))
        for idx_p, pch in enumerate(exp_part):
            tg = getattr(pch, "table_group", None)
            fid = getattr(pch, "filing_id", None)
            if (
                tg
                and getattr(pch, "relevance_score", None) is None
                and (fid, str(tg)) in base_score_by_group
            ):
                # Slight decrement preserves ascending table_part ordering under descending score sort.
                pch.relevance_score = base_score_by_group[(fid, str(tg))] - (idx_p * 1e-6)
        return exp_part

    per_ticker_parts = (
        await asyncio.gather(*(_expand_one_ticker(tkr) for tkr in ticker_order))
        if len(ticker_order) > 1
        else [await _expand_one_ticker(tkr) for tkr in ticker_order]
    )
    merged: list[Chunk] = []
    for exp_part in per_ticker_parts:
        merged.extend(exp_part)
    return merged


@dataclass(frozen=True)
class _ChatGraphNodes:
    """Bound LangGraph node handlers sharing injected request/graph dependencies."""

    retriever: SubQueryRetriever
    token_stream_factory: Callable[[int, str, list[Chunk]], AsyncIterator[str]]
    claim_verifier: ClaimSupportVerifier | None
    reranker: ChunkReranker | None
    cache_service: AnswerCacheService | None
    cache_embedder: Any | None
    semantic_equivalence_checker: EquivalenceChecker | None
    cache_session: AsyncSession | None
    cache_write_session: AsyncSession | None
    cache_read_session_factory: Callable[[], AbstractAsyncContextManager[AsyncSession]] | None
    cache_write_session_factory: Callable[[], AbstractAsyncContextManager[AsyncSession]] | None
    safe_mode_retriever: SubQueryRetriever | None
    stage_tracker: StageLatencyTracker | None
    scope_classifier: ScopeClassifier | None
    subquery_rewriter: SubQueryRewriter | None
    evidence_loader: EvidenceLoader | None
    table_expander: TableExpander | None
    on_validation_trace: Callable[[dict[str, Any]], None] | None
    on_retrieval_trace: Callable[[dict[str, Any]], None] | None
    on_final_chunks: Callable[[list[Chunk]], None] | None
    http_client: httpx.AsyncClient | None
    time_fn: Callable[[], float]

    async def _expand_and_budget_final_chunks(
        self,
        chunks: list[Chunk],
        *,
        scope: AccessScope,
        token_budget: int | None,
    ) -> list[Chunk]:
        if not chunks:
            return []
        expanded = (
            await _expand_table_chunks(chunks, scope=scope, table_expander=self.table_expander)
            if self.table_expander is not None
            else chunks
        )
        final_budgeted = assemble_context(
            expanded,
            scope=scope,
            token_budget=token_budget if token_budget is not None else DEFAULT_CONTEXT_TOKEN_BUDGET,
        )
        if self.on_final_chunks is not None:
            self.on_final_chunks(list(final_budgeted))
        return final_budgeted

    def _is_time_exceeded(self, state: ChatGraphState) -> bool:
        return state.max_seconds is not None and (self.time_fn() - state.t_start) > state.max_seconds

    def _is_kill_switch_active(self, state: ChatGraphState) -> bool:
        return settings.KILL_SWITCH_SAFE_MODE if state.kill_switch is None else state.kill_switch

    def _record_stage(self, stage: str, started_s: float) -> None:
        if self.stage_tracker is not None:
            self.stage_tracker.record(stage, (self.time_fn() - started_s) * 1000.0)

    def _can_use_evidence_cache(self, *, bypass_cache: bool, has_override_plan: bool) -> bool:
        return (
            self.cache_service is not None
            and self.cache_service.evidence_cache_enabled
            and not bypass_cache
            and not has_override_plan
            and self.reranker is not None
        )

    async def analyze_node(self, state: ChatGraphState) -> dict[str, Any]:
        t0 = self.time_fn()
        writer = get_stream_writer()
        writer(StatusEvent(message="Analyzing question"))
        assert_tool_allowed("scope_classify")
        analyzed = (
            await analyze_question_async(
                state.question,
                scope=state.scope,
                history=state.history,
                latest_fy_by_ticker=state.latest_fy_by_ticker,
                available_forms_by_ticker=state.available_forms_by_ticker,
                scope_classifier=self.scope_classifier,
            )
            if self.scope_classifier is not None
            else analyze_question(
                state.question,
                scope=state.scope,
                history=state.history,
                latest_fy_by_ticker=state.latest_fy_by_ticker,
                available_forms_by_ticker=state.available_forms_by_ticker,
            )
        )
        self._record_stage("analyze", t0)
        if analyzed.status == "refusal":
            writer(
                RefusalEvent(
                    kind="out_of_scope",
                    message=analyzed.message or BLOCK_MESSAGES["stock_pick"],
                )
            )
            writer(DoneEvent(cached=False, mode="normal", trace_id=None))
            return {"analyzed": analyzed, "terminal_emitted": True}
        if analyzed.status == "clarify":
            clarify_companies = (
                sorted(state.scope.allowed_tickers)
                if (not state.scope.is_unrestricted and state.scope.allowed_tickers)
                else sorted(analyzed.resolved_tickers or ("AAPL", "AMZN", "GOOGL", "MSFT", "NVDA"))
            )
            clarify_fys = (
                sorted(analyzed.resolved_fiscal_years)
                if analyzed.resolved_fiscal_years
                else [2021, 2022, 2023, 2024, 2025]
            )
            writer(
                ClarifyEvent(
                    question=analyzed.message or "Which company and fiscal year?",
                    companies=clarify_companies,
                    fiscal_years=clarify_fys,
                )
            )
            writer(DoneEvent(cached=False, mode="normal", trace_id=None))
            return {"analyzed": analyzed, "terminal_emitted": True}
        if analyzed.status in ("absent", "dont_know_period"):
            writer(IdkEvent(message=analyzed.message or BLOCK_MESSAGES["absent"]))
            writer(DoneEvent(cached=False, mode="normal", trace_id=None))
            return {"analyzed": analyzed, "terminal_emitted": True}
        return {"analyzed": analyzed, "terminal_emitted": False}

    def route_after_analyze(self, state: ChatGraphState) -> str:
        if state.terminal_emitted:
            return "end"
        if self._is_kill_switch_active(state):
            return "safe_mode"
        return "cache_lookup"

    async def _lookup_semantic_cached(
        self,
        state: ChatGraphState,
        analyzed: Any,
    ) -> tuple[Any, list[float] | None]:
        assert self.cache_service is not None and self.cache_embedder is not None
        raw_cache_q = analyzed.rewritten_question or analyzed.original_question
        topic_text = canonicalize_cache_query(raw_cache_q, analyzed)
        try:
            q_vec = await self.cache_embedder.embed_query(
                topic_text,
                is_public_data=state.is_public_data,
            )
        except Exception:  # noqa: BLE001
            self.cache_service.record_semantic_error()
            return None, None
        if q_vec is None:
            return None, None

        if self.cache_read_session_factory is not None:
            async with AsyncExitStack() as stack:
                c_read = await stack.enter_async_context(self.cache_read_session_factory())
                c_write = (
                    await stack.enter_async_context(self.cache_write_session_factory())
                    if self.cache_write_session_factory is not None
                    else self.cache_write_session
                )
                cached = await self.cache_service.lookup_semantic(
                    scope=state.scope,
                    analyzed=analyzed,
                    query_embedding=q_vec,
                    bypass_cache=state.bypass_cache,
                    session=c_read,
                    write_session=c_write,
                    equivalence_checker=self.semantic_equivalence_checker,
                )
        else:
            cached = await self.cache_service.lookup_semantic(
                scope=state.scope,
                analyzed=analyzed,
                query_embedding=q_vec,
                bypass_cache=state.bypass_cache,
                session=self.cache_session,
                write_session=self.cache_write_session,
                equivalence_checker=self.semantic_equivalence_checker,
            )
        return cached, q_vec

    async def _emit_cached_hit(
        self,
        state: ChatGraphState,
        analyzed: Any,
        cached: Any,
    ) -> dict[str, Any]:
        assert self.cache_service is not None
        trace_id: str | None = None
        if state.record_trace and state.is_public_data:
            trace_id = await record_langfuse_trace(
                analyzed.original_question,
                " ".join(cs.text for cs in cached.sentences),
                model=self.cache_service.model_version,
                latency_ms=(self.time_fn() - state.t_start) * 1000.0,
                is_public_data=state.is_public_data,
                rewritten_question=analyzed.rewritten_question,
                http_client=self.http_client,
                metadata={
                    "cache_hit": True,
                    "cache_layer": cached.layer,
                    "cache_similarity": cached.similarity,
                    "scope_key": self.cache_service.scope_key_for(state.scope, analyzed),
                },
            )
        writer = get_stream_writer()
        for cs in cached.sentences:
            cit_models = [CitationPayload.model_validate(c) for c in cs.citations]
            writer(SentenceEvent(text=cs.text, citations=cit_models))
        writer(DoneEvent(cached=True, mode="normal", trace_id=trace_id))
        return {"terminal_emitted": True, "cache_hit_layer": cached.layer}

    async def cache_lookup_node(self, state: ChatGraphState) -> dict[str, Any]:
        t0 = self.time_fn()
        analyzed = state.analyzed
        if self.cache_service is None or analyzed is None or state.override_plan is not None:
            self._record_stage("cache", t0)
            return {"terminal_emitted": False}

        # Tier 1: Exact Redis match first ($0, 0 embed calls on hit).
        cached = await self.cache_service.lookup_exact(
            scope=state.scope,
            analyzed=analyzed,
            bypass_cache=state.bypass_cache,
        )
        # Tier 2: Semantic pgvector lookup runs ONLY on an exact-cache miss.
        q_vec: list[float] | None = None
        if (
            cached is None
            and not state.bypass_cache
            and self.cache_service.semantic_enabled
            and self.cache_embedder is not None
            and state.is_public_data
        ):
            cached, q_vec = await self._lookup_semantic_cached(state, analyzed)

        self._record_stage("cache", t0)
        if cached is None:
            extra_out = dict(state.extra)
            if q_vec is not None:
                extra_out["_query_embedding"] = q_vec
            return {"terminal_emitted": False, "extra": extra_out}
        return await self._emit_cached_hit(state, analyzed, cached)

    def route_after_cache(self, state: ChatGraphState) -> str:
        return "end" if state.terminal_emitted else "plan"

    async def safe_mode_node(self, state: ChatGraphState) -> dict[str, Any]:
        analyzed = state.analyzed
        assert analyzed is not None
        writer = get_stream_writer()
        kw_retriever = self.safe_mode_retriever or self.retriever
        safe_chunks: list[Chunk] = []
        for sq in analyzed.sub_queries[:MAX_PLAN_SUB_QUERIES]:
            ev = await retrieve_for_subquery(sq, scope=state.scope, retriever=kw_retriever)
            safe_chunks.extend(ev.chunks)
        _emit_safe_mode_from_chunks(
            writer,
            chunks=safe_chunks,
            scope=state.scope,
            reason_msg="Kill switch active; serving keyword-only safe-mode passages.",
        )
        return {"terminal_emitted": True, "safe_mode_used": True}

    async def _maybe_rewrite_subqueries(
        self,
        state: ChatGraphState,
        analyzed: Any,
        sub_queries: list[SubQuery],
    ) -> list[SubQuery]:
        if state.override_plan is not None or self.subquery_rewriter is None or not sub_queries:
            return sub_queries
        if (
            self._can_use_evidence_cache(bypass_cache=state.bypass_cache, has_override_plan=False)
            and self.evidence_loader is not None
        ):
            assert self.cache_service is not None
            all_cached = all(
                [
                    await self.cache_service.has_evidence(
                        scope=state.scope,
                        sub_query=sq,
                        filing_types=analyzed.resolved_filing_types,
                        bypass_cache=state.bypass_cache,
                    )
                    for sq in sub_queries
                ]
            )
            if all_cached:
                return sub_queries
        try:
            rewritten_sqs = await self.subquery_rewriter(
                analyzed.rewritten_question or analyzed.original_question,
                sub_queries,
            )
            if len(rewritten_sqs) == len(sub_queries):
                return list(rewritten_sqs)
        except Exception as exc:  # noqa: BLE001
            logger.warning("subquery_rewriter_skipped error_type=%s", type(exc).__name__)
        return sub_queries

    async def plan_node(self, state: ChatGraphState) -> dict[str, Any]:
        analyzed = state.analyzed
        assert analyzed is not None
        raw_sub_queries = list(
            analyzed.sub_queries if state.override_plan is None else state.override_plan
        )
        sub_queries = await self._maybe_rewrite_subqueries(state, analyzed, raw_sub_queries)
        validate_subquery_plan(sub_queries)

        writer = get_stream_writer()
        tickers_label = ", ".join(analyzed.resolved_tickers) or "filings"
        writer(
            StatusEvent(
                message=f"Searching {tickers_label}",
                scope=ResolvedPlanScope(
                    tickers=list(analyzed.resolved_tickers),
                    fiscal_years=list(analyzed.resolved_fiscal_years),
                    forms=list(analyzed.resolved_filing_types),
                ),
            )
        )
        max_steps = state.max_steps
        planned = list(sub_queries[:max_steps])
        dropped = list(sub_queries[max_steps:])
        return {
            "planned_sub_queries": planned,
            "dropped_sub_queries": dropped,
            "loop_capped": len(dropped) > 0,
        }

    def fan_out_retrievals(self, state: ChatGraphState) -> list[Send] | str:
        planned = state.planned_sub_queries
        if not planned:
            return "merge"
        forms = state.analyzed.resolved_filing_types if state.analyzed is not None else ()
        return [
            Send(
                "retrieve",
                _RetrieveBranchInput(
                    sub_query=sq,
                    sub_query_idx=idx,
                    scope=state.scope,
                    filing_types=forms,
                    bypass_cache=state.bypass_cache,
                    has_override_plan=state.override_plan is not None,
                ),
            )
            for idx, sq in enumerate(planned)
        ]

    async def _try_load_evidence_cache(
        self,
        state: _RetrieveBranchInput,
        sub_scope: AccessScope,
    ) -> SubQueryEvidence | None:
        if (
            not self._can_use_evidence_cache(
                bypass_cache=state.bypass_cache,
                has_override_plan=state.has_override_plan,
            )
            or self.evidence_loader is None
        ):
            return None
        assert self.cache_service is not None
        ev_hit = await self.cache_service.lookup_evidence(
            scope=state.scope,
            sub_query=state.sub_query,
            filing_types=state.filing_types,
            bypass_cache=state.bypass_cache,
        )
        if ev_hit is None or not ev_hit.items:
            return None
        try:
            cached_ids = [cid for cid, _ in ev_hit.items]
            score_by_id = dict(ev_hit.items)
            refetched = list(
                await self.evidence_loader(cached_ids, sub_scope, state.sub_query.fiscal_year)
            )
            enforce_access_scope_on_chunks(
                refetched, scope=sub_scope, context_label="tier2b_evidence"
            )
            if len(refetched) == len(ev_hit.items):
                for ch in refetched:
                    cid = str(getattr(ch, "id", ""))
                    if cid in score_by_id:
                        ch.relevance_score = score_by_id[cid]
                        ch.similarity_score = score_by_id[cid]
                return SubQueryEvidence(
                    sub_query=state.sub_query,
                    chunks=refetched,
                    pre_rerank_chunks=list(refetched),
                    reranked=True,
                    from_evidence_cache=True,
                )
        except PermissionError:
            raise
        except Exception as exc:  # noqa: BLE001
            logger.warning("tier2b_evidence_loader_failed error_type=%s", type(exc).__name__)
        return None

    async def retrieve_node(self, state: _RetrieveBranchInput) -> dict[str, Any]:
        sub_scope = narrow_scope_for_subquery(state.scope, state.sub_query.ticker)
        # Tier 2b Evidence Cache: scoped chunk-ID & score lookup, strictly re-fetched via SQL AccessScope.
        cached_ev = await self._try_load_evidence_cache(state, sub_scope)
        if cached_ev is not None:
            return {"subquery_results": [(state.sub_query_idx, cached_ev)]}

        ev = await retrieve_for_subquery(
            state.sub_query,
            scope=state.scope,
            retriever=self.retriever,
        )
        if (
            self.reranker is not None
            and settings.RERANK_PER_SUBQUERY_ENABLED
            and ev.error is None
            and ev.chunks
        ):
            assert_tool_allowed("rerank")
            rerank_out = await self.reranker(state.sub_query.query_text, list(ev.chunks), sub_scope)
            reranked_chunks = enforce_access_scope_on_chunks(
                list(rerank_out.chunks),
                scope=sub_scope,
                context_label="rerank_subquery",
            )
            if (
                self.cache_service is not None
                and self._can_use_evidence_cache(
                    bypass_cache=state.bypass_cache,
                    has_override_plan=state.has_override_plan,
                )
                and not rerank_out.fallback_used
                and reranked_chunks
            ):
                await self.cache_service.store_evidence(
                    scope=state.scope,
                    sub_query=state.sub_query,
                    chunks=reranked_chunks,
                    filing_types=state.filing_types,
                    bypass_cache=state.bypass_cache,
                    fallback_used=bool(rerank_out.fallback_used),
                )
            ev = SubQueryEvidence(
                sub_query=state.sub_query,
                chunks=reranked_chunks,
                error=ev.error,
                pre_rerank_chunks=list(ev.chunks),
                reranked=True,
                rerank_fallback=bool(rerank_out.fallback_used),
            )
        else:
            ev = SubQueryEvidence(
                sub_query=state.sub_query,
                chunks=list(ev.chunks),
                error=ev.error,
                pre_rerank_chunks=list(ev.chunks),
                reranked=False,
            )
        return {"subquery_results": [(state.sub_query_idx, ev)]}

    async def _merge_per_subquery_reranked(
        self,
        writer: Callable[[Any], None],
        state: ChatGraphState,
        ordered_results: list[SubQueryEvidence],
    ) -> dict[str, Any]:
        reranker_degraded = any(res.rerank_fallback for res in ordered_results)
        if reranker_degraded:
            writer(
                NoticeEvent(
                    kind="degraded",
                    message="Re-ranking is temporarily unavailable; using vector search order.",
                )
            )

        pre_rerank_all: list[Chunk] = []
        missing_retrieval: list[str] = []
        for res in ordered_results:
            pre_list = res.pre_rerank_chunks or res.chunks
            if res.error is not None or not pre_list:
                lbl = _format_subquery_targets([res.sub_query])[0]
                if lbl not in missing_retrieval:
                    missing_retrieval.append(lbl)
            pre_rerank_all.extend(pre_list)

        merged_post = merge_subquery_evidence(
            ordered_results,
            scope=state.scope,
            apply_token_budget=False,
        )
        if not merged_post.chunks:
            if pre_rerank_all:
                _emit_empty_retrieval_idk(
                    writer,
                    reason="rerank_threshold_empty",
                    block_key="low_confidence_passages",
                    suggestion="Try naming the specific segment, line item, or table metric you are asking about.",
                    ordered_results=ordered_results,
                    missing_targets=_format_subquery_targets(state.planned_sub_queries),
                    pre_rerank_chunks=pre_rerank_all,
                    on_retrieval_trace=self.on_retrieval_trace,
                )
            else:
                _emit_empty_retrieval_idk(
                    writer,
                    reason="retrieval_empty",
                    block_key="no_matching_passages",
                    suggestion="Try rephrasing with exact filing line-item terms (for example, net sales, revenue, or operating income).",
                    ordered_results=ordered_results,
                    missing_targets=missing_retrieval or _format_subquery_targets(state.planned_sub_queries),
                    on_retrieval_trace=self.on_retrieval_trace,
                )
            return {
                "final_chunks": [],
                "reranker_degraded": reranker_degraded,
                "terminal_emitted": True,
            }

        balanced = select_balanced_reranked_chunks(
            list(merged_post.chunks),
            state.planned_sub_queries,
            max_chunks=10,
        )
        if missing_retrieval:
            _emit_missing_evidence_notice(
                writer,
                reason="partial_retrieval_empty",
                message_prefix="Missing evidence for",
                ordered_results=ordered_results,
                kept_chunks=balanced,
                missing_targets=missing_retrieval,
                on_retrieval_trace=self.on_retrieval_trace,
            )
        _warn_rerank_dropped_targets(
            writer,
            planned_sub_queries=state.planned_sub_queries,
            pre_chunks=pre_rerank_all,
            post_chunks=balanced,
            ordered_results=ordered_results,
            on_retrieval_trace=self.on_retrieval_trace,
        )
        scan_and_flag_hostile_passages(balanced)
        final_chunks = await self._expand_and_budget_final_chunks(
            balanced,
            scope=state.scope,
            token_budget=state.token_budget,
        )
        return {
            "final_chunks": final_chunks,
            "reranker_degraded": reranker_degraded,
            "terminal_emitted": False,
        }

    async def _merge_pooled_results(
        self,
        writer: Callable[[Any], None],
        state: ChatGraphState,
        ordered_results: list[SubQueryEvidence],
    ) -> dict[str, Any]:
        # Never enforce 4,000-token cutoff before global reranking if reranker is active.
        merged = merge_subquery_evidence(
            ordered_results,
            scope=state.scope,
            apply_token_budget=False,
        )
        if not merged.chunks:
            _emit_empty_retrieval_idk(
                writer,
                reason="retrieval_empty",
                block_key="no_matching_passages",
                suggestion="Try rephrasing with exact filing line-item terms (for example, net sales, revenue, or operating income).",
                ordered_results=ordered_results,
                missing_targets=merged.missing_targets or _format_subquery_targets(state.planned_sub_queries),
                on_retrieval_trace=self.on_retrieval_trace,
            )
            return {"final_chunks": [], "terminal_emitted": True}

        if merged.missing_targets:
            _emit_missing_evidence_notice(
                writer,
                reason="partial_retrieval_empty",
                message_prefix="Missing evidence for",
                ordered_results=ordered_results,
                kept_chunks=merged.chunks,
                missing_targets=list(merged.missing_targets),
                on_retrieval_trace=self.on_retrieval_trace,
            )
        final_chunks = list(merged.chunks)
        if self.reranker is None:
            final_chunks = await self._expand_and_budget_final_chunks(
                final_chunks,
                scope=state.scope,
                token_budget=state.token_budget,
            )
        return {"final_chunks": final_chunks, "terminal_emitted": False}

    async def merge_node(self, state: ChatGraphState) -> dict[str, Any]:
        writer = get_stream_writer()
        if self._is_time_exceeded(state):
            _emit_incomplete_cap(
                writer,
                kind="degraded",
                message="Per-question time limit reached before completion; answer is incomplete.",
            )
            return {"final_chunks": [], "terminal_emitted": True, "incomplete_reason": "time_limit"}
        if state.loop_capped:
            writer(
                NoticeEvent(
                    kind="degraded",
                    message="Search step cap reached before all planned queries ran.",
                    missing=[
                        f"{sq.ticker} FY{sq.fiscal_year or ''}".strip()
                        for sq in state.dropped_sub_queries
                    ],
                )
            )
        ordered_results = _ordered_subquery_results(state.subquery_results)
        if self.reranker is not None and settings.RERANK_PER_SUBQUERY_ENABLED:
            return await self._merge_per_subquery_reranked(writer, state, ordered_results)
        return await self._merge_pooled_results(writer, state, ordered_results)

    def route_after_merge(self, state: ChatGraphState) -> str:
        if state.terminal_emitted:
            return "end"
        if self.reranker is not None and not settings.RERANK_PER_SUBQUERY_ENABLED:
            return "rerank"
        return "generate"

    def route_after_rerank(self, state: ChatGraphState) -> str:
        return "end" if state.terminal_emitted else "generate"

    async def rerank_node(self, state: ChatGraphState) -> dict[str, Any]:
        analyzed = state.analyzed
        assert analyzed is not None
        assert self.reranker is not None
        assert_tool_allowed("rerank")
        rerank_out = await self.reranker(analyzed.rewritten_question, state.final_chunks, state.scope)
        balanced_chunks = select_balanced_reranked_chunks(
            list(rerank_out.chunks),
            state.planned_sub_queries,
            max_chunks=10,
        )
        ordered_results = _ordered_subquery_results(state.subquery_results)
        writer = get_stream_writer()
        reranker_degraded = bool(rerank_out.fallback_used)
        if reranker_degraded:
            writer(
                NoticeEvent(
                    kind="degraded",
                    message="Re-ranking is temporarily unavailable; using vector search order.",
                )
            )
        if state.final_chunks and not balanced_chunks:
            _emit_empty_retrieval_idk(
                writer,
                reason="rerank_threshold_empty",
                block_key="low_confidence_passages",
                suggestion="Try naming the specific segment, line item, or table metric you are asking about.",
                ordered_results=ordered_results,
                missing_targets=_format_subquery_targets(state.planned_sub_queries),
                pre_rerank_chunks=state.final_chunks,
                on_retrieval_trace=self.on_retrieval_trace,
            )
            return {
                "final_chunks": [],
                "reranker_degraded": reranker_degraded,
                "terminal_emitted": True,
            }

        _warn_rerank_dropped_targets(
            writer,
            planned_sub_queries=state.planned_sub_queries,
            pre_chunks=state.final_chunks,
            post_chunks=balanced_chunks,
            ordered_results=ordered_results,
            on_retrieval_trace=self.on_retrieval_trace,
        )
        final_chunks = await self._expand_and_budget_final_chunks(
            balanced_chunks,
            scope=state.scope,
            token_budget=state.token_budget,
        )
        return {"final_chunks": final_chunks, "reranker_degraded": reranker_degraded}

    async def _store_generated_answer(
        self,
        state: ChatGraphState,
        analyzed: Any,
        emitted_sentences: Sequence[CachedSentence],
    ) -> None:
        if self.cache_service is None:
            return
        q_emb = state.extra.get("_query_embedding")
        if self.cache_write_session_factory is not None:
            async with self.cache_write_session_factory() as c_write:
                await self.cache_service.store(
                    scope=state.scope,
                    analyzed=analyzed,
                    sentences=emitted_sentences,
                    query_embedding=q_emb,
                    bypass_cache=state.bypass_cache,
                    complete=True,
                    session=c_write,
                )
        else:
            sess = self.cache_write_session if self.cache_write_session is not None else self.cache_session
            await self.cache_service.store(
                scope=state.scope,
                analyzed=analyzed,
                sentences=emitted_sentences,
                query_embedding=q_emb,
                bypass_cache=state.bypass_cache,
                complete=True,
                session=sess,
            )

    async def _finalize_generated_done(
        self,
        writer: Callable[[Any], None],
        state: ChatGraphState,
        analyzed: Any,
        emitted_texts: Sequence[str],
        emitted_sentences: Sequence[CachedSentence],
        *,
        has_withheld_or_error: bool,
        has_idk: bool,
        gen_t0: float,
    ) -> None:
        self._record_stage("generate", gen_t0)
        trace_id: str | None = None
        if state.record_trace:
            trace_id = await record_langfuse_trace(
                analyzed.original_question,
                " ".join(emitted_texts),
                model=settings.OPENAI_CHAT_MODEL,
                latency_ms=(self.time_fn() - state.t_start) * 1000.0,
                is_public_data=state.is_public_data,
                rewritten_question=analyzed.rewritten_question,
                http_client=self.http_client,
                metadata={"cache_hit": False, "cache_layer": "miss"},
            )
        done_mode: DoneMode = (
            "fallback"
            if (state.reranker_degraded or state.fallback_used or state.incomplete_reason is not None)
            else "normal"
        )
        if (
            not state.bypass_cache
            and done_mode == "normal"
            and not has_withheld_or_error
            and not has_idk
            and not state.loop_capped
            and state.override_plan is None
        ):
            await self._store_generated_answer(state, analyzed, emitted_sentences)
        writer(DoneEvent(cached=False, mode=done_mode, trace_id=trace_id))

    async def generate_node(self, state: ChatGraphState) -> dict[str, Any]:
        gen_t0 = self.time_fn()
        analyzed = state.analyzed
        assert analyzed is not None
        assert_tool_allowed("llm_generate")
        if self.claim_verifier is not None:
            assert_tool_allowed("claim_verify")

        writer = get_stream_writer()
        if self._is_time_exceeded(state):
            _emit_incomplete_cap(
                writer,
                kind="degraded",
                message="Per-question time limit reached before completion; answer is incomplete.",
            )
            return {"terminal_emitted": True, "incomplete_reason": "time_limit"}

        final_chunks = state.final_chunks
        cit_map = _citation_map_for_chunks(final_chunks)
        emitted_sentences: list[CachedSentence] = []
        emitted_texts: list[str] = []
        emitted_keys: set[str] = set()
        verified_figures: list[str] = []
        emitted_tokens = 0
        first_token_recorded = False
        has_withheld_or_error = False
        has_idk = False

        try:
            async for ev in stream_validated_sentences(
                lambda attempt: self.token_stream_factory(attempt, analyzed.rewritten_question, final_chunks),
                final_chunks,
                scope=state.scope,
                claim_verifier=self.claim_verifier,
            ):
                if self._is_time_exceeded(state):
                    _emit_incomplete_cap(
                        writer,
                        kind="degraded",
                        message="Per-question time limit reached before completion; answer is incomplete.",
                    )
                    self._record_stage("generate", gen_t0)
                    return {"terminal_emitted": True, "incomplete_reason": "time_limit"}
                if ev.type == "sentence":
                    if not first_token_recorded:
                        self._record_stage("first_token", gen_t0)
                        first_token_recorded = True
                    sent_tokens = len(ev.text.split())
                    if (
                        state.max_generation_tokens is not None
                        and emitted_tokens + sent_tokens > state.max_generation_tokens
                    ):
                        _emit_incomplete_cap(
                            writer,
                            kind="withheld",
                            message="Per-question token cap reached before completion; answer is incomplete.",
                        )
                        self._record_stage("generate", gen_t0)
                        return {"terminal_emitted": True, "incomplete_reason": "token_cap"}
                    emitted_tokens += sent_tokens
                    display_text = clean_sentence_for_display(ev.text)
                    if not display_text or display_text in {".", ",", ";", ":"}:
                        continue
                    norm_key = " ".join(display_text.lower().split())
                    if norm_key in emitted_keys:
                        continue
                    emitted_texts.append(display_text)
                    emitted_keys.add(display_text.lower())
                    for fig in ev.grounded_figures:
                        if fig not in verified_figures:
                            verified_figures.append(fig)
                    cit_payloads = [cit_map[label] for label in ev.citations if label in cit_map]
                    emitted_sentences.append(
                        CachedSentence(
                            text=display_text,
                            citations=[c.model_dump(mode="json") for c in cit_payloads],
                        )
                    )
                    writer(SentenceEvent(text=display_text, citations=cit_payloads))
                elif ev.type == "idk":
                    has_idk = True
                    if self.on_retrieval_trace is not None:
                        self.on_retrieval_trace(
                            _build_retrieval_trace(
                                reason="model_idk",
                                ordered_results=_ordered_subquery_results(state.subquery_results),
                                kept_chunks=final_chunks,
                            )
                        )
                    writer(IdkEvent(message=ev.text or BLOCK_MESSAGES["absent"]))
                elif ev.type == "notice":
                    has_withheld_or_error = True
                    _emit_validation_notice(writer, ev, verified_figures, self.on_validation_trace)
                elif ev.type == "done":
                    await self._finalize_generated_done(
                        writer,
                        state,
                        analyzed,
                        emitted_texts,
                        emitted_sentences,
                        has_withheld_or_error=has_withheld_or_error,
                        has_idk=has_idk,
                        gen_t0=gen_t0,
                    )
            return {"terminal_emitted": True}
        except (
            RetryableProviderError,
            NonRetryableProviderError,
            CircuitBreakerOpenError,
            httpx.HTTPError,
            RuntimeError,
        ):
            self._record_stage("generate", gen_t0)
            _emit_safe_mode_from_chunks(
                writer,
                chunks=final_chunks,
                scope=state.scope,
                reason_msg="All model providers unavailable; serving keyword-only safe-mode passages.",
            )
            return {"terminal_emitted": True, "safe_mode_used": True}


def build_chat_graph(
    *,
    retriever: SubQueryRetriever,
    token_stream_factory: Callable[[int, str, list[Chunk]], AsyncIterator[str]],
    claim_verifier: ClaimSupportVerifier | None = None,
    reranker: ChunkReranker | None = None,
    cache_service: AnswerCacheService | None = None,
    cache_embedder: Any | None = None,
    semantic_equivalence_checker: EquivalenceChecker | None = None,
    cache_session: AsyncSession | None = None,
    cache_write_session: AsyncSession | None = None,
    cache_read_session_factory: Callable[[], AbstractAsyncContextManager[AsyncSession]] | None = None,
    cache_write_session_factory: Callable[[], AbstractAsyncContextManager[AsyncSession]] | None = None,
    safe_mode_retriever: SubQueryRetriever | None = None,
    stage_tracker: StageLatencyTracker | None = None,
    scope_classifier: ScopeClassifier | None = None,
    subquery_rewriter: SubQueryRewriter | None = None,
    evidence_loader: EvidenceLoader | None = None,
    table_expander: TableExpander | None = None,
    on_validation_trace: Callable[[dict[str, Any]], None] | None = None,
    on_retrieval_trace: Callable[[dict[str, Any]], None] | None = None,
    on_final_chunks: Callable[[list[Chunk]], None] | None = None,
    http_client: httpx.AsyncClient | None = None,
    time_fn: Callable[[], float] = time.perf_counter,
) -> CompiledStateGraph[ChatGraphState, Any, Any, Any]:
    """Compile the Footnote StateGraph with parallel Send fan-out, M7 cache, and safe-mode ladder."""
    nodes = _ChatGraphNodes(
        retriever=retriever,
        token_stream_factory=token_stream_factory,
        claim_verifier=claim_verifier,
        reranker=reranker,
        cache_service=cache_service,
        cache_embedder=cache_embedder,
        semantic_equivalence_checker=semantic_equivalence_checker,
        cache_session=cache_session,
        cache_write_session=cache_write_session,
        cache_read_session_factory=cache_read_session_factory,
        cache_write_session_factory=cache_write_session_factory,
        safe_mode_retriever=safe_mode_retriever,
        stage_tracker=stage_tracker,
        scope_classifier=scope_classifier,
        subquery_rewriter=subquery_rewriter,
        evidence_loader=evidence_loader,
        table_expander=table_expander,
        on_validation_trace=on_validation_trace,
        on_retrieval_trace=on_retrieval_trace,
        on_final_chunks=on_final_chunks,
        http_client=http_client,
        time_fn=time_fn,
    )
    workflow = StateGraph(ChatGraphState)
    workflow.add_node("analyze", nodes.analyze_node)
    workflow.add_node("cache_lookup", nodes.cache_lookup_node)
    workflow.add_node("safe_mode", nodes.safe_mode_node)
    workflow.add_node("plan", nodes.plan_node)
    workflow.add_node("retrieve", nodes.retrieve_node, input_schema=_RetrieveBranchInput)
    workflow.add_node("merge", nodes.merge_node)
    workflow.add_node("rerank", nodes.rerank_node)
    workflow.add_node("generate", nodes.generate_node)

    workflow.add_edge(START, "analyze")
    workflow.add_conditional_edges(
        "analyze",
        nodes.route_after_analyze,
        {"end": END, "safe_mode": "safe_mode", "cache_lookup": "cache_lookup"},
    )
    workflow.add_conditional_edges(
        "cache_lookup",
        nodes.route_after_cache,
        {"end": END, "plan": "plan"},
    )
    workflow.add_edge("safe_mode", END)
    workflow.add_conditional_edges("plan", nodes.fan_out_retrievals, {"merge": "merge"})  # type: ignore[arg-type]
    workflow.add_edge("retrieve", "merge")
    workflow.add_conditional_edges(
        "merge",
        nodes.route_after_merge,
        {"end": END, "rerank": "rerank", "generate": "generate"},
    )
    workflow.add_conditional_edges(
        "rerank",
        nodes.route_after_rerank,
        {"end": END, "generate": "generate"},
    )
    workflow.add_edge("generate", END)

    return workflow.compile()


async def run_chat_graph(
    question: str,
    *,
    scope: AccessScope,
    retriever: SubQueryRetriever,
    token_stream_factory: Callable[[int, str, list[Chunk]], AsyncIterator[str]],
    claim_verifier: ClaimSupportVerifier | None = None,
    reranker: ChunkReranker | None = None,
    cache_service: AnswerCacheService | None = None,
    cache_embedder: Any | None = None,
    semantic_equivalence_checker: EquivalenceChecker | None = None,
    cache_session: AsyncSession | None = None,
    cache_write_session: AsyncSession | None = None,
    cache_read_session_factory: Callable[[], AbstractAsyncContextManager[AsyncSession]] | None = None,
    cache_write_session_factory: Callable[[], AbstractAsyncContextManager[AsyncSession]] | None = None,
    safe_mode_retriever: SubQueryRetriever | None = None,
    stage_tracker: StageLatencyTracker | None = None,
    scope_classifier: ScopeClassifier | None = None,
    subquery_rewriter: SubQueryRewriter | None = None,
    evidence_loader: EvidenceLoader | None = None,
    table_expander: TableExpander | None = None,
    on_validation_trace: Callable[[dict[str, Any]], None] | None = None,
    on_retrieval_trace: Callable[[dict[str, Any]], None] | None = None,
    on_final_chunks: Callable[[list[Chunk]], None] | None = None,
    http_client: httpx.AsyncClient | None = None,
    history: Sequence[dict[str, str]] | None = None,
    latest_fy_by_ticker: dict[str, int] | None = None,
    available_forms_by_ticker: dict[str, tuple[str, ...]] | None = None,
    is_public_data: bool = True,
    override_plan: list[SubQuery] | None = None,
    max_steps: int = MAX_GRAPH_STEPS,
    token_budget: int | None = None,
    max_seconds: float | None = None,
    max_generation_tokens: int | None = None,
    bypass_cache: bool = False,
    kill_switch: bool | None = None,
    record_trace: bool = False,
    time_fn: Callable[[], float] = time.perf_counter,
) -> AsyncIterator[StreamEvent]:
    """Execute analyze -> cache -> plan -> parallel Send(retrieve) -> merge -> validated stream."""
    if scope is None:
        raise PermissionError("AccessScope is strictly required for graph execution.")

    compiled = build_chat_graph(
        retriever=retriever,
        token_stream_factory=token_stream_factory,
        claim_verifier=claim_verifier,
        reranker=reranker,
        cache_service=cache_service,
        cache_embedder=cache_embedder,
        semantic_equivalence_checker=semantic_equivalence_checker,
        cache_session=cache_session,
        cache_write_session=cache_write_session,
        cache_read_session_factory=cache_read_session_factory,
        cache_write_session_factory=cache_write_session_factory,
        safe_mode_retriever=safe_mode_retriever,
        stage_tracker=stage_tracker,
        scope_classifier=scope_classifier,
        subquery_rewriter=subquery_rewriter,
        evidence_loader=evidence_loader,
        table_expander=table_expander,
        on_validation_trace=on_validation_trace,
        on_retrieval_trace=on_retrieval_trace,
        on_final_chunks=on_final_chunks,
        http_client=http_client,
        time_fn=time_fn,
    )
    initial_state = ChatGraphState(
        question=question,
        scope=scope,
        history=history,
        latest_fy_by_ticker=latest_fy_by_ticker,
        available_forms_by_ticker=available_forms_by_ticker,
        is_public_data=is_public_data,
        override_plan=override_plan,
        max_steps=max_steps,
        token_budget=token_budget,
        max_seconds=max_seconds,
        max_generation_tokens=max_generation_tokens,
        bypass_cache=bypass_cache,
        kill_switch=kill_switch,
        record_trace=record_trace,
        t_start=time_fn(),
    )
    async for event in compiled.astream(initial_state, stream_mode="custom"):
        yield event  # type: ignore[misc]
