"""Exact (Redis) + semantic (pgvector) answer cache with scope, version, and invalidation controls (§9)."""

from __future__ import annotations

import contextlib
import hashlib
import json
import logging
import math
import re
import time
from collections.abc import Awaitable, Callable, Iterable, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any, Literal

from sqlalchemy import select, update
from sqlalchemy.exc import DBAPIError, SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth.scope import AccessScope
from app.core.config import settings
from app.db.models import AnswerCache, Chunk
from app.graph.state import AnalyzeResult, SubQuery
from app.resilience.redis_client import AsyncRedisClient, RedisUnavailableError

logger = logging.getLogger(__name__)

CacheLayer = Literal["exact", "semantic"]
EquivalenceChecker = Callable[[str, str], Awaitable[bool]]

def canonicalize_cache_query(
    question: str,
    analyzed: AnalyzeResult | None = None,
) -> str:
    """Normalize whitespace while preserving natural syntax so embeddings retain high paraphrase cosine."""
    return re.sub(r"\s+", " ", (question or "").strip())


def _normalize_question(question: str) -> str:
    return re.sub(r"\s+", " ", (question or "").strip().lower())


def _normalize_upper(values: Iterable[str]) -> list[str]:
    return sorted({v.strip().upper() for v in values if v.strip()})


def _normalize_scope_parts(
    resolved_companies: Iterable[str],
    resolved_fiscal_years: Iterable[int],
    resolved_filing_types: Iterable[str] = (),
) -> tuple[list[str], list[int], list[str]]:
    return (
        _normalize_upper(resolved_companies),
        sorted({int(y) for y in resolved_fiscal_years}),
        _normalize_upper(resolved_filing_types),
    )


def _ensure_aware_utc(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        return dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC)


def cosine_similarity(vec_a: Sequence[float], vec_b: Sequence[float]) -> float:
    """Compute cosine similarity cleanly in pure Python for threshold calibration & offline replay."""
    if not vec_a or len(vec_a) != len(vec_b):
        return 0.0
    dot = sum(a * b for a, b in zip(vec_a, vec_b, strict=True))
    na = math.sqrt(sum(a * a for a in vec_a))
    nb = math.sqrt(sum(b * b for b in vec_b))
    if na <= 0.0 or nb <= 0.0:
        return 0.0
    return max(-1.0, min(1.0, dot / (na * nb)))


def build_scope_key(
    *,
    scope: AccessScope,
    resolved_companies: Iterable[str],
    resolved_fiscal_years: Iterable[int],
    resolved_filing_types: Iterable[str] = (),
    index_version: str,
    prompt_version: str,
    model_version: str,
) -> str:
    """Build deterministic readable scope identifier for hard isolation and observability logs."""
    companies, years, forms = _normalize_scope_parts(
        resolved_companies, resolved_fiscal_years, resolved_filing_types
    )
    return (
        f"{scope.coverage_hash()[:16]}"
        f"|t={','.join(companies) or '*'}"
        f"|fy={','.join(str(y) for y in years) or '*'}"
        f"|f={','.join(forms) or '*'}"
        f"|idx={index_version.strip()}"
        f"|p={prompt_version.strip()}"
        f"|m={model_version.strip()}"
    )


def build_cache_key(
    *,
    scope: AccessScope,
    question: str,
    resolved_companies: Iterable[str],
    resolved_fiscal_years: Iterable[int],
    resolved_filing_types: Iterable[str] = (),
    index_version: str,
    prompt_version: str,
    model_version: str,
) -> str:
    """Build deterministic SHA-256 cache key isolating coverage, entities, FYs, forms, and versions."""
    norm_q = _normalize_question(question)
    companies, years, forms = _normalize_scope_parts(
        resolved_companies, resolved_fiscal_years, resolved_filing_types
    )
    payload = (
        f"{scope.coverage_hash()}|{norm_q}|{','.join(companies)}|{','.join(str(y) for y in years)}"
        f"|{','.join(forms)}|{index_version.strip()}|{prompt_version.strip()}|{model_version.strip()}"
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def build_evidence_cache_key(
    *,
    scope: AccessScope,
    ticker: str,
    fiscal_year: int | None,
    query_text: str,
    keyword_query: str | None = None,
    filing_types: Iterable[str] = (),
    index_version: str,
) -> str:
    """Build deterministic SHA-256 key for Tier 2b scoped chunk-id/score evidence cache."""
    if scope is None:
        raise PermissionError("AccessScope is strictly required for evidence cache key construction.")
    norm_tkr = ticker.strip().upper()
    norm_fy = str(fiscal_year) if fiscal_year is not None else "*"
    norm_forms = ",".join(_normalize_upper(filing_types)) or "*"
    norm_q = _normalize_question(query_text)
    norm_kw = _normalize_question(keyword_query or "")
    payload = (
        f"{scope.coverage_hash()}|{norm_tkr}|{norm_fy}|{norm_forms}|"
        f"{norm_q}|{norm_kw}|{index_version.strip()}"
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class CachedEvidence:
    """Tier 2b cached scoped chunk IDs and Cohere relevance scores (text never stored in Redis)."""

    cache_key: str
    ticker: str
    fiscal_year: int | None
    items: list[tuple[str, float]]


@dataclass(frozen=True)
class CachedSentence:
    """Validated sentence + metadata citation payloads stored in cache."""

    text: str
    citations: list[dict[str, Any]]


@dataclass(frozen=True)
class CachedAnswer:
    """Replayed validated answer loaded verbatim from exact or semantic cache."""

    cache_key: str
    layer: CacheLayer
    sentences: list[CachedSentence]
    resolved_companies: list[str]
    resolved_fiscal_years: list[int]
    resolved_filing_types: list[str] = field(default_factory=list)
    similarity: float | None = None


@dataclass
class CacheStats:
    """Per-layer hit, miss, error, bypass, and store counters for §9 telemetry."""

    exact_hits: int = 0
    exact_misses: int = 0
    semantic_hits: int = 0
    semantic_misses: int = 0
    semantic_errors: int = 0
    evidence_hits: int = 0
    evidence_misses: int = 0
    equiv_calls: int = 0
    equiv_accepts: int = 0
    equiv_rejects: int = 0
    bypasses: int = 0
    stores: int = 0

    @property
    def exact_hit_rate(self) -> float:
        denom = self.exact_hits + self.exact_misses
        return round(self.exact_hits / denom, 4) if denom > 0 else 0.0

    @property
    def semantic_hit_rate(self) -> float:
        denom = self.semantic_hits + self.semantic_misses
        return round(self.semantic_hits / denom, 4) if denom > 0 else 0.0

    @property
    def overall_hit_rate(self) -> float:
        total = self.exact_hits + self.exact_misses
        return round((self.exact_hits + self.semantic_hits) / total, 4) if total > 0 else 0.0

    def snapshot(self) -> dict[str, Any]:
        """Return JSON-serializable snapshot of cumulative cache metrics."""
        return {
            "exact_hits": self.exact_hits,
            "exact_misses": self.exact_misses,
            "semantic_hits": self.semantic_hits,
            "semantic_misses": self.semantic_misses,
            "semantic_errors": self.semantic_errors,
            "evidence_hits": self.evidence_hits,
            "evidence_misses": self.evidence_misses,
            "equiv_calls": self.equiv_calls,
            "equiv_accepts": self.equiv_accepts,
            "equiv_rejects": self.equiv_rejects,
            "bypasses": self.bypasses,
            "stores": self.stores,
            "exact_hit_rate": self.exact_hit_rate,
            "semantic_hit_rate": self.semantic_hit_rate,
            "overall_hit_rate": self.overall_hit_rate,
        }


_GLOBAL_CACHE_METRICS = CacheStats()


def get_cache_metrics() -> CacheStats:
    """Return process-wide cumulative cache telemetry counters."""
    return _GLOBAL_CACHE_METRICS


def reset_cache_metrics() -> None:
    """Reset process-wide cumulative cache telemetry counters (used in tests/benchmarks)."""
    _GLOBAL_CACHE_METRICS.exact_hits = 0
    _GLOBAL_CACHE_METRICS.exact_misses = 0
    _GLOBAL_CACHE_METRICS.semantic_hits = 0
    _GLOBAL_CACHE_METRICS.semantic_misses = 0
    _GLOBAL_CACHE_METRICS.semantic_errors = 0
    _GLOBAL_CACHE_METRICS.evidence_hits = 0
    _GLOBAL_CACHE_METRICS.evidence_misses = 0
    _GLOBAL_CACHE_METRICS.equiv_calls = 0
    _GLOBAL_CACHE_METRICS.equiv_accepts = 0
    _GLOBAL_CACHE_METRICS.equiv_rejects = 0
    _GLOBAL_CACHE_METRICS.bypasses = 0
    _GLOBAL_CACHE_METRICS.stores = 0


def _serialize_sentences(sentences: Sequence[CachedSentence]) -> str:
    return json.dumps(
        [{"text": s.text, "citations": s.citations} for s in sentences],
        separators=(",", ":"),
    )


def _deserialize_sentences(raw_text: str) -> list[CachedSentence]:
    loaded = json.loads(raw_text)
    if not isinstance(loaded, list):
        return []
    out: list[CachedSentence] = []
    for item in loaded:
        if isinstance(item, dict) and isinstance(item.get("text"), str):
            cits = item.get("citations")
            out.append(
                CachedSentence(
                    text=item["text"],
                    citations=list(cits) if isinstance(cits, list) else [],
                )
            )
    return out


@dataclass(frozen=True)
class _ResolvedCacheScope:
    coverage_hash: str
    companies: list[str]
    years: list[int]
    forms: list[str]
    scope_key: str
    question_text: str


@dataclass(frozen=True)
class _SemanticMatch:
    entry: AnswerCache
    gate: str
    similarity: float
    matched_question: str
    sentences: list[CachedSentence]


class AnswerCacheService:
    """Two-tier answer cache: exact Redis match, then pgvector semantic cache with strict guards."""

    def __init__(
        self,
        *,
        redis_client: AsyncRedisClient | None = None,
        index_version: str | None = None,
        prompt_version: str | None = None,
        model_version: str | None = None,
        semantic_enabled: bool | None = None,
        semantic_threshold: float | None = None,
        candidate_threshold: float | None = None,
        equiv_enabled: bool | None = None,
        evidence_cache_enabled: bool | None = None,
        exact_ttl_seconds: int = settings.EXACT_CACHE_TTL_SECONDS,
        semantic_ttl_seconds: int = settings.SEMANTIC_CACHE_TTL_SECONDS,
        evidence_ttl_seconds: int = settings.TIER2B_EVIDENCE_CACHE_TTL_SECONDS,
        record_global_metrics: bool = True,
    ) -> None:
        self.redis_client = redis_client
        self.index_version = index_version or settings.CACHE_INDEX_VERSION
        self.prompt_version = prompt_version or settings.CACHE_PROMPT_VERSION
        self.model_version = model_version or settings.OPENAI_CHAT_MODEL
        self.semantic_enabled = (
            settings.SEMANTIC_CACHE_ENABLED if semantic_enabled is None else semantic_enabled
        )
        self.semantic_threshold = (
            settings.SEMANTIC_CACHE_THRESHOLD if semantic_threshold is None else semantic_threshold
        )
        raw_cand = (
            settings.SEMANTIC_CACHE_CANDIDATE_THRESHOLD
            if candidate_threshold is None
            else candidate_threshold
        )
        self.candidate_threshold = min(self.semantic_threshold, max(0.0, float(raw_cand)))
        self.equiv_enabled = (
            settings.SEMANTIC_CACHE_EQUIV_ENABLED if equiv_enabled is None else equiv_enabled
        )
        self.evidence_cache_enabled = (
            settings.TIER2B_EVIDENCE_CACHE_ENABLED
            if evidence_cache_enabled is None
            else evidence_cache_enabled
        )
        self.exact_ttl_seconds = max(1, exact_ttl_seconds)
        self.semantic_ttl_seconds = max(0, semantic_ttl_seconds)
        self.evidence_ttl_seconds = max(1, evidence_ttl_seconds)
        self.record_global_metrics = record_global_metrics
        self.stats = CacheStats()

    def _inc_stat(self, attr: str) -> None:
        setattr(self.stats, attr, getattr(self.stats, attr) + 1)
        if self.record_global_metrics:
            setattr(_GLOBAL_CACHE_METRICS, attr, getattr(_GLOBAL_CACHE_METRICS, attr) + 1)

    def record_semantic_error(self) -> None:
        """Record a semantic lookup/embed fallback error in local and global metrics."""
        self._inc_stat("semantic_errors")

    def scope_key_for(self, scope: AccessScope, analyzed: AnalyzeResult) -> str:
        """Compute readable hard-filter scope key for structured cache logs."""
        return build_scope_key(
            scope=scope,
            resolved_companies=analyzed.resolved_tickers,
            resolved_fiscal_years=analyzed.resolved_fiscal_years,
            resolved_filing_types=analyzed.resolved_filing_types,
            index_version=self.index_version,
            prompt_version=self.prompt_version,
            model_version=self.model_version,
        )

    def key_for(self, scope: AccessScope, analyzed: AnalyzeResult) -> str:
        """Compute canonical exact cache key for one scope + analyzed query."""
        return build_cache_key(
            scope=scope,
            question=analyzed.rewritten_question or analyzed.original_question,
            resolved_companies=analyzed.resolved_tickers,
            resolved_fiscal_years=analyzed.resolved_fiscal_years,
            resolved_filing_types=analyzed.resolved_filing_types,
            index_version=self.index_version,
            prompt_version=self.prompt_version,
            model_version=self.model_version,
        )

    def _resolve_scope(self, scope: AccessScope, analyzed: AnalyzeResult) -> _ResolvedCacheScope:
        companies, years, forms = _normalize_scope_parts(
            analyzed.resolved_tickers,
            analyzed.resolved_fiscal_years,
            analyzed.resolved_filing_types,
        )
        return _ResolvedCacheScope(
            coverage_hash=scope.coverage_hash(),
            companies=companies,
            years=years,
            forms=forms,
            scope_key=self.scope_key_for(scope, analyzed),
            question_text=analyzed.rewritten_question or analyzed.original_question,
        )

    async def lookup_exact(
        self,
        *,
        scope: AccessScope,
        analyzed: AnalyzeResult,
        bypass_cache: bool = False,
    ) -> CachedAnswer | None:
        """Tier 1 lookup: exact normalized match in Redis with hard scope validation."""
        t0 = time.perf_counter()
        resolved = self._resolve_scope(scope, analyzed)
        if bypass_cache:
            self._inc_stat("bypasses")
            logger.info(
                "cache_lookup hit=false layer=exact reason=bypass scope_key=%s latency_ms=%.2f",
                resolved.scope_key,
                (time.perf_counter() - t0) * 1000.0,
            )
            return None

        c_key = self.key_for(scope, analyzed)
        if self.redis_client is not None:
            redis_key = f"fn:cache:v1:{c_key}"
            try:
                raw = await self.redis_client.command("GET", redis_key)
                if isinstance(raw, str) and raw:
                    payload = json.loads(raw)
                    if (
                        payload.get("coverage_hash") == resolved.coverage_hash
                        and payload.get("resolved_companies") == resolved.companies
                        and payload.get("resolved_fiscal_years") == resolved.years
                        and payload.get("resolved_filing_types", []) == resolved.forms
                        and payload.get("index_version") == self.index_version
                        and payload.get("prompt_version") == self.prompt_version
                        and payload.get("model_version") == self.model_version
                    ):
                        sents = _deserialize_sentences(payload["answer_json"])
                        if sents:
                            self._inc_stat("exact_hits")
                            logger.info(
                                "cache_lookup hit=true layer=exact similarity=1.0000 "
                                "matched_question=%r scope_key=%s latency_ms=%.2f",
                                resolved.question_text[:120],
                                resolved.scope_key,
                                (time.perf_counter() - t0) * 1000.0,
                            )
                            return CachedAnswer(
                                cache_key=c_key,
                                layer="exact",
                                sentences=sents,
                                resolved_companies=resolved.companies,
                                resolved_fiscal_years=resolved.years,
                                resolved_filing_types=resolved.forms,
                                similarity=1.0,
                            )
            except (RedisUnavailableError, json.JSONDecodeError, KeyError, TypeError):
                pass

        self._inc_stat("exact_misses")
        logger.info(
            "cache_lookup hit=false layer=exact reason=miss scope_key=%s latency_ms=%.2f",
            resolved.scope_key,
            (time.perf_counter() - t0) * 1000.0,
        )
        return None

    async def _fetch_semantic_shortlist(
        self,
        session: AsyncSession,
        resolved: _ResolvedCacheScope,
        query_embedding: Sequence[float],
        cutoff: datetime,
        limit: int,
    ) -> list[Any]:
        dist_expr = AnswerCache.question_embedding.cosine_distance(list(query_embedding)).label(
            "dist"
        )
        stmt = (
            select(AnswerCache, dist_expr)
            .where(AnswerCache.is_valid.is_(True))
            .where(AnswerCache.coverage_hash == resolved.coverage_hash)
            .where(AnswerCache.index_version == self.index_version)
            .where(AnswerCache.prompt_version == self.prompt_version)
            .where(AnswerCache.model_version == self.model_version)
            .where(AnswerCache.resolved_companies == resolved.companies)
            .where(AnswerCache.resolved_fiscal_years == resolved.years)
            .where(AnswerCache.resolved_filing_types == resolved.forms)
            .where(AnswerCache.question_embedding.is_not(None))
        )
        if self.semantic_ttl_seconds > 0:
            stmt = stmt.where(AnswerCache.created_at >= cutoff)
        stmt = stmt.order_by(dist_expr).limit(limit)
        res = await session.execute(stmt)
        if hasattr(res, "all"):
            return list(res.all())
        row = res.first()
        return [row] if row is not None else []

    async def _check_candidate_equivalence(
        self,
        incoming_q: str,
        cached_q: str,
        sim: float,
        scope_key: str,
        equivalence_checker: EquivalenceChecker,
    ) -> bool:
        self._inc_stat("equiv_calls")
        try:
            is_equiv = await equivalence_checker(incoming_q, cached_q)
        except Exception as eq_exc:  # noqa: BLE001
            self.record_semantic_error()
            logger.warning(
                "cache_equiv_error error_type=%s similarity=%.4f scope_key=%s",
                type(eq_exc).__name__,
                sim,
                scope_key,
            )
            is_equiv = False
        self._inc_stat("equiv_accepts" if is_equiv else "equiv_rejects")
        return is_equiv

    async def _select_semantic_candidate(
        self,
        rows: Sequence[Any],
        resolved: _ResolvedCacheScope,
        cutoff: datetime,
        equivalence_checker: EquivalenceChecker | None,
    ) -> tuple[_SemanticMatch | None, str, float, str]:
        best_sim: float | None = None
        best_q = ""
        saw_expired = False
        saw_equiv_reject = False
        for row in rows:
            entry: AnswerCache = row[0]
            sim = 1.0 - float(row[1])
            matched_q = (entry.question_text or "")[:120]
            if best_sim is None:
                best_sim, best_q = sim, matched_q
            if (
                self.semantic_ttl_seconds > 0
                and entry.created_at is not None
                and _ensure_aware_utc(entry.created_at) < cutoff
            ):
                saw_expired = True
                continue

            if sim >= self.semantic_threshold:
                hit_gate = "direct"
            elif equivalence_checker is not None and sim >= self.candidate_threshold:
                if not await self._check_candidate_equivalence(
                    resolved.question_text,
                    entry.question_text,
                    sim,
                    resolved.scope_key,
                    equivalence_checker,
                ):
                    saw_equiv_reject = True
                    continue
                hit_gate = "equiv"
            else:
                continue

            sents = _deserialize_sentences(entry.answer_text)
            if sents:
                return _SemanticMatch(entry, hit_gate, sim, matched_q, sents), "", sim, best_q

        miss_reason = (
            "ttl_expired"
            if saw_expired and not saw_equiv_reject
            else ("equiv_rejected" if saw_equiv_reject else "below_threshold")
        )
        return None, miss_reason, best_sim if best_sim is not None else 0.0, best_q

    async def _bump_semantic_hit_count(
        self,
        entry: AnswerCache,
        read_session: AsyncSession,
        write_session: AsyncSession | None,
        scope_key: str,
    ) -> None:
        # Read-replica sessions cannot run writes; callers pass write_session for hit_count updates.
        upd_session = write_session if write_session is not None else read_session
        try:
            await upd_session.execute(
                update(AnswerCache)
                .where(AnswerCache.id == entry.id)
                .values(hit_count=(entry.hit_count or 0) + 1)
            )
            await upd_session.commit()
        except (SQLAlchemyError, DBAPIError, TimeoutError, OSError) as upd_exc:
            self.record_semantic_error()
            with contextlib.suppress(Exception):
                await upd_session.rollback()
            logger.warning(
                "cache_hit_count_update_failed error_type=%s scope_key=%s",
                type(upd_exc).__name__,
                scope_key,
            )

    async def lookup_semantic(
        self,
        *,
        scope: AccessScope,
        analyzed: AnalyzeResult,
        query_embedding: Sequence[float] | None = None,
        bypass_cache: bool = False,
        session: AsyncSession | None = None,
        write_session: AsyncSession | None = None,
        equivalence_checker: EquivalenceChecker | None = None,
    ) -> CachedAnswer | None:
        """Tier 2 lookup: scoped pgvector shortlist + optional gray-zone equivalence gate."""
        t0 = time.perf_counter()
        if bypass_cache or not self.semantic_enabled:
            return None

        resolved = self._resolve_scope(scope, analyzed)
        if session is None or query_embedding is None:
            self._inc_stat("semantic_misses")
            logger.info(
                "cache_lookup hit=false layer=semantic reason=%s scope_key=%s latency_ms=%.2f",
                "no_session" if session is None else "no_embedding",
                resolved.scope_key,
                (time.perf_counter() - t0) * 1000.0,
            )
            return None

        cutoff = datetime.now(UTC) - timedelta(seconds=self.semantic_ttl_seconds)
        equiv_checker = (
            equivalence_checker
            if (
                self.equiv_enabled
                and equivalence_checker is not None
                and self.candidate_threshold < self.semantic_threshold
            )
            else None
        )
        try:
            rows = await self._fetch_semantic_shortlist(
                session, resolved, query_embedding, cutoff, 3 if equiv_checker is not None else 1
            )
            if not rows:
                logger.info(
                    "cache_lookup hit=false layer=semantic reason=no_scoped_entry "
                    "best_similarity=none scope_key=%s latency_ms=%.2f",
                    resolved.scope_key,
                    (time.perf_counter() - t0) * 1000.0,
                )
                self._inc_stat("semantic_misses")
                return None

            match, miss_reason, best_sim, best_q = await self._select_semantic_candidate(
                rows, resolved, cutoff, equiv_checker
            )
            if match is not None:
                await self._bump_semantic_hit_count(
                    match.entry, session, write_session, resolved.scope_key
                )
                self._inc_stat("semantic_hits")
                logger.info(
                    "cache_lookup hit=true layer=semantic gate=%s similarity=%.4f "
                    "matched_question=%r scope_key=%s latency_ms=%.2f",
                    match.gate,
                    match.similarity,
                    match.matched_question,
                    resolved.scope_key,
                    (time.perf_counter() - t0) * 1000.0,
                )
                return CachedAnswer(
                    cache_key=match.entry.cache_key,
                    layer="semantic",
                    sentences=match.sentences,
                    resolved_companies=resolved.companies,
                    resolved_fiscal_years=resolved.years,
                    resolved_filing_types=resolved.forms,
                    similarity=match.similarity,
                )

            logger.info(
                "cache_lookup hit=false layer=semantic reason=%s best_similarity=%.4f "
                "threshold=%.4f candidate_threshold=%.4f matched_question=%r "
                "scope_key=%s latency_ms=%.2f",
                miss_reason,
                best_sim,
                self.semantic_threshold,
                self.candidate_threshold,
                best_q,
                resolved.scope_key,
                (time.perf_counter() - t0) * 1000.0,
            )
        except (SQLAlchemyError, DBAPIError, TimeoutError, OSError, json.JSONDecodeError) as exc:
            self.record_semantic_error()
            with contextlib.suppress(Exception):
                await session.rollback()
            logger.warning(
                "cache_lookup hit=false layer=semantic reason=db_error error_type=%s "
                "scope_key=%s latency_ms=%.2f",
                type(exc).__name__,
                resolved.scope_key,
                (time.perf_counter() - t0) * 1000.0,
            )

        self._inc_stat("semantic_misses")
        return None

    async def lookup(
        self,
        *,
        scope: AccessScope,
        analyzed: AnalyzeResult,
        query_embedding: Sequence[float] | None = None,
        bypass_cache: bool = False,
        session: AsyncSession | None = None,
        write_session: AsyncSession | None = None,
        equivalence_checker: EquivalenceChecker | None = None,
    ) -> CachedAnswer | None:
        """Look up exact cache in Redis first, then semantic cache in pgvector `answer_cache`."""
        exact_hit = await self.lookup_exact(
            scope=scope,
            analyzed=analyzed,
            bypass_cache=bypass_cache,
        )
        if exact_hit is not None:
            return exact_hit
        if bypass_cache:
            return None
        return await self.lookup_semantic(
            scope=scope,
            analyzed=analyzed,
            query_embedding=query_embedding,
            bypass_cache=bypass_cache,
            session=session,
            write_session=write_session,
            equivalence_checker=equivalence_checker,
        )

    async def _write_redis_entry(
        self,
        redis_key: str,
        payload: dict[str, Any],
        ttl_seconds: int,
        tickers: Iterable[str],
        index_ttl_seconds: int,
    ) -> None:
        if self.redis_client is None:
            return
        blob = json.dumps(payload, separators=(",", ":"))
        cmds: list[tuple[str | float, ...]] = [("SET", redis_key, blob, "EX", ttl_seconds)]
        for ticker in tickers:
            t_set = f"fn:cache:tkr:{ticker}"
            cmds.append(("SADD", t_set, redis_key))
            cmds.append(("EXPIRE", t_set, index_ttl_seconds))
        with contextlib.suppress(RedisUnavailableError):
            await self.redis_client.pipeline(cmds)

    async def _store_semantic_pg(
        self,
        session: AsyncSession,
        c_key: str,
        resolved: _ResolvedCacheScope,
        answer_json: str,
        flat_citations: list[dict[str, Any]],
        query_embedding: Sequence[float],
    ) -> None:
        now = datetime.now(UTC)
        try:
            existing = (
                await session.execute(select(AnswerCache).where(AnswerCache.cache_key == c_key))
            ).scalar_one_or_none()
            if existing is None:
                session.add(
                    AnswerCache(
                        cache_key=c_key,
                        coverage_hash=resolved.coverage_hash,
                        resolved_companies=resolved.companies,
                        resolved_fiscal_years=resolved.years,
                        resolved_filing_types=resolved.forms,
                        question_text=resolved.question_text,
                        question_embedding=list(query_embedding),
                        answer_text=answer_json,
                        citations=flat_citations,
                        index_version=self.index_version,
                        prompt_version=self.prompt_version,
                        model_version=self.model_version,
                        is_valid=True,
                        created_at=now,
                    )
                )
            else:
                existing.resolved_filing_types = resolved.forms
                existing.answer_text = answer_json
                existing.citations = flat_citations
                existing.question_embedding = list(query_embedding)
                existing.is_valid = True
                existing.hit_count = 0
                existing.created_at = now
            await session.commit()
        except (SQLAlchemyError, DBAPIError, TimeoutError, OSError) as exc:
            self.record_semantic_error()
            with contextlib.suppress(Exception):
                await session.rollback()
            logger.warning(
                "cache_store_failed error_type=%s scope_key=%s",
                type(exc).__name__,
                resolved.scope_key,
            )

    async def store(
        self,
        *,
        scope: AccessScope,
        analyzed: AnalyzeResult,
        sentences: Sequence[CachedSentence],
        query_embedding: Sequence[float] | None = None,
        bypass_cache: bool = False,
        complete: bool = True,
        session: AsyncSession | None = None,
    ) -> str | None:
        """Store a complete, validated normal-mode answer into exact and semantic caches."""
        if bypass_cache or not complete or not sentences:
            return None

        resolved = self._resolve_scope(scope, analyzed)
        c_key = self.key_for(scope, analyzed)
        answer_json = _serialize_sentences(sentences)
        await self._write_redis_entry(
            f"fn:cache:v1:{c_key}",
            {
                "cache_key": c_key,
                "coverage_hash": resolved.coverage_hash,
                "resolved_companies": resolved.companies,
                "resolved_fiscal_years": resolved.years,
                "resolved_filing_types": resolved.forms,
                "index_version": self.index_version,
                "prompt_version": self.prompt_version,
                "model_version": self.model_version,
                "answer_json": answer_json,
            },
            self.exact_ttl_seconds,
            resolved.companies,
            self.exact_ttl_seconds + 300,
        )
        if session is not None and self.semantic_enabled and query_embedding is not None:
            flat_citations = [cit for s in sentences for cit in s.citations]
            await self._store_semantic_pg(
                session, c_key, resolved, answer_json, flat_citations, query_embedding
            )

        self._inc_stat("stores")
        return c_key

    def evidence_key_for(
        self,
        scope: AccessScope,
        sub_query: SubQuery,
        *,
        filing_types: Iterable[str] = (),
    ) -> str:
        """Compute deterministic SHA-256 key for Tier 2b scoped sub-query evidence."""
        if sub_query.cache_key_query:
            q_src = sub_query.cache_key_query
            kw_src = ""
        else:
            q_src = sub_query.query_text
            kw_src = sub_query.keyword_query or ""
        return build_evidence_cache_key(
            scope=scope,
            ticker=sub_query.ticker,
            fiscal_year=sub_query.fiscal_year,
            query_text=q_src,
            keyword_query=kw_src,
            filing_types=filing_types,
            index_version=self.index_version,
        )

    async def has_evidence(
        self,
        *,
        scope: AccessScope,
        sub_query: SubQuery,
        filing_types: Iterable[str] = (),
        bypass_cache: bool = False,
    ) -> bool:
        """Fast peek whether Tier 2b holds a valid scoped evidence entry without altering hit/miss stats."""
        if not self.evidence_cache_enabled or bypass_cache or self.redis_client is None:
            return False
        norm_forms = _normalize_upper(filing_types)
        redis_key = f"fn:evid:v1:{self.evidence_key_for(scope, sub_query, filing_types=norm_forms)}"
        try:
            raw = await self.redis_client.command("GET", redis_key)
            return isinstance(raw, str) and bool(raw)
        except RedisUnavailableError:
            return False

    async def lookup_evidence(
        self,
        *,
        scope: AccessScope,
        sub_query: SubQuery,
        filing_types: Iterable[str] = (),
        bypass_cache: bool = False,
    ) -> CachedEvidence | None:
        """Tier 2b lookup: fetch cached scoped chunk IDs + rerank scores from Redis."""
        if not self.evidence_cache_enabled or bypass_cache or self.redis_client is None:
            return None

        t0 = time.perf_counter()
        cov_hash = scope.coverage_hash()
        norm_tkr = sub_query.ticker.strip().upper()
        norm_forms = _normalize_upper(filing_types)
        e_key = self.evidence_key_for(scope, sub_query, filing_types=norm_forms)
        redis_key = f"fn:evid:v1:{e_key}"

        try:
            raw = await self.redis_client.command("GET", redis_key)
            if isinstance(raw, str) and raw:
                payload = json.loads(raw)
                if (
                    payload.get("coverage_hash") == cov_hash
                    and payload.get("ticker") == norm_tkr
                    and payload.get("fiscal_year") == sub_query.fiscal_year
                    and payload.get("filing_types", []) == norm_forms
                    and payload.get("index_version") == self.index_version
                ):
                    parsed_items: list[tuple[str, float]] = []
                    for item in payload.get("items") or []:
                        if (
                            isinstance(item, dict)
                            and isinstance(item.get("id"), str)
                            and item["id"].strip()
                        ):
                            parsed_items.append((item["id"].strip(), float(item.get("score", 0.0))))
                    if parsed_items:
                        self._inc_stat("evidence_hits")
                        logger.info(
                            "cache_lookup hit=true layer=evidence ticker=%s fy=%s items=%d latency_ms=%.2f",
                            norm_tkr,
                            sub_query.fiscal_year,
                            len(parsed_items),
                            (time.perf_counter() - t0) * 1000.0,
                        )
                        return CachedEvidence(
                            cache_key=e_key,
                            ticker=norm_tkr,
                            fiscal_year=sub_query.fiscal_year,
                            items=parsed_items,
                        )
        except (RedisUnavailableError, json.JSONDecodeError, KeyError, TypeError, ValueError):
            pass

        self._inc_stat("evidence_misses")
        return None

    async def store_evidence(
        self,
        *,
        scope: AccessScope,
        sub_query: SubQuery,
        chunks: Sequence[Chunk],
        filing_types: Iterable[str] = (),
        bypass_cache: bool = False,
        fallback_used: bool = False,
    ) -> str | None:
        """Store reranked chunk IDs and scores (never chunk text) into Redis with ticker index."""
        if (
            not self.evidence_cache_enabled
            or bypass_cache
            or fallback_used
            or self.redis_client is None
            or not chunks
        ):
            return None

        norm_tkr = sub_query.ticker.strip().upper()
        norm_forms = _normalize_upper(filing_types)
        items: list[dict[str, Any]] = []
        for ch in chunks:
            cid = str(getattr(ch, "id", "") or "").strip()
            ch_ticker = str(getattr(ch, "company_ticker", "") or "").strip().upper()
            if not cid or (ch_ticker and not scope.allows_ticker(ch_ticker)):
                return None
            score = getattr(ch, "relevance_score", None)
            if score is None:
                score = getattr(ch, "similarity_score", 0.0)
            items.append({"id": cid, "score": round(float(score or 0.0), 6)})

        if not items:
            return None

        e_key = self.evidence_key_for(scope, sub_query, filing_types=norm_forms)
        await self._write_redis_entry(
            f"fn:evid:v1:{e_key}",
            {
                "cache_key": e_key,
                "coverage_hash": scope.coverage_hash(),
                "ticker": norm_tkr,
                "fiscal_year": sub_query.fiscal_year,
                "filing_types": norm_forms,
                "index_version": self.index_version,
                "items": items,
            },
            self.evidence_ttl_seconds,
            [norm_tkr],
            max(self.exact_ttl_seconds, self.evidence_ttl_seconds) + 300,
        )
        return e_key

    async def invalidate_tickers(
        self,
        tickers: Iterable[str],
        *,
        session: AsyncSession | None = None,
    ) -> int:
        """Evict exact Redis entries and invalidate semantic Postgres entries for `tickers`."""
        invalidated = await invalidate_redis_ticker_keys(self.redis_client, tickers)
        norm_tickers = _normalize_upper(tickers)

        if session is not None and norm_tickers:
            rows = (
                await session.execute(select(AnswerCache).where(AnswerCache.is_valid.is_(True)))
            ).scalars().all()
            target_set = set(norm_tickers)
            for row in rows:
                row_companies = {str(c).upper() for c in (row.resolved_companies or [])}
                if row_companies & target_set:
                    row.is_valid = False
                    invalidated += 1
            await session.commit()

        return invalidated


async def invalidate_redis_ticker_keys(
    redis_client: AsyncRedisClient | None,
    tickers: Iterable[str],
) -> int:
    """Evict exact Redis cache keys indexed under `fn:cache:tkr:{TICKER}`."""
    if redis_client is None:
        return 0
    norm_tickers = _normalize_upper(tickers)
    if not norm_tickers:
        return 0
    evicted = 0
    try:
        for ticker in norm_tickers:
            set_key = f"fn:cache:tkr:{ticker}"
            members = await redis_client.command("SMEMBERS", set_key)
            if isinstance(members, list) and members:
                del_cmds: list[tuple[str | float, ...]] = [
                    ("DEL", *(str(m) for m in members), set_key)
                ]
                res = await redis_client.pipeline(del_cmds)
                evicted += int(res[0] or 0)
    except RedisUnavailableError:
        pass
    return evicted


async def invalidate_cache_for_answer(
    session: AsyncSession,
    *,
    answer_text: str,
    redis_client: AsyncRedisClient | None = None,
) -> int:
    """Invalidate matching cache entries when an analyst gives thumbs-down feedback (§9)."""
    norm_target = _normalize_question(answer_text)
    if not norm_target:
        return 0
    rows = (
        await session.execute(select(AnswerCache).where(AnswerCache.is_valid.is_(True)))
    ).scalars().all()

    invalidated_keys: list[str] = []
    for row in rows:
        sents = _deserialize_sentences(row.answer_text)
        joined = _normalize_question(" ".join(s.text for s in sents))
        if joined == norm_target or norm_target in joined:
            row.is_valid = False
            invalidated_keys.append(row.cache_key)

    if redis_client is not None and invalidated_keys:
        with contextlib.suppress(RedisUnavailableError):
            await redis_client.pipeline([("DEL", *(f"fn:cache:v1:{k}" for k in invalidated_keys))])

    return len(invalidated_keys)
