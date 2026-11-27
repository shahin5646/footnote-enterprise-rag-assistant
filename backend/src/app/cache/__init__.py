"""M7 exact (Redis) and semantic (pgvector AnswerCache) caching utilities."""

from app.cache.answer_cache import (
    AnswerCacheService,
    CachedAnswer,
    CachedEvidence,
    CachedSentence,
    CacheStats,
    EquivalenceChecker,
    build_cache_key,
    build_evidence_cache_key,
    build_scope_key,
    canonicalize_cache_query,
    cosine_similarity,
    get_cache_metrics,
    invalidate_cache_for_answer,
    invalidate_redis_ticker_keys,
    reset_cache_metrics,
)

__all__ = [
    "AnswerCacheService",
    "CacheStats",
    "CachedAnswer",
    "CachedEvidence",
    "CachedSentence",
    "EquivalenceChecker",
    "build_cache_key",
    "build_evidence_cache_key",
    "build_scope_key",
    "canonicalize_cache_query",
    "cosine_similarity",
    "get_cache_metrics",
    "invalidate_cache_for_answer",
    "invalidate_redis_ticker_keys",
    "reset_cache_metrics",
]
