"""Diagnostic benchmark & threshold calibration script for Footnote two-tier semantic cache.

Usage:
  uv run python scripts/semantic_cache_check.py --offline
  uv run python scripts/semantic_cache_check.py --live --max-spend 0.05

Prints a structured table of:
  label | query | hit/miss | layer | similarity | scope_match | latency_ms | cost_usd
plus a threshold sweep (0.85..0.96) across real or deterministic embeddings.
"""

from __future__ import annotations

import argparse
import asyncio
import math
import sys
import time
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any

BACKEND_DIR = Path(__file__).resolve().parents[1]
SRC_DIR = BACKEND_DIR / "src"
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from sqlalchemy import delete
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from app.auth.scope import AccessScope
from app.cache.answer_cache import (
    AnswerCacheService,
    CachedSentence,
    canonicalize_cache_query,
    cosine_similarity,
    reset_cache_metrics,
)
from app.core.config import settings
from app.db.models import AnswerCache
from app.graph.llm import GuardedOpenAIEmbeddings
from app.graph.nodes.analyze import analyze_question
from app.graph.nodes.cache_equiv import check_question_equivalence
from app.resilience.redis_client import AsyncRedisClient, RedisUnavailableError

EMBED_PRICE_PER_1M_TOKENS_USD: float = 0.02


@dataclass(frozen=True)
class ProbeCase:
    label: str
    kind: str  # baseline | exact | paraphrase | near_miss
    query: str
    offline_angle: float


CASES: tuple[ProbeCase, ...] = (
    ProbeCase(
        label="Baseline",
        kind="baseline",
        query="What export-control-related risks to its business did NVIDIA disclose in the 10-K covering the year ended January 28, 2024?",
        offline_angle=0.0,
    ),
    ProbeCase(
        label="Exact repeat",
        kind="exact",
        query="What export-control-related risks to its business did NVIDIA disclose in the 10-K covering the year ended January 28, 2024?",
        offline_angle=0.0,
    ),
    ProbeCase(
        label="Paraphrase 1",
        kind="paraphrase",
        query="How did NVIDIA describe export control threats to its operations in its FY2024 10-K?",
        offline_angle=0.28,
    ),
    ProbeCase(
        label="Paraphrase 2",
        kind="paraphrase",
        query="In NVIDIA's 2024 annual report, what risks did export restrictions pose to its business?",
        offline_angle=0.31,
    ),
    ProbeCase(
        label="Paraphrase 3",
        kind="paraphrase",
        query="What business risks from export restrictions were disclosed in NVIDIA's fiscal year 2024 filing?",
        offline_angle=0.34,
    ),
    ProbeCase(
        label="Paraphrase 4 (unspec form)",
        kind="paraphrase",
        query="According to NVIDIA's fiscal 2024 filing, how could shifts in U.S. export regulations hurt the company?",
        offline_angle=0.32,
    ),
    ProbeCase(
        label="Paraphrase 5",
        kind="paraphrase",
        query="Which export-control risk factors affecting NVIDIA's operations were reported in its 2024 Form 10-K?",
        offline_angle=0.30,
    ),
    ProbeCase(
        label="Near-miss 1 (FY2023)",
        kind="near_miss",
        query="What export-control-related risks to its business did NVIDIA disclose in its FY2023 10-K?",
        offline_angle=0.08,
    ),
    ProbeCase(
        label="Near-miss 2 (Amazon)",
        kind="near_miss",
        query="What export-control-related risks to its business did Amazon disclose in its FY2024 10-K?",
        offline_angle=0.18,
    ),
    ProbeCase(
        label="Near-miss 3 (Supply chain)",
        kind="near_miss",
        query="What supply-chain concentration and manufacturing capacity risks did NVIDIA disclose in its FY2024 10-K?",
        offline_angle=0.72,
    ),
    ProbeCase(
        label="Near-miss 4 (China rev %)",
        kind="near_miss",
        query="What percentage of NVIDIA's fiscal year 2024 revenue came from China in its 10-K?",
        offline_angle=0.80,
    ),
    ProbeCase(
        label="Near-miss 5 (Geopolitics)",
        kind="near_miss",
        query="What geopolitical risks to its business did NVIDIA disclose in its FY2024 10-K?",
        offline_angle=0.58,
    ),
)


class _BudgetedEmbedder:
    """Wrap live OpenAI or offline deterministic embeddings with a strict USD cap."""

    def __init__(self, *, live: bool, max_spend_usd: float) -> None:
        self.live = live
        self.max_spend_usd = max(0.0, max_spend_usd)
        self.spent_usd = 0.0
        self.calls = 0
        self._live_client = GuardedOpenAIEmbeddings() if live else None

    async def embed(self, case: ProbeCase, canonical_text: str) -> tuple[list[float], float]:
        est_tokens = max(8, int(len(canonical_text.split()) * 1.6))
        call_cost = (est_tokens / 1_000_000.0) * EMBED_PRICE_PER_1M_TOKENS_USD if self.live else 0.0
        if self.live and (self.spent_usd + call_cost > self.max_spend_usd):
            raise RuntimeError(
                f"Budget guard triggered: spent={self.spent_usd:.6f} + {call_cost:.6f} > max_spend={self.max_spend_usd:.4f}"
            )
        self.calls += 1
        self.spent_usd += call_cost
        if self.live and self._live_client is not None:
            vec = await self._live_client.embed_query(canonical_text, is_public_data=True)
            return vec, call_cost
        vec = [math.cos(case.offline_angle), math.sin(case.offline_angle)] + [0.0] * 1534
        return vec, 0.0


class _InMemoryBenchSession:
    """Self-contained semantic fallback session for --offline runs without Docker."""

    def __init__(self) -> None:
        self.rows: list[AnswerCache] = []

    def add(self, row: AnswerCache) -> None:
        if getattr(row, "id", None) is None:
            row.id = uuid.uuid4()
        self.rows.append(row)

    async def commit(self) -> None:
        return None

    async def rollback(self) -> None:
        return None

    async def execute(self, stmt: Any) -> Any:
        sql = str(stmt)
        params = stmt.compile().params
        if sql.strip().upper().startswith("UPDATE"):
            for r in self.rows:
                r.hit_count = (r.hit_count or 0) + 1
            return None
        if "WHERE answer_cache.cache_key =" in sql:
            ck = next((v for k, v in params.items() if "cache_key" in k), None)
            match = next((r for r in self.rows if r.cache_key == ck), None)

            class _KeyRes:
                def scalar_one_or_none(self) -> AnswerCache | None:
                    return match

            return _KeyRes()

        cov = params.get("coverage_hash_1")
        idx = params.get("index_version_1")
        prompt = params.get("prompt_version_1")
        model = params.get("model_version_1")
        companies = params.get("resolved_companies_1")
        years = params.get("resolved_fiscal_years_1")
        forms = params.get("resolved_filing_types_1")
        q_vec = next(
            (v for v in params.values() if isinstance(v, list) and len(v) == 1536),
            None,
        )
        cands: list[tuple[AnswerCache, float]] = []
        for row in self.rows:
            if not row.is_valid or row.question_embedding is None:
                continue
            if (
                row.coverage_hash != cov
                or row.index_version != idx
                or row.prompt_version != prompt
                or row.model_version != model
                or row.resolved_companies != companies
                or row.resolved_fiscal_years != years
                or row.resolved_filing_types != forms
            ):
                continue
            cands.append((row, 1.0 - cosine_similarity(list(q_vec or []), list(row.question_embedding))))
        cands.sort(key=lambda item: item[1])

        class _SemRes:
            def first(self) -> tuple[AnswerCache, float] | None:
                return cands[0] if cands else None

            def all(self) -> list[tuple[AnswerCache, float]]:
                return list(cands[:3])

        return _SemRes()


async def _run_benchmark(
    *,
    live: bool,
    max_spend: float,
    threshold: float,
    candidate_threshold: float,
    with_equiv: bool,
    use_postgres: bool,
) -> int:
    reset_cache_metrics()
    scope = AccessScope(user_id=uuid.uuid4(), role="partner", allowed_tickers=frozenset())
    available_forms = {"NVDA": ("10-K",), "AMZN": ("10-K",)}
    embedder = _BudgetedEmbedder(live=live, max_spend_usd=max_spend)

    equiv_spent_usd = 0.0

    def _record_equiv_usage(usage: dict[str, Any]) -> None:
        nonlocal equiv_spent_usd
        in_t = int(usage.get("input_tokens") or usage.get("prompt_tokens") or 0)
        out_t = int(usage.get("output_tokens") or usage.get("completion_tokens") or 0)
        equiv_spent_usd += (in_t / 1_000_000.0) * 0.20 + (out_t / 1_000_000.0) * 1.25

    async def _equiv_fn(inc_q: str, cached_q: str) -> bool:
        if embedder.spent_usd + equiv_spent_usd >= max_spend:
            return False
        if live:
            return await check_question_equivalence(
                inc_q,
                cached_q,
                is_public_data=True,
                on_usage=_record_equiv_usage,
            )
        return "export" in inc_q.lower() and "export" in cached_q.lower()

    redis_client: AsyncRedisClient | None = None
    if settings.REDIS_URL and (live or use_postgres):
        probe_redis = AsyncRedisClient(settings.REDIS_URL)
        try:
            await probe_redis.command("PING")
            redis_client = probe_redis
        except RedisUnavailableError:
            redis_client = None

    engine = None
    mem_session = _InMemoryBenchSession()
    maker = None
    stored_key: str | None = None

    if use_postgres:
        db_url = settings.TEST_DATABASE_URL
        if db_url.startswith("postgresql://"):
            db_url = db_url.replace("postgresql://", "postgresql+asyncpg://", 1)
        elif db_url.startswith("postgresql+psycopg2://"):
            db_url = db_url.replace("postgresql+psycopg2://", "postgresql+asyncpg://", 1)
        engine = create_async_engine(db_url, poolclass=NullPool)
        maker = async_sessionmaker(engine, expire_on_commit=False)

    svc = AnswerCacheService(
        redis_client=redis_client,
        semantic_enabled=True,
        semantic_threshold=threshold,
        candidate_threshold=candidate_threshold,
        equiv_enabled=with_equiv,
        record_global_metrics=True,
    )

    records: list[dict[str, Any]] = []
    baseline_vec: list[float] | None = None
    baseline_scope: tuple[tuple[str, ...], tuple[int, ...], tuple[str, ...]] | None = None

    try:
        for case in CASES:
            t0 = time.perf_counter()
            analyzed = analyze_question(
                case.query,
                scope=scope,
                available_forms_by_ticker=available_forms,
            )
            case_scope = (
                analyzed.resolved_tickers,
                analyzed.resolved_fiscal_years,
                analyzed.resolved_filing_types,
            )

            exact_hit = await svc.lookup_exact(scope=scope, analyzed=analyzed)
            if exact_hit is not None:
                latency_ms = (time.perf_counter() - t0) * 1000.0
                records.append(
                    {
                        "label": case.label,
                        "kind": case.kind,
                        "query": case.query,
                        "topic": canonicalize_cache_query(case.query, analyzed),
                        "outcome": "HIT",
                        "layer": "exact",
                        "raw_sim": 1.0,
                        "scope_match": True,
                        "scope_detail": "exact",
                        "latency_ms": latency_ms,
                        "cost_usd": 0.0,
                    }
                )
                continue

            topic_text = canonicalize_cache_query(case.query, analyzed)
            vec, embed_cost = await embedder.embed(case, topic_text)
            if baseline_vec is None:
                baseline_vec = vec
                baseline_scope = case_scope

            raw_sim = cosine_similarity(vec, baseline_vec)
            scope_match = case_scope == baseline_scope
            if scope_match:
                scope_detail = "match"
            elif case_scope[0] != baseline_scope[0]:
                scope_detail = f"ticker:{case_scope[0]}!={baseline_scope[0]}"
            elif case_scope[1] != baseline_scope[1]:
                scope_detail = f"fy:{case_scope[1]}!={baseline_scope[1]}"
            else:
                scope_detail = f"forms:{case_scope[2]}!={baseline_scope[2]}"

            if case.kind == "baseline":
                baseline_sentences = [
                    CachedSentence(
                        text=(
                            "NVIDIA disclosed that additional export controls targeting GPUs could prohibit "
                            "exports to China and harm manufacturing options and financial results."
                        ),
                        citations=[
                            {
                                "company": "NVDA",
                                "form": "10-K",
                                "fiscal_year": 2024,
                                "page": 26,
                                "section": "Item 1A",
                            }
                        ],
                    )
                ]
                if maker is not None:
                    async with maker() as store_sess:
                        stored_key = await svc.store(
                            scope=scope,
                            analyzed=analyzed,
                            sentences=baseline_sentences,
                            query_embedding=vec,
                            session=store_sess,
                        )
                else:
                    stored_key = await svc.store(
                        scope=scope,
                        analyzed=analyzed,
                        sentences=baseline_sentences,
                        query_embedding=vec,
                        session=mem_session,  # type: ignore[arg-type]
                    )
                latency_ms = (time.perf_counter() - t0) * 1000.0
                records.append(
                    {
                        "label": case.label,
                        "kind": case.kind,
                        "query": case.query,
                        "topic": topic_text,
                        "outcome": "MISS (seed)",
                        "layer": "store",
                        "raw_sim": 1.0,
                        "scope_match": True,
                        "scope_detail": "seed",
                        "latency_ms": latency_ms,
                        "cost_usd": embed_cost,
                    }
                )
                continue

            if maker is not None:
                async with maker() as lookup_sess:
                    sem_hit = await svc.lookup_semantic(
                        scope=scope,
                        analyzed=analyzed,
                        query_embedding=vec,
                        session=lookup_sess,
                        equivalence_checker=_equiv_fn if with_equiv else None,
                    )
            else:
                sem_hit = await svc.lookup_semantic(
                    scope=scope,
                    analyzed=analyzed,
                    query_embedding=vec,
                    session=mem_session,  # type: ignore[arg-type]
                    equivalence_checker=_equiv_fn if with_equiv else None,
                )

            latency_ms = (time.perf_counter() - t0) * 1000.0
            records.append(
                {
                    "label": case.label,
                    "kind": case.kind,
                    "query": case.query,
                    "topic": topic_text,
                    "outcome": "HIT" if sem_hit is not None else "MISS",
                    "layer": sem_hit.layer if sem_hit is not None else "-",
                    "raw_sim": raw_sim,
                    "scope_match": scope_match,
                    "scope_detail": scope_detail,
                    "latency_ms": latency_ms,
                    "cost_usd": embed_cost,
                }
            )
    finally:
        if stored_key:
            await svc.invalidate_tickers(["NVDA"], session=None)
        if maker is not None:
            async with maker() as clean_sess:
                if stored_key:
                    await clean_sess.execute(
                        delete(AnswerCache).where(AnswerCache.cache_key == stored_key)
                    )
                    await clean_sess.commit()
        if engine is not None:
            await engine.dispose()

    print(
        f"\nMode={'LIVE' if live else 'OFFLINE'} | backend={'postgres+pgvector' if use_postgres else 'in-memory'} "
        f"| direct>={threshold:.2f} | equiv>={candidate_threshold:.2f} ({'on' if with_equiv else 'off'}) "
        f"| embed_calls={embedder.calls} | equiv_calls={svc.stats.equiv_calls} "
        f"| total_spend_usd=${embedder.spent_usd + equiv_spent_usd:.6f}\n"
    )
    print(
        "| Query Label | Outcome | Layer | Cosine Sim | Scope | Canonical Topic | Latency (ms) | LLM Cost | Embed Cost |"
    )
    print("|---|---|---|---:|---|---|---:|---:|---:|")
    for r in records:
        llm_cost = "$0.00" if r["outcome"] == "HIT" else "n/a (miss)"
        print(
            f"| {r['label']} | {r['outcome']} | {r['layer']} | {r['raw_sim']:.4f} "
            f"| {r['scope_detail']} | {r['topic'][:42]} | {r['latency_ms']:.2f} | {llm_cost} | ${r['cost_usd']:.6f} |"
        )

    print("\nQueries tested:")
    for r in records:
        print(f"- {r['label']}: {r['query']}")

    same_scope_paras = [r for r in records if r["kind"] == "paraphrase" and r["scope_match"]]
    same_scope_nms = [r for r in records if r["kind"] == "near_miss" and r["scope_match"]]
    if same_scope_paras and same_scope_nms:
        print("\nThreshold Calibration Sweep (same-scope queries):")
        print("| Threshold | Same-Scope Paraphrase Hits | Same-Scope Near-Miss False Hits |")
        print("|---:|---:|---:|")
        for thr in (0.82, 0.84, 0.85, 0.88, 0.90, 0.92, 0.93, 0.96):
            p_hits = sum(1 for r in same_scope_paras if r["raw_sim"] >= thr)
            nm_hits = sum(1 for r in same_scope_nms if r["raw_sim"] >= thr)
            print(f"| {thr:.2f} | {p_hits}/{len(same_scope_paras)} | {nm_hits}/{len(same_scope_nms)} |")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="Benchmark Footnote two-tier semantic cache.")
    mode_grp = parser.add_mutually_exclusive_group()
    mode_grp.add_argument("--offline", action="store_true", help="Run $0 deterministic offline check.")
    mode_grp.add_argument("--live", action="store_true", help="Run live OpenAI embed_query benchmark.")
    parser.add_argument("--max-spend", type=float, default=0.05, help="Hard USD spend cap.")
    parser.add_argument(
        "--threshold",
        type=float,
        default=settings.SEMANTIC_CACHE_THRESHOLD,
        help="Semantic similarity threshold.",
    )
    parser.add_argument(
        "--candidate-threshold",
        type=float,
        default=settings.SEMANTIC_CACHE_CANDIDATE_THRESHOLD,
        help="Gray-zone candidate shortlist floor for equiv gate.",
    )
    parser.add_argument(
        "--with-equiv",
        action="store_true",
        help="Enable 2-stage gray-zone equivalence check.",
    )
    parser.add_argument(
        "--use-postgres",
        action="store_true",
        help="Run against Docker Postgres pgvector + Redis.",
    )
    args = parser.parse_args()
    is_live = bool(args.live)
    return asyncio.run(
        _run_benchmark(
            live=is_live,
            max_spend=args.max_spend,
            threshold=args.threshold,
            candidate_threshold=args.candidate_threshold,
            with_equiv=bool(args.with_equiv or is_live),
            use_postgres=bool(args.use_postgres or is_live),
        )
    )


if __name__ == "__main__":
    raise SystemExit(main())
