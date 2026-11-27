"""Authenticated POST /chat/stream SSE endpoint wired to graph, online checks, and persistence."""

from __future__ import annotations

import asyncio
import contextlib
import inspect
import logging
import re
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from datetime import UTC, datetime
from typing import Annotated, Any

import httpx
from fastapi import APIRouter, Depends, HTTPException, Request, status
from fastapi.responses import StreamingResponse
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.routes.threads import load_recent_thread_history, retention_cutoff
from app.api.schemas import (
    ChatStreamRequest,
    ClarifyEvent,
    DoneEvent,
    ErrorEvent,
    IdkEvent,
    NoticeEvent,
    RefusalEvent,
    SentenceEvent,
    StreamEvent,
    format_sse_event,
)
from app.audit.logger import write_audit_event
from app.auth.scope import AccessScope, narrow_scope_for_subquery
from app.auth.service import get_current_scope
from app.cache.answer_cache import AnswerCacheService
from app.core.config import settings
from app.core.source import derive_is_public_data
from app.db.engine import get_db, get_read_db
from app.db.models import Chunk, Filing, Message, Thread
from app.graph.graph import run_chat_graph
from app.graph.llm import GuardedOpenAIEmbeddings
from app.graph.nodes.analyze import analyze_question
from app.graph.nodes.cache_equiv import check_question_equivalence
from app.graph.nodes.claim_check import verify_claim_support
from app.graph.nodes.generate import stream_grounded_tokens
from app.graph.nodes.retrieve import SubQueryRetriever
from app.graph.nodes.subquery_rewrite import (
    build_deterministic_keyword_query,
    focus_subqueries,
)
from app.graph.state import SubQuery
from app.resilience.rate_limit import (
    DailySpendLimiter,
    GlobalConcurrencyGuard,
    SlidingWindowRateLimiter,
    estimate_request_cost_usd,
    get_concurrency_guard,
    get_daily_spend_limiter,
    get_rate_limiter,
    raise_rate_limited,
)
from app.resilience.redis_client import AsyncRedisClient
from app.retrieval.queries import (
    chunks_by_ids_scoped,
    full_text_search_chunks,
    reciprocal_rank_fusion,
    vector_search_chunks,
)
from app.retrieval.rerank import expand_table_parts, rerank_chunks_with_fallback
from app.safety.bulk_extraction import BulkExtractionDetector, get_bulk_detector
from app.tracing.scoring import (
    attach_score,
    check_online_score_alert,
    maybe_run_online_judge_sample,
    run_online_checks,
    should_sample_online_judge,
)

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/chat", tags=["chat"])

GraphEventRunner = Callable[
    [str, AccessScope, list[dict[str, str]], AsyncSession],
    AsyncIterator[StreamEvent],
]

SessionFactory = Callable[[], AbstractAsyncContextManager[AsyncSession]]


@asynccontextmanager
async def _open_dep_session(
    request: Request,
    dep: Callable[[], AsyncIterator[AsyncSession]],
) -> AsyncIterator[AsyncSession]:
    """Acquire a DB session from FastAPI overrides or defaults and close it after one phase."""
    provider: Any = request.app.dependency_overrides.get(dep, dep)
    if inspect.isasyncgenfunction(provider):
        gen = provider()
        session = await anext(gen)
        try:
            yield session
        except BaseException as exc:
            try:
                await gen.athrow(exc)
            except StopAsyncIteration:
                pass
            raise
        else:
            with contextlib.suppress(StopAsyncIteration):
                await anext(gen)
        finally:
            await gen.aclose()
        return

    if inspect.isgeneratorfunction(provider):
        gen_sync = provider()
        session = next(gen_sync)
        try:
            yield session
        finally:
            gen_sync.close()
        return

    res = provider()
    if inspect.isawaitable(res):
        res = await res
    if hasattr(res, "__aenter__"):
        async with res as session:
            yield session
    else:
        yield res


class _RequestCachedEmbedder:
    """Per-request in-memory query vector cache avoiding duplicate embed HTTP calls."""

    def __init__(self, inner: Any) -> None:
        self._inner = inner
        self._cache: dict[str, list[float]] = {}
        self._inflight: dict[str, asyncio.Task[list[float]]] = {}

    def peek(self, query: str) -> list[float] | None:
        key = re.sub(r"\s+", " ", (query or "").strip())
        return self._cache.get(key)

    async def embed_query(self, query: str, *, is_public_data: bool) -> list[float]:
        key = re.sub(r"\s+", " ", (query or "").strip())
        if key in self._cache:
            return self._cache[key]
        task = self._inflight.get(key)
        if task is None:
            task = asyncio.create_task(
                self._inner.embed_query(query, is_public_data=is_public_data)
            )
            self._inflight[key] = task
        try:
            vec = await task
        finally:
            if self._inflight.get(key) is task and task.done():
                self._inflight.pop(key, None)
        self._cache[key] = vec
        return vec


@asynccontextmanager
async def _scoped_read_session(
    read_session: AsyncSession | None,
    read_session_factory: SessionFactory | None,
    db_lock: asyncio.Lock,
) -> AsyncIterator[AsyncSession]:
    """Yield an independent factory session or serialize access on a shared read session."""
    if read_session_factory is not None:
        async with read_session_factory() as rs:
            yield rs
        return
    if read_session is None:
        raise RuntimeError("read_session or read_session_factory is required.")
    async with db_lock:
        yield read_session


def _optional_redis_client(redis_client: AsyncRedisClient | None = None) -> AsyncRedisClient | None:
    return redis_client or (AsyncRedisClient(settings.REDIS_URL) if settings.REDIS_URL else None)


def _build_request_embedder(req_http_client: httpx.AsyncClient) -> Any:
    try:
        raw_embedder = GuardedOpenAIEmbeddings(http_client=req_http_client)
    except TypeError:
        raw_embedder = GuardedOpenAIEmbeddings()
    return (
        _RequestCachedEmbedder(raw_embedder)
        if hasattr(raw_embedder, "embed_query")
        else raw_embedder
    )


def _make_usage_cost_reporter(
    on_usage_cost: Callable[[float], None] | None,
) -> Callable[[dict[str, Any], str | None], None]:
    def _emit_usage_cost(usage: dict[str, Any], model_name: str | None = None) -> None:
        if on_usage_cost is None:
            return
        p_t = int(usage.get("prompt_tokens") or usage.get("input_tokens") or 0)
        c_t = int(usage.get("completion_tokens") or usage.get("output_tokens") or 0)
        if p_t or c_t:
            on_usage_cost(estimate_request_cost_usd(p_t, c_t, model_name))

    return _emit_usage_cost


def build_production_retriever(
    read_session: AsyncSession | None = None,
    *,
    question: str,
    embedder: Any,
    db_lock: asyncio.Lock | None = None,
    read_session_factory: SessionFactory | None = None,
    expand_tables: bool = False,
) -> SubQueryRetriever:
    """Build the 2026 hybrid RRF per-sub-query retriever shared by /chat/stream and evals/run.py."""
    lock = db_lock or asyncio.Lock()
    candidate_limit = max(1, int(settings.RETRIEVAL_CANDIDATE_LIMIT))

    async def _run_vector(
        sem_q: str,
        sem_vec: list[float] | None,
        sub_scope: AccessScope,
        fy: int | None,
    ) -> list[Chunk]:
        async with _scoped_read_session(read_session, read_session_factory, lock) as rs:
            return list(
                await vector_search_chunks(
                    rs,
                    sem_q,
                    sub_scope,
                    is_public_data=True,
                    query_embedding=sem_vec,
                    embedding_client=embedder,
                    limit=candidate_limit,
                    fiscal_year=fy,
                )
            )

    async def _run_fts(kw_q: str, sub_scope: AccessScope, fy: int | None) -> list[Chunk]:
        async with _scoped_read_session(read_session, read_session_factory, lock) as rs:
            return list(
                await full_text_search_chunks(
                    rs,
                    kw_q,
                    sub_scope,
                    limit=candidate_limit,
                    fiscal_year=fy,
                )
            )

    async def _retriever(sq: SubQuery, sc: AccessScope) -> list[Chunk]:
        sub_scope = narrow_scope_for_subquery(sc, sq.ticker)
        sem_q = sq.query_text or question
        kw_q = sq.keyword_query or build_deterministic_keyword_query(sq)
        sem_vec: list[float] | None = embedder.peek(sem_q) if hasattr(embedder, "peek") else None

        if read_session_factory is not None:
            # Independent session per branch lets FTS overlap with cached/in-flight embeddings cleanly.
            if sem_vec is not None or not hasattr(embedder, "embed_query"):
                vec_rows, kw_rows = await asyncio.gather(
                    _run_vector(sem_q, sem_vec, sub_scope, sq.fiscal_year),
                    _run_fts(kw_q, sub_scope, sq.fiscal_year),
                )
            else:
                sem_vec, kw_rows = await asyncio.gather(
                    embedder.embed_query(sem_q, is_public_data=True),
                    _run_fts(kw_q, sub_scope, sq.fiscal_year),
                )
                vec_rows = await _run_vector(sem_q, sem_vec, sub_scope, sq.fiscal_year)
        else:
            if sem_vec is None and hasattr(embedder, "embed_query"):
                sem_vec = await embedder.embed_query(sem_q, is_public_data=True)
            vec_rows = await _run_vector(sem_q, sem_vec, sub_scope, sq.fiscal_year)
            kw_rows = await _run_fts(kw_q, sub_scope, sq.fiscal_year)

        base = reciprocal_rank_fusion(
            ranked_lists=[vec_rows, kw_rows],
            k=settings.RETRIEVAL_HYBRID_RRF_K,
            limit=candidate_limit,
        )
        # Filter down cleanly to planned ticker/year inside SQL-scoped results.
        chosen = [
            c
            for c in base
            if c.company_ticker.upper() == sq.ticker.upper()
            and (sq.fiscal_year is None or c.fiscal_year == sq.fiscal_year)
        ]
        if not chosen or not expand_tables:
            return chosen
        async with _scoped_read_session(read_session, read_session_factory, lock) as rs_exp:
            return await expand_table_parts(rs_exp, chosen, scope=sub_scope)

    return _retriever


async def _load_corpus_scope_hints(
    read_session: AsyncSession,
    scope: AccessScope,
) -> tuple[dict[str, int], dict[str, tuple[str, ...]]]:
    """Return max ready FY and distinct ready forms per ticker visible within scope."""
    fy_stmt = select(Filing.company_ticker, Filing.fiscal_year, Filing.form).where(
        Filing.status == "ready"
    )
    if not scope.is_unrestricted and scope.allowed_tickers:
        fy_stmt = fy_stmt.where(Filing.company_ticker.in_(list(scope.allowed_tickers)))

    latest_fy_by_ticker: dict[str, int] = {}
    forms_sets: dict[str, set[str]] = {}
    if scope.is_unrestricted or scope.allowed_tickers:
        for row in (await read_session.execute(fy_stmt)).all():
            tkr, fy = row[0], row[1]
            form = row[2] if len(row) > 2 else None
            prev = latest_fy_by_ticker.get(tkr)
            fy_int = int(fy)
            if prev is None or fy_int > prev:
                latest_fy_by_ticker[tkr] = fy_int
            clean_form = (form or "").strip().upper()
            if clean_form:
                forms_sets.setdefault(tkr, set()).add(clean_form)
                forms_sets.setdefault(f"{tkr}:{fy_int}", set()).add(clean_form)
    available_forms = {k: tuple(sorted(v)) for k, v in forms_sets.items()}
    return latest_fy_by_ticker, available_forms


def _build_scoped_db_tools(
    question: str,
    read_session: AsyncSession | None,
    read_session_factory: SessionFactory | None,
    db_lock: asyncio.Lock,
) -> tuple[
    SubQueryRetriever,
    Callable[[list[str], AccessScope, int | None], Awaitable[list[Chunk]]],
    Callable[[list[Chunk], AccessScope], Awaitable[list[Chunk]]],
]:
    async def _kw_retriever(sq: SubQuery, sc: AccessScope) -> list[Chunk]:
        sub_scope = narrow_scope_for_subquery(sc, sq.ticker)
        async with _scoped_read_session(read_session, read_session_factory, db_lock) as rs:
            return list(
                await full_text_search_chunks(
                    rs,
                    sq.query_text or question,
                    sub_scope,
                    limit=6,
                    fiscal_year=sq.fiscal_year,
                )
            )

    async def _evidence_loader(
        chunk_ids: list[str], sub_sc: AccessScope, fy: int | None
    ) -> list[Chunk]:
        async with _scoped_read_session(read_session, read_session_factory, db_lock) as rs:
            return await chunks_by_ids_scoped(rs, chunk_ids, sub_sc, fiscal_year=fy)

    async def _table_expander(chs: list[Chunk], sub_sc: AccessScope) -> list[Chunk]:
        async with _scoped_read_session(read_session, read_session_factory, db_lock) as rs:
            return await expand_table_parts(rs, chs, scope=sub_sc)

    return _kw_retriever, _evidence_loader, _table_expander


async def _default_graph_runner(
    question: str,
    scope: AccessScope,
    history: list[dict[str, str]],
    read_session: AsyncSession | None = None,
    *,
    write_session: AsyncSession | None = None,
    read_session_factory: SessionFactory | None = None,
    write_session_factory: SessionFactory | None = None,
    on_usage_cost: Callable[[float], None] | None = None,
    on_validation_trace: Callable[[dict[str, Any]], None] | None = None,
    on_retrieval_trace: Callable[[dict[str, Any]], None] | None = None,
) -> AsyncIterator[StreamEvent]:
    """Run live production graph with scoped DB vector retrieval + Cohere fallback + claim verifier."""
    db_lock = asyncio.Lock()
    async with httpx.AsyncClient() as req_http_client:
        embedder = _build_request_embedder(req_http_client)
        _retriever = build_production_retriever(
            read_session,
            question=question,
            embedder=embedder,
            db_lock=db_lock,
            read_session_factory=read_session_factory,
        )
        _emit_usage_cost = _make_usage_cost_reporter(on_usage_cost)

        async def _tokens(_attempt: int, rewritten_q: str, chunks: list[Chunk]) -> AsyncIterator[str]:
            async for tok in stream_grounded_tokens(
                rewritten_q,
                chunks,
                is_tagged_prompt=False,
                http_client=req_http_client,
                on_usage=lambda u: _emit_usage_cost(u, settings.OPENAI_CHAT_MODEL),
            ):
                yield tok

        async with _scoped_read_session(read_session, read_session_factory, db_lock) as rs:
            latest_fy_by_ticker, available_forms_by_ticker = await _load_corpus_scope_hints(rs, scope)

        _kw_retriever, _evidence_loader, _table_expander = _build_scoped_db_tools(
            question, read_session, read_session_factory, db_lock
        )
        cache_svc = AnswerCacheService(redis_client=_optional_redis_client())
        equiv_model = settings.JUDGE_CHAT_MODEL or settings.OPENAI_CHAT_MODEL
        is_pub = derive_is_public_data(source_type="sec_edgar")
        equiv_checker = (
            (
                lambda inc_q, cached_q: check_question_equivalence(
                    inc_q,
                    cached_q,
                    is_public_data=is_pub,
                    http_client=req_http_client,
                    on_usage=lambda u: _emit_usage_cost(u, equiv_model),
                )
            )
            if settings.SEMANTIC_CACHE_EQUIV_ENABLED
            else None
        )

        async def _subquery_rewriter(q_txt: str, sqs: list[SubQuery]) -> list[SubQuery]:
            return await focus_subqueries(
                q_txt,
                sqs,
                is_public_data=is_pub,
                http_client=req_http_client,
                on_usage=lambda u: _emit_usage_cost(u, equiv_model),
            )

        async for ev in run_chat_graph(
            question,
            scope=scope,
            retriever=_retriever,
            token_stream_factory=_tokens,
            claim_verifier=lambda sent, passages: verify_claim_support(
                sent,
                passages,
                is_public_data=is_pub,
                http_client=req_http_client,
                on_usage=lambda u: _emit_usage_cost(u, settings.OPENAI_CHAT_MODEL),
            ),
            reranker=lambda q, ch, sc: rerank_chunks_with_fallback(
                q, ch, sc, top_n=max(10, len(ch)), is_public_data=True, client=req_http_client
            ),
            cache_service=cache_svc,
            cache_embedder=embedder,
            semantic_equivalence_checker=equiv_checker,
            subquery_rewriter=_subquery_rewriter,
            evidence_loader=_evidence_loader,
            table_expander=_table_expander,
            cache_session=read_session,
            cache_write_session=write_session,
            cache_read_session_factory=read_session_factory,
            cache_write_session_factory=write_session_factory,
            safe_mode_retriever=_kw_retriever,
            history=history,
            latest_fy_by_ticker=latest_fy_by_ticker,
            available_forms_by_ticker=available_forms_by_ticker,
            on_validation_trace=on_validation_trace,
            on_retrieval_trace=on_retrieval_trace,
            max_seconds=settings.GRAPH_TIMEOUT_SECONDS,
            max_generation_tokens=settings.MAX_COMPLETION_TOKENS,
            http_client=req_http_client,
            record_trace=True,
        ):
            yield ev


def get_chat_graph_runner() -> GraphEventRunner:
    """FastAPI dependency returning the chat graph stream runner (overrideable in tests)."""
    return _default_graph_runner


async def _has_exact_cache_bypass(
    *,
    scope: AccessScope,
    question_text: str,
    thread_id: Any,
    session: AsyncSession,
    now: datetime,
    redis_client: AsyncRedisClient | None = None,
) -> bool:
    """Return True when a Tier 1 exact Redis hit exists ($0.00 spend) despite exhausted daily cap."""
    eff_redis = _optional_redis_client(redis_client)
    if eff_redis is None:
        return False

    cache_svc = AnswerCacheService(redis_client=eff_redis, record_global_metrics=False)
    history = (
        await load_recent_thread_history(session, thread_id=thread_id, user_id=scope.user_id, now=now)
        if thread_id is not None
        else None
    )

    async def _exact_hit_for(analyzed_q: Any) -> bool:
        return (
            analyzed_q.status == "resolvable"
            and await cache_svc.lookup_exact(scope=scope, analyzed=analyzed_q) is not None
        )

    analyzed = analyze_question(question_text, scope=scope, history=history)
    if await _exact_hit_for(analyzed):
        return True
    if analyzed.status == "resolvable" and not analyzed.resolved_filing_types:
        latest_fy, available_forms = await _load_corpus_scope_hints(session, scope)
        analyzed_corpus = analyze_question(
            question_text,
            scope=scope,
            history=history,
            latest_fy_by_ticker=latest_fy,
            available_forms_by_ticker=available_forms,
        )
        if analyzed_corpus.resolved_filing_types != analyzed.resolved_filing_types:
            return await _exact_hit_for(analyzed_corpus)
    return False


async def _enforce_chat_guards(
    *,
    scope: AccessScope,
    question_text: str,
    thread_id: Any = None,
    now: datetime | None = None,
    session: AsyncSession,
    rate_limiter: SlidingWindowRateLimiter,
    daily_spend_limiter: DailySpendLimiter,
    bulk_detector: BulkExtractionDetector,
    redis_client: AsyncRedisClient | None = None,
) -> None:
    """Enforce per-user rate limit, daily spend cap (allowing $0 exact hits), and bulk throttle."""
    rl = await rate_limiter.check_and_record(scope.user_id)
    if not rl.allowed:
        raise_rate_limited(rl.retry_after_seconds)

    if not settings.KILL_SWITCH_SAFE_MODE:
        spend_dec = await daily_spend_limiter.check_allowed()
        if not spend_dec.allowed:
            can_bypass = await _has_exact_cache_bypass(
                scope=scope,
                question_text=question_text,
                thread_id=thread_id,
                session=session,
                now=now or datetime.now(UTC),
                redis_client=redis_client,
            )
            if not can_bypass:
                raise_rate_limited(spend_dec.retry_after_seconds)

    await bulk_detector.enforce(
        scope.user_id,
        target_key=f"chat:{question_text[:120]}",
        endpoint="/chat/stream",
        session=session,
    )


async def _resolve_thread_and_save_user_message(
    session: AsyncSession,
    *,
    scope: AccessScope,
    thread_id: Any,
    question_text: str,
    now: datetime,
) -> tuple[Thread, list[dict[str, str]]]:
    """Load or create the conversation thread and persist the incoming user turn."""
    if thread_id is not None:
        cutoff = retention_cutoff(now)
        res = await session.execute(
            select(Thread).where(
                Thread.id == thread_id,
                Thread.user_id == scope.user_id,
                Thread.updated_at >= cutoff,
            )
        )
        thread = res.scalar_one_or_none()
        if thread is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Thread not found.")
        history = await load_recent_thread_history(
            session, thread_id=thread.id, user_id=scope.user_id, now=now
        )
        thread.updated_at = now
    else:
        thread = Thread(
            user_id=scope.user_id,
            title=question_text[:80] or "New conversation",
            created_at=now,
            updated_at=now,
        )
        session.add(thread)
        await session.flush()
        history = []

    user_msg = Message(
        thread_id=thread.id,
        role="user",
        content=question_text,
        created_at=now,
    )
    session.add(user_msg)
    await session.commit()
    return thread, history


async def _attach_turn_trace_scores(
    *,
    trace_id: str,
    question_text: str,
    assistant_content: str,
    citations: list[dict[str, Any]],
    sentences: list[str],
    done_mode: str,
    scores: Any,
) -> None:
    async with httpx.AsyncClient(timeout=10.0) as trace_http_client:
        for score_name, score_val in scores.as_score_dict().items():
            await attach_score(
                trace_id,
                score_name,
                score_val,
                is_public_data=True,
                http_client=trace_http_client,
            )
        if done_mode == "normal" and sentences and should_sample_online_judge(trace_id):
            passage_snippets = [
                str(c["quote_span"])
                for c in citations
                if isinstance(c, dict) and c.get("quote_span")
            ]
            await maybe_run_online_judge_sample(
                trace_id=trace_id,
                question=question_text,
                passages=passage_snippets,
                answer=assistant_content,
                is_public_data=True,
                http_client=trace_http_client,
            )


async def _persist_assistant_turn(
    session: AsyncSession,
    *,
    scope: AccessScope,
    thread_id: uuid.UUID,
    question_text: str = "",
    emitted: list[StreamEvent],
    sentences: list[str],
    citations: list[dict[str, Any]],
    last_notice: dict[str, Any] | None,
    done_mode: str,
    trace_id: str | None,
    fallback_text: str | None,
    validation_traces: list[dict[str, Any]],
    retrieval_traces: list[dict[str, Any]],
) -> None:
    """Attach online trace scores, persist assistant turn, and write audit traces."""
    assistant_content = " ".join(sentences).strip() or (fallback_text or "")
    scores = run_online_checks(emitted)
    check_online_score_alert(scores, trace_id=trace_id)
    if trace_id:
        await _attach_turn_trace_scores(
            trace_id=trace_id,
            question_text=question_text,
            assistant_content=assistant_content,
            citations=citations,
            sentences=sentences,
            done_mode=done_mode,
            scores=scores,
        )

    assistant_msg = Message(
        thread_id=thread_id,
        role="assistant",
        content=assistant_content,
        citations=citations,
        notice=last_notice,
        done_mode=done_mode,
        trace_id=trace_id,
    )
    session.add(assistant_msg)
    await session.flush()
    for traces, action, payload_key in (
        (validation_traces, "response_withheld", "events"),
        (retrieval_traces, "idk_retrieval_trace", "traces"),
    ):
        if traces:
            await write_audit_event(
                session,
                actor_id=scope.user_id,
                action=action,
                target_type="message",
                target_id=str(assistant_msg.id),
                metadata={"thread_id": str(thread_id), "trace_id": trace_id, payload_key: traces},
            )
    await session.execute(
        update(Thread).where(Thread.id == thread_id).values(updated_at=datetime.now(UTC))
    )
    await session.commit()


async def _stream_chat_sse_frames(
    *,
    question_text: str,
    scope: AccessScope,
    thread_id: uuid.UUID,
    history: list[dict[str, str]],
    graph_runner: GraphEventRunner,
    read_factory: SessionFactory,
    write_factory: SessionFactory,
    daily_spend_limiter: DailySpendLimiter,
    release_slot: Callable[[], None],
) -> AsyncIterator[str]:
    emitted: list[StreamEvent] = []
    sentences: list[str] = []
    citations: list[dict[str, Any]] = []
    last_notice: dict[str, Any] | None = None
    done_mode = "normal"
    trace_id: str | None = None
    fallback_text: str | None = None
    request_cost_usd = 0.0
    validation_traces: list[dict[str, Any]] = []
    retrieval_traces: list[dict[str, Any]] = []
    was_cache_hit = False

    def _add_cost(usd: float) -> None:
        nonlocal request_cost_usd
        request_cost_usd += usd

    async def _iter_stream_events() -> AsyncIterator[StreamEvent]:
        if graph_runner is _default_graph_runner:
            async for ev in _default_graph_runner(
                question_text,
                scope,
                history,
                read_session_factory=read_factory,
                write_session_factory=write_factory,
                on_usage_cost=_add_cost,
                on_validation_trace=validation_traces.append,
                on_retrieval_trace=retrieval_traces.append,
            ):
                yield ev
            return
        async with read_factory() as read_session:
            async for ev in graph_runner(question_text, scope, history, read_session):
                yield ev

    try:
        async for event in _iter_stream_events():
            emitted.append(event)
            if isinstance(event, SentenceEvent):
                sentences.append(event.text)
                citations.extend(c.model_dump(mode="json") for c in event.citations)
            elif isinstance(event, NoticeEvent):
                last_notice = event.model_dump(mode="json")
            elif isinstance(event, (RefusalEvent, IdkEvent, ErrorEvent)):
                fallback_text = event.message
            elif isinstance(event, ClarifyEvent):
                fallback_text = event.question
            elif isinstance(event, DoneEvent):
                done_mode = event.mode
                trace_id = event.trace_id
                was_cache_hit = bool(event.cached)
            yield format_sse_event(event)
    finally:
        release_slot()
        if not was_cache_hit and request_cost_usd > 0.0:
            await daily_spend_limiter.record_spend(request_cost_usd)

    async with write_factory() as persist_session:
        await _persist_assistant_turn(
            persist_session,
            scope=scope,
            thread_id=thread_id,
            question_text=question_text,
            emitted=emitted,
            sentences=sentences,
            citations=citations,
            last_notice=last_notice,
            done_mode=done_mode,
            trace_id=trace_id,
            fallback_text=fallback_text,
            validation_traces=validation_traces,
            retrieval_traces=retrieval_traces,
        )


@router.post("/stream")
async def chat_stream(
    request: Request,
    body: ChatStreamRequest,
    scope: Annotated[AccessScope, Depends(get_current_scope)],
    graph_runner: Annotated[GraphEventRunner, Depends(get_chat_graph_runner)],
    rate_limiter: Annotated[SlidingWindowRateLimiter, Depends(get_rate_limiter)],
    daily_spend_limiter: Annotated[DailySpendLimiter, Depends(get_daily_spend_limiter)],
    concurrency_guard: Annotated[GlobalConcurrencyGuard, Depends(get_concurrency_guard)],
    bulk_detector: Annotated[BulkExtractionDetector, Depends(get_bulk_detector)],
) -> StreamingResponse:
    """Stream validated SSE events for an analyst question and persist the completed turn."""
    question_text = body.question.strip()
    now = datetime.now(UTC)

    async with _open_dep_session(request, get_db) as write_session:
        await _enforce_chat_guards(
            scope=scope,
            question_text=question_text,
            thread_id=body.thread_id,
            now=now,
            session=write_session,
            rate_limiter=rate_limiter,
            daily_spend_limiter=daily_spend_limiter,
            bulk_detector=bulk_detector,
        )

    maybe_release = await concurrency_guard.acquire_slot()
    release_slot = maybe_release if callable(maybe_release) else concurrency_guard.release_slot
    hand_off_to_stream = False
    try:
        async with _open_dep_session(request, get_db) as write_session:
            thread, history = await _resolve_thread_and_save_user_message(
                write_session,
                scope=scope,
                thread_id=body.thread_id,
                question_text=question_text,
                now=now,
            )
            thread_id = thread.id

        stream = _stream_chat_sse_frames(
            question_text=question_text,
            scope=scope,
            thread_id=thread_id,
            history=history,
            graph_runner=graph_runner,
            read_factory=lambda: _open_dep_session(request, get_read_db),
            write_factory=lambda: _open_dep_session(request, get_db),
            daily_spend_limiter=daily_spend_limiter,
            release_slot=release_slot,
        )
        response = StreamingResponse(
            stream,
            media_type="text/event-stream",
            headers={
                "Cache-Control": "no-cache",
                "Connection": "keep-alive",
                "X-Thread-Id": str(thread_id),
            },
        )
        hand_off_to_stream = True
        return response
    finally:
        if not hand_off_to_stream:
            release_slot()
