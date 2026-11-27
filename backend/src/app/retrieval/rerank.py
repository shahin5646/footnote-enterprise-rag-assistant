"""Cohere Rerank v3.5 client for hosted cross-encoder re-ranking.

Implements M2.2 hosted re-ranking over candidate pools (e.g. top-20 vector search).
Enforces:
- Public SEC data only: assert_egress_allowed(is_public_data=True).
- Breadcrumb header included: f"{header}\\n\\n{text}".
- Hard spend ceiling: <= $0.10 total across evaluation run.
- Immediate stop on HTTP 402 (Payment Required) or 429 (Rate Limit).
- Roundtrip latency recorded per query.
"""

from __future__ import annotations

import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

import httpx
import structlog
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import defer

from app.auth.scope import AccessScope
from app.core.config import settings
from app.core.security import assert_egress_allowed
from app.db.models import Chunk
from app.resilience.retry import (
    CircuitBreaker,
    CircuitBreakerOpenError,
    DeadlineExceededError,
    NonRetryableProviderError,
    RetryableProviderError,
    RetryEvent,
    call_with_retry,
)
from app.retrieval.scope_filter import build_scope_filter

logger = structlog.get_logger(__name__)

# Cumulative spend tracking for the reranker process
_CUMULATIVE_RERANK_SPEND_USD: float = 0.0
# Cohere Rerank v3.5 pricing: $2.00 per 1,000 search units ($0.002 per search unit)
COST_PER_SEARCH_UNIT_USD: float = 0.002
SPEND_CEILING_USD: float = 0.10


class RerankError(RuntimeError):
    """Raised when re-ranking encounters an API, gateway, or HTTP failure."""


class RerankBudgetExceededError(RerankError):
    """Raised when re-ranking spend exceeds the spend ceiling."""


@dataclass(frozen=True)
class RerankOutcome:
    """Result from hosted reranking or deterministic vector-order fallback."""

    chunks: list[Chunk]
    latency_ms: float
    metadata: dict[str, Any]
    fallback_used: bool = False
    event_name: str | None = None


def get_cumulative_rerank_spend() -> float:
    """Return cumulative spend on Cohere rerank in USD."""
    return _CUMULATIVE_RERANK_SPEND_USD


def reset_cumulative_rerank_spend() -> None:
    """Reset cumulative spend tracker (used for tests or isolated evaluation runs)."""
    global _CUMULATIVE_RERANK_SPEND_USD
    _CUMULATIVE_RERANK_SPEND_USD = 0.0


def format_chunk_document(chunk: Chunk) -> str:
    """Format chunk for reranking including breadcrumb header.

    Pre-registered M2.2 decision: Breadcrumb headers are explicitly included
    (f"{header}\\n\\n{text}") to supply provenance and temporal context so
    the cross-encoder attention mechanism distinguishes neighboring fiscal years.
    """
    header = getattr(chunk, "header", None)
    if not header:
        ticker = getattr(chunk, "company_ticker", "SEC")
        fy = getattr(chunk, "fiscal_year", 0)
        section = getattr(chunk, "section", "Item")
        header = f"{ticker} | 10-K | FY{fy} | {section}"
    text = getattr(chunk, "text", "")
    return f"{header}\n\n{text}"


def enforce_access_scope_on_chunks(
    chunks: list[Chunk],
    scope: AccessScope,
    context_label: str = "retrieval",
) -> list[Chunk]:
    """Single exit-gate function applying AccessScope verification on final retrieved chunks.

    Non-negotiable Rule 1 defense-in-depth:
    - If scope is unrestricted, all chunks pass. Only platform administrators or internal
      background tasks (e.g. AccessScope.create_admin_scope() or role='admin') may construct
      an unrestricted scope. Regular users/analysts NEVER receive unrestricted scopes.
    - If scope is restricted:
      * Every chunk MUST have a non-empty company_ticker string attribute. A missing or None
        company_ticker is an explicit access control failure and raises PermissionError.
      * The chunk's company_ticker must be explicitly permitted by scope.allows_ticker(ticker).
    """
    if scope is None:
        raise PermissionError(f"AccessScope violation in {context_label}: scope cannot be None.")
    if scope.is_unrestricted:
        return chunks

    for c in chunks:
        ticker = getattr(c, "company_ticker", None)
        chunk_id = getattr(c, "id", "unknown")
        if not ticker or not isinstance(ticker, str) or not ticker.strip():
            raise PermissionError(
                f"AccessScope post-{context_label} violation: chunk {chunk_id} "
                f"is missing a valid company_ticker (found: {ticker!r})."
            )
        if not scope.allows_ticker(ticker):
            raise PermissionError(
                f"AccessScope post-{context_label} violation: chunk {chunk_id} "
                f"has company_ticker '{ticker}' not permitted in scope tickers {scope.allowed_tickers}."
            )
    return chunks


def _check_rerank_spend_ceiling() -> None:
    """Abort before a Cohere call if cumulative spend would breach SPEND_CEILING_USD."""
    if _CUMULATIVE_RERANK_SPEND_USD + COST_PER_SEARCH_UNIT_USD > SPEND_CEILING_USD:
        projected = _CUMULATIVE_RERANK_SPEND_USD + COST_PER_SEARCH_UNIT_USD
        raise RerankBudgetExceededError(
            f"Spend ceiling exceeded: cumulative spend ${_CUMULATIVE_RERANK_SPEND_USD:.6f} + "
            f"estimated call ${projected:.6f} > ceiling ${SPEND_CEILING_USD:.2f}"
        )


def _charge_rerank_attempt_unit() -> float:
    """Record one Cohere search-unit charge for a billed attempt that may retry."""
    global _CUMULATIVE_RERANK_SPEND_USD
    _CUMULATIVE_RERANK_SPEND_USD += COST_PER_SEARCH_UNIT_USD
    return COST_PER_SEARCH_UNIT_USD


def _raise_for_cohere_status(resp: httpx.Response) -> None:
    """Map Cohere HTTP status codes, halting on 402/429/4xx and retrying only 5xx."""
    if resp.status_code == 402:
        raise NonRetryableProviderError(
            "Cohere API returned HTTP 402 Payment Required: account quota exhausted or spend ceiling hit.",
            status_code=402,
            reason="http_402",
        )
    if resp.status_code == 429:
        raise NonRetryableProviderError(
            "Cohere API returned HTTP 429 Rate Limit Exceeded: backoff required; halting.",
            status_code=429,
            reason="http_429",
        )
    if 400 <= resp.status_code < 500:
        raise NonRetryableProviderError(
            f"Cohere API error HTTP {resp.status_code}: {resp.text}",
            status_code=resp.status_code,
            reason=f"http_{resp.status_code}",
        )
    if resp.status_code >= 500:
        raise RetryableProviderError(
            f"Cohere API error HTTP {resp.status_code}: {resp.text}",
            status_code=resp.status_code,
            reason=f"http_{resp.status_code}",
        )
    if resp.status_code != 200:
        raise NonRetryableProviderError(
            f"Cohere API error HTTP {resp.status_code}: {resp.text}",
            status_code=resp.status_code,
            reason=f"http_{resp.status_code}",
        )


async def _post_cohere_with_retry(
    *,
    url: str,
    headers: dict[str, str],
    payload: dict[str, Any],
    timeout: float,
    client: httpx.AsyncClient | None,
    max_retries: int | None,
    deadline_s: float | None,
    breaker: CircuitBreaker | None,
    retry_events: list[RetryEvent] | None,
    sleep_fn: Callable[[float], Awaitable[None]] | None,
    clock: Callable[[], float] | None,
) -> tuple[dict[str, Any], float, int]:
    """Post Cohere rerank request under bounded retries, tracking retry spend and attempt count."""
    attempt_spend = 0.0
    attempts = 0

    async def _post_once(timeout_budget: float) -> dict[str, Any]:
        nonlocal attempt_spend, attempts
        _check_rerank_spend_ceiling()

        attempts += 1
        attempt_timeout = min(timeout, max(timeout_budget, 0.5))
        should_close_client = client is None
        req_client = httpx.AsyncClient(timeout=attempt_timeout) if client is None else client

        try:
            resp = await req_client.post(url, headers=headers, json=payload, timeout=attempt_timeout)
        except httpx.TimeoutException as exc:
            attempt_spend += _charge_rerank_attempt_unit()
            raise RetryableProviderError(
                f"Cohere Rerank API timed out after {timeout}s: {exc}",
                reason=type(exc).__name__.lower(),
            ) from exc
        except httpx.ConnectError as exc:
            attempt_spend += _charge_rerank_attempt_unit()
            raise RetryableProviderError(
                f"Cohere Rerank API network connection error: {exc}",
                reason=type(exc).__name__.lower(),
            ) from exc
        except httpx.RequestError as exc:
            raise NonRetryableProviderError(
                f"Cohere Rerank API network connection error: {exc}",
                reason=type(exc).__name__.lower(),
            ) from exc
        finally:
            if should_close_client:
                await req_client.aclose()

        try:
            _raise_for_cohere_status(resp)
        except RetryableProviderError:
            attempt_spend += _charge_rerank_attempt_unit()
            raise
        return resp.json()

    retry_kwargs: dict[str, Any] = {
        "max_retries": max_retries,
        "deadline_s": deadline_s,
        "breaker": breaker,
        "retry_events": retry_events,
    }
    if sleep_fn is not None:
        retry_kwargs["sleep_fn"] = sleep_fn
    if clock is not None:
        retry_kwargs["clock"] = clock

    try:
        data = await call_with_retry(_post_once, **retry_kwargs)
    except (NonRetryableProviderError, RetryableProviderError, CircuitBreakerOpenError) as exc:
        raise RerankError(str(exc)) from exc
    except DeadlineExceededError as exc:
        raise RerankError(f"Cohere Rerank API retry deadline exceeded: {exc}") from exc
    return data, attempt_spend, attempts


def _score_and_filter_reranked_chunks(
    chunks: list[Chunk],
    results: list[dict[str, Any]],
    *,
    scope: AccessScope,
    relevance_threshold: float | None,
) -> list[Chunk]:
    """Attach Cohere relevance scores, verify output AccessScope, and enforce the score floor."""
    reranked_chunks: list[Chunk] = []
    for r in results:
        idx = r["index"]
        score = float(r["relevance_score"])
        c: Any = chunks[idx]
        c.relevance_score = score
        # Mirror score into similarity_score/distance for downstream eval & cache metrics.
        c.similarity_score = score
        c.distance = 1.0 - score
        reranked_chunks.append(c)

    # Rule 1 single exit gate before applying relevance cutoff.
    enforce_access_scope_on_chunks(reranked_chunks, scope=scope, context_label="rerank")

    if relevance_threshold is None:
        return reranked_chunks
    filtered_chunks: list[Chunk] = []
    for c in reranked_chunks:
        rel_score: float | None = getattr(c, "relevance_score", None)
        if rel_score is not None and rel_score >= relevance_threshold:
            filtered_chunks.append(c)
    return filtered_chunks


async def rerank_chunks(
    query: str,
    chunks: list[Chunk],
    scope: AccessScope,
    top_n: int = 5,
    relevance_threshold: float | None = 0.40,
    is_public_data: bool = True,
    client: httpx.AsyncClient | None = None,
    *,
    max_retries: int | None = None,
    deadline_s: float | None = None,
    breaker: CircuitBreaker | None = None,
    retry_events: list[RetryEvent] | None = None,
    sleep_fn: Callable[[float], Awaitable[None]] | None = None,
    clock: Callable[[], float] | None = None,
) -> tuple[list[Chunk], float, dict[str, Any]]:
    """Re-rank candidate chunks using Cohere rerank-v3.5 with bounded retries on 5xx/timeout/connect.

    Args:
        query: User search query string.
        chunks: Candidate Chunk objects (e.g. top-20 from vector search).
        scope: Required AccessScope to verify post-rerank data isolation (defense-in-depth).
        top_n: Number of top re-ranked chunks to return.
        relevance_threshold: Minimum relevance score floor (default 0.40; dev evaluable score 0.75-0.96).
        is_public_data: Guard ensuring only public SEC data is transmitted.
        client: Optional httpx.AsyncClient instance for testing or connection reuse.

    Returns:
        tuple of:
          - reranked_chunks: list[Chunk] sorted by relevance_score descending (top_n)
          - latency_ms: float roundtrip time in milliseconds
          - metadata: dict with search_units, spend_usd, cumulative_spend_usd
    """
    global _CUMULATIVE_RERANK_SPEND_USD

    assert_egress_allowed(is_public_data=is_public_data)
    if not chunks:
        return [], 0.0, {"search_units": 0, "spend_usd": 0.0, "cumulative_spend_usd": _CUMULATIVE_RERANK_SPEND_USD}

    enforce_access_scope_on_chunks(chunks, scope=scope, context_label="rerank_input")
    _check_rerank_spend_ceiling()

    api_key = (settings.COHERE_API_KEY or "").strip()
    if not api_key:
        if client is not None:
            api_key = "test-mock-cohere-key"
        else:
            raise RerankError("COHERE_API_KEY is not configured in settings or environment.")

    documents = [format_chunk_document(c) for c in chunks]
    payload: dict[str, Any] = {
        "model": settings.COHERE_RERANK_MODEL,
        "query": query,
        "documents": documents,
        "top_n": min(top_n, len(documents)),
        "return_documents": False,
    }
    headers = {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
    }

    overall_start_t = time.perf_counter()
    data, attempt_spend, attempts = await _post_cohere_with_retry(
        url=settings.COHERE_API_URL,
        headers=headers,
        payload=payload,
        timeout=settings.COHERE_TIMEOUT_SECONDS,
        client=client,
        max_retries=max_retries,
        deadline_s=deadline_s,
        breaker=breaker,
        retry_events=retry_events,
        sleep_fn=sleep_fn,
        clock=clock,
    )
    latency_ms = (time.perf_counter() - overall_start_t) * 1000.0

    meta = data.get("meta", {})
    billed_units = meta.get("billed_units", {})
    search_units = int(billed_units.get("search_units", 1))
    call_spend = search_units * COST_PER_SEARCH_UNIT_USD
    _CUMULATIVE_RERANK_SPEND_USD += call_spend

    reranked_chunks = _score_and_filter_reranked_chunks(
        chunks,
        data.get("results", []),
        scope=scope,
        relevance_threshold=relevance_threshold,
    )
    metadata = {
        "search_units": search_units,
        "spend_usd": attempt_spend + call_spend,
        "cumulative_spend_usd": _CUMULATIVE_RERANK_SPEND_USD,
        "attempts": attempts,
        "rerank_model": settings.COHERE_RERANK_MODEL,
        "candidate_count": len(chunks),
        "top_n": len(reranked_chunks),
        "latency_ms": latency_ms,
    }
    return reranked_chunks, latency_ms, metadata


async def expand_table_parts(
    session: AsyncSession,
    chunks: list[Chunk],
    scope: AccessScope,
) -> list[Chunk]:
    """Expand multi-part tables to preserve table contiguity.

    For any chunk in `chunks` that has `table_group` set and `table_part` is not None:
    Queries the database for all sibling parts sharing the same (filing_id, table_group)
    ordered by table_part ascending, preserving AccessScope at query time.
    Replaces the first occurrence of the table chunk with all parts in sequence,
    and omits subsequent duplicates from the same table group.
    """
    if not chunks:
        return []

    enforce_access_scope_on_chunks(chunks, scope=scope, context_label="expand_input")

    expanded: list[Chunk] = []
    expanded_table_groups: set[str] = set()

    for c in chunks:
        t_group = getattr(c, "table_group", None)
        t_part = getattr(c, "table_part", None)

        if t_group is not None and t_part is not None:
            if t_group in expanded_table_groups:
                continue
            expanded_table_groups.add(t_group)

            stmt = (
                select(Chunk)
                .options(defer(Chunk.embedding), defer(Chunk.tsv))
                .where(
                    Chunk.filing_id == c.filing_id,
                    Chunk.table_group == t_group,
                )
                .order_by(Chunk.table_part.asc())
                .where(build_scope_filter(scope))
            )

            result = await session.execute(stmt)
            siblings = list(result.scalars().all())

            if siblings:
                for sib in siblings:
                    if getattr(sib, "distance", None) is None and getattr(c, "distance", None) is not None:
                        sib.distance = c.distance
                    if getattr(sib, "similarity_score", None) is None and getattr(c, "similarity_score", None) is not None:
                        sib.similarity_score = c.similarity_score
                    if getattr(sib, "ts_rank", None) is None and getattr(c, "ts_rank", None) is not None:
                        sib.ts_rank = c.ts_rank
                    if getattr(sib, "rrf_score", None) is None and getattr(c, "rrf_score", None) is not None:
                        sib.rrf_score = c.rrf_score
                expanded.extend(siblings)
            else:
                expanded.append(c)
        else:
            expanded.append(c)

    # Post-expansion AccessScope re-check on the FINAL list (Rule 1 single exit gate)
    return enforce_access_scope_on_chunks(expanded, scope=scope, context_label="expansion")


async def rerank_chunks_with_fallback(
    query: str,
    chunks: list[Chunk],
    scope: AccessScope,
    *,
    top_n: int = 5,
    relevance_threshold: float | None = 0.40,
    is_public_data: bool = True,
    client: httpx.AsyncClient | None = None,
    max_retries: int | None = None,
    deadline_s: float | None = None,
    breaker: CircuitBreaker | None = None,
    retry_events: list[RetryEvent] | None = None,
    sleep_fn: Callable[[float], Awaitable[None]] | None = None,
    clock: Callable[[], float] | None = None,
) -> RerankOutcome:
    """Run Cohere reranking and fall back to vector order + 'reranker_fallback' on failure (§8a, §9a).

    Security violations (PermissionError, missing AccessScope) NEVER fall back and always raise.
    """
    enforce_access_scope_on_chunks(chunks, scope=scope, context_label="rerank_fallback_input")
    if not chunks:
        return RerankOutcome(chunks=[], latency_ms=0.0, metadata={}, fallback_used=False)

    start_t = time.perf_counter()
    try:
        reranked, latency_ms, meta = await rerank_chunks(
            query,
            chunks,
            scope,
            top_n=top_n,
            relevance_threshold=relevance_threshold,
            is_public_data=is_public_data,
            client=client,
            max_retries=max_retries,
            deadline_s=deadline_s,
            breaker=breaker,
            retry_events=retry_events,
            sleep_fn=sleep_fn,
            clock=clock,
        )
        return RerankOutcome(chunks=reranked, latency_ms=latency_ms, metadata=meta, fallback_used=False)
    except (RerankError, httpx.HTTPError, TimeoutError) as exc:
        elapsed_ms = (time.perf_counter() - start_t) * 1000.0
        # Preserve incoming vector similarity ordering safely within AccessScope.
        fallback_slice = enforce_access_scope_on_chunks(
            list(chunks[:top_n]),
            scope=scope,
            context_label="reranker_fallback",
        )
        logger.warning(
            "reranker_fallback triggered; serving vector order (count=%d, reason=%s)",
            len(fallback_slice),
            type(exc).__name__,
        )
        return RerankOutcome(
            chunks=fallback_slice,
            latency_ms=elapsed_ms,
            metadata={"event": "reranker_fallback", "reason": type(exc).__name__, "top_n": len(fallback_slice)},
            fallback_used=True,
            event_name="reranker_fallback",
        )


def select_balanced_reranked_chunks(
    chunks: list[Chunk],
    sub_queries: list[Any],
    *,
    max_chunks: int = 10,
) -> list[Chunk]:
    """Keep up to `max_chunks` without letting one filing/year starve others in multi-target queries."""
    if not chunks or max_chunks <= 0:
        return []
    targets: list[tuple[str, int | None]] = []
    for sq in sub_queries:
        key = (str(getattr(sq, "ticker", "") or "").upper(), getattr(sq, "fiscal_year", None))
        if key[0] and key not in targets:
            targets.append(key)
    if len(targets) <= 1 or len(chunks) <= max_chunks:
        return list(chunks[:max_chunks])

    def _chunk_score(ch: Chunk) -> float:
        rel = getattr(ch, "relevance_score", None)
        if rel is not None:
            return float(rel)
        sim = getattr(ch, "similarity_score", None)
        return float(sim) if sim is not None else 0.0

    def _matches_target(ch: Chunk, target: tuple[str, int | None]) -> bool:
        tkr, fy = target
        if str(getattr(ch, "company_ticker", "") or "").upper() != tkr:
            return False
        return fy is None or getattr(ch, "fiscal_year", None) == fy

    per_target_quota = max(1, max_chunks // len(targets))
    selected: list[Chunk] = []
    selected_ids: set[int] = set()

    # Pass 1: reserve top-scoring chunks for each planned (ticker, fiscal_year) target.
    for target in targets:
        taken = 0
        for ch in chunks:
            if id(ch) in selected_ids:
                continue
            if _matches_target(ch, target):
                selected.append(ch)
                selected_ids.add(id(ch))
                taken += 1
                if taken >= per_target_quota or len(selected) >= max_chunks:
                    break
        if len(selected) >= max_chunks:
            break

    # Pass 2: backfill any unused budget with highest global-scoring chunks.
    if len(selected) < max_chunks:
        for ch in chunks:
            if id(ch) in selected_ids:
                continue
            selected.append(ch)
            selected_ids.add(id(ch))
            if len(selected) >= max_chunks:
                break

    selected.sort(key=_chunk_score, reverse=True)
    return selected
