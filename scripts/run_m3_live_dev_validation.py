"""M3 Step 11: Ultra-Lean Live Dev Validation (0 held-out, $0.00 Cohere, frozen dev vectors).

Budget-optimized ultra-lean dev validation (~20 QA calls + inline claim checks):
1. Single 15-question pass (K=5, WITH claim_check): records BOTH pre-claim and post-claim
   first-sentence latencies on every dev question (p50/p95 vs <3.0s D1 gate), plus K=5
   validated-complete and claim-support faithfulness rates.
2. DB-only $0.00 slot Recall@5 vs Recall@10 over all 15 dev questions, paired with a targeted
   4-question live K=10 faithfulness comparison (G01, G03, G14, G18 — covering both K=5 misses).
3. Single live Langfuse trace logging BOTH question.original and question.rewritten + answer.

Hard safety brake: halts if total live LLM HTTP requests exceed MAX_LIVE_CALLS = 70.
Outputs metrics/IDs only (zero filing text, zero secrets) to docs/evidence/m3_live_dev_validation.log.
"""

from __future__ import annotations

import asyncio
import gzip
import hashlib
import json
import math
import statistics
import struct
import sys
import time
import uuid
from pathlib import Path
from typing import Any

import httpx
import yaml
from sqlalchemy import select

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT / "backend" / "src"))
sys.path.insert(0, str(REPO_ROOT / "backend"))

from app.api.schemas import DoneEvent, IdkEvent, SentenceEvent
from app.auth.scope import AccessScope
from app.core.config import settings
from app.db.engine import async_session_maker
from app.db.models import Chunk, Filing
from app.graph.graph import run_chat_graph
from app.graph.nodes.analyze import analyze_question
from app.graph.nodes.claim_check import verify_claim_support
from app.graph.nodes.generate import stream_grounded_tokens
from app.graph.state import SubQuery
from app.retrieval.rerank import expand_table_parts
from app.tracing.langfuse import record_langfuse_trace
from evals.metrics import build_target_pairs, get_chunk_accession

EVIDENCE_PATH = REPO_ROOT / "docs" / "evidence" / "m3_live_dev_validation.log"
MAX_LIVE_CALLS = 70
K10_SUBSET_IDS = ("G01", "G03", "G14", "G18")


def percentile(values: list[float], p: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    idx = math.ceil((p / 100.0) * len(ordered)) - 1
    idx = max(0, min(idx, len(ordered) - 1))
    return ordered[idx]


def load_dev_questions_and_vectors() -> tuple[list[dict[str, Any]], dict[str, list[float]]]:
    with open(REPO_ROOT / "backend" / "evals" / "datasets" / "golden_v0.yaml", encoding="utf-8") as f:
        gold = yaml.safe_load(f)

    # Strictly dev split ONLY (0 heldout items touched).
    dev_questions = [
        q
        for q in gold["questions"]
        if q.get("split") == "dev" and q.get("expected_behavior", "").startswith("answer")
    ]
    fixtures_dir = REPO_ROOT / "backend" / "tests" / "fixtures"
    with open(fixtures_dir / "ci_dev_query_vectors.json", encoding="utf-8") as f:
        meta = json.load(f)
    with gzip.open(fixtures_dir / "ci_dev_query_vectors.bin.gz", "rb") as f:
        raw_bytes = f.read()

    vectors: dict[str, list[float]] = {}
    floats_per_vec = 1536
    for i, item in enumerate(meta):
        offset = i * floats_per_vec * 2
        chunk_b = raw_bytes[offset : offset + floats_per_vec * 2]
        vectors[item["id"]] = list(struct.unpack(f"<{floats_per_vec}e", chunk_b))
    return dev_questions, vectors


async def fetch_per_subquery_chunks(
    sq: SubQuery,
    scope: AccessScope,
    query_vec: list[float],
    per_slot_limit: int = 12,
) -> list[Chunk]:
    """Fetch scoped ready chunks from Postgres using frozen query vector (0 embedding spend)."""
    async with async_session_maker() as session:
        dist_expr = Chunk.embedding.cosine_distance(query_vec).label("distance")
        stmt = (
            select(Chunk, Filing.accession, dist_expr)
            .join(Filing, Chunk.filing_id == Filing.id)
            .where(Filing.status == "ready")
            .where(Chunk.company_ticker == sq.ticker)
        )
        if not scope.is_unrestricted:
            stmt = stmt.where(Chunk.company_ticker.in_(list(scope.allowed_tickers)))
        if sq.fiscal_year is not None:
            stmt = stmt.where(Chunk.fiscal_year == sq.fiscal_year)
        stmt = stmt.order_by(dist_expr).limit(per_slot_limit)

        rows = (await session.execute(stmt)).all()
        chunks: list[Chunk] = []
        for chunk_obj, acc, dist in rows:
            meta = dict(chunk_obj.metadata_ or {})
            meta["accession"] = acc
            chunk_obj.metadata_ = meta
            chunk_obj.distance = float(dist) if dist is not None else None
            chunk_obj.similarity_score = (1.0 - float(dist)) if dist is not None else None
            chunks.append(chunk_obj)
        if not chunks:
            return []
        return await expand_table_parts(session, chunks, scope=scope)


def compute_evidence_slot_hit(q: dict[str, Any], kept_chunks: list[Chunk]) -> tuple[int, int]:
    """Return (slots_hit, total_slots) using strict (accession, printed_page) matching."""
    ev_list = q.get("evidence", [])
    if not ev_list:
        return 0, 0
    kept_pairs = {
        (get_chunk_accession(c), getattr(c, "printed_page", None))
        for c in kept_chunks
    }
    slots_hit = 0
    for ev in ev_list:
        targets = build_target_pairs(ev)
        if targets & kept_pairs:
            slots_hit += 1
    return slots_hit, len(ev_list)


def merge_round_robin(sub_lists: list[list[Chunk]], kept_k: int) -> list[Chunk]:
    merged: list[Chunk] = []
    seen_ids: set[str] = set()
    max_len = max((len(lst) for lst in sub_lists), default=0)
    for idx in range(max_len):
        for lst in sub_lists:
            if idx < len(lst) and lst[idx].id not in seen_ids:
                seen_ids.add(lst[idx].id)
                merged.append(lst[idx])
                if len(merged) >= kept_k:
                    return merged
    return merged


async def run_lean_question(
    q: dict[str, Any],
    qvec: list[float],
    scope: AccessScope,
    *,
    kept_k: int,
    shared_http: httpx.AsyncClient,
    budget_state: dict[str, int],
) -> tuple[dict[str, Any], int, int]:
    """Run 1 live stream_chat_graph pass recording pre-claim & post-claim first-sentence latency."""
    analyzed = analyze_question(q["question"], scope=scope)
    sub_lists: list[list[Chunk]] = []
    for sq in analyzed.sub_queries:
        sub_lists.append(await fetch_per_subquery_chunks(sq, scope, qvec, per_slot_limit=12))
    kept = merge_round_robin(sub_lists, kept_k=kept_k)
    slots_ok, slots_n = compute_evidence_slot_hit(q, kept)

    async def _retriever(sq: SubQuery, _sc: AccessScope) -> list[Chunk]:
        return [c for c in kept if c.company_ticker == sq.ticker]

    async def _token_factory(
        _attempt: int,
        rewritten_question: str,
        kept_chunks: list[Chunk],
    ):
        budget_state["calls"] += 1
        if budget_state["calls"] > MAX_LIVE_CALLS:
            raise RuntimeError(f"Budget safety brake exceeded MAX_LIVE_CALLS={MAX_LIVE_CALLS}")
        async for tok in stream_grounded_tokens(
            rewritten_question or q["question"],
            kept_chunks,
            is_tagged_prompt=False,
            http_client=shared_http,
        ):
            yield tok

    t_start = time.perf_counter()
    first_pre_claim_ms: float | None = None
    first_post_claim_ms: float | None = None
    first_event_ms: float | None = None
    claim_latencies: list[float] = []
    claims_supported = 0
    claims_total = 0
    sentence_count = 0
    done_mode = "unknown"

    async def _claim_verifier(sentence: str, passages: list[str]) -> Any:
        nonlocal first_pre_claim_ms, claims_supported, claims_total
        if first_pre_claim_ms is None:
            first_pre_claim_ms = (time.perf_counter() - t_start) * 1000.0
        budget_state["calls"] += 1
        if budget_state["calls"] > MAX_LIVE_CALLS:
            raise RuntimeError(f"Budget safety brake exceeded MAX_LIVE_CALLS={MAX_LIVE_CALLS}")
        res = await verify_claim_support(
            sentence,
            passages,
            is_public_data=True,
            http_client=shared_http,
        )
        claims_total += 1
        if res.supported:
            claims_supported += 1
        if res.claim_check_ms is not None:
            claim_latencies.append(res.claim_check_ms)
        return res

    async for ev in run_chat_graph(
        q["question"],
        scope=scope,
        retriever=_retriever,
        token_stream_factory=_token_factory,
        claim_verifier=_claim_verifier,
        token_budget=32_000,
    ):
        now_ms = (time.perf_counter() - t_start) * 1000.0
        if isinstance(ev, SentenceEvent):
            sentence_count += 1
            if first_post_claim_ms is None:
                first_post_claim_ms = now_ms
            if first_pre_claim_ms is None:
                first_pre_claim_ms = now_ms
            if first_event_ms is None:
                first_event_ms = now_ms
        elif isinstance(ev, IdkEvent) and first_event_ms is None:
            first_event_ms = now_ms
        elif isinstance(ev, DoneEvent):
            done_mode = ev.mode

    total_ms = (time.perf_counter() - t_start) * 1000.0
    row = {
        "id": q["id"],
        "kept_k": len(kept),
        "pre_claim_ms": round(first_pre_claim_ms if first_pre_claim_ms is not None else total_ms, 1),
        "post_claim_ms": round(first_post_claim_ms if first_post_claim_ms is not None else total_ms, 1),
        "total_ms": round(total_ms, 1),
        "sentences": sentence_count,
        "done_mode": done_mode,
        "claims_supported": claims_supported,
        "claims_total": claims_total,
        "claim_avg_ms": round(statistics.mean(claim_latencies), 1) if claim_latencies else 0.0,
    }
    return row, slots_ok, slots_n


async def run_live_langfuse_followup_trace(
    scope: AccessScope,
    vectors: dict[str, list[float]],
    shared_http: httpx.AsyncClient,
    budget_state: dict[str, int],
) -> dict[str, Any]:
    history = [
        {"role": "user", "text": "What were Apple's iPhone net sales in fiscal 2025?"},
        {"role": "assistant", "text": "iPhone net sales were $209,586 million in fiscal 2025."},
    ]
    followup_q = "How did Services revenue perform that same year?"
    analyzed = analyze_question(followup_q, scope=scope, history=history)
    vec = vectors["G01"]

    t0 = time.perf_counter()
    emitted_texts: list[str] = []

    async def _retriever(sq: SubQuery, sc: AccessScope) -> list[Chunk]:
        return await fetch_per_subquery_chunks(sq, sc, vec, per_slot_limit=5)

    async def _tokens(_attempt: int, rewritten_q: str, kept_chunks: list[Chunk]):
        budget_state["calls"] += 1
        if budget_state["calls"] > MAX_LIVE_CALLS:
            raise RuntimeError(f"Budget safety brake exceeded MAX_LIVE_CALLS={MAX_LIVE_CALLS}")
        async for tok in stream_grounded_tokens(
            rewritten_q, kept_chunks, is_tagged_prompt=False, http_client=shared_http
        ):
            yield tok

    async for ev in run_chat_graph(
        followup_q,
        scope=scope,
        retriever=_retriever,
        token_stream_factory=_tokens,
        history=history,
    ):
        if isinstance(ev, SentenceEvent):
            emitted_texts.append(ev.text)

    latency_ms = (time.perf_counter() - t0) * 1000.0
    trace_id = await record_langfuse_trace(
        question=followup_q,
        rewritten_question=analyzed.rewritten_question,
        answer=" ".join(emitted_texts) or "No validated sentences.",
        model=settings.OPENAI_CHAT_MODEL,
        latency_ms=latency_ms,
        is_public_data=True,
        metadata={"milestone": "M3", "step": "11-lean"},
        http_client=shared_http,
    )
    return {
        "original": followup_q,
        "rewritten": analyzed.rewritten_question,
        "trace_id": trace_id,
        "sentences": len(emitted_texts),
        "latency_ms": round(latency_ms, 1),
    }


async def main() -> None:
    dev_questions, vectors = load_dev_questions_and_vectors()
    partner_scope = AccessScope(user_id=uuid.uuid4(), role="partner", allowed_tickers=frozenset())
    budget_state = {"calls": 0}

    k5_rows: list[dict[str, Any]] = []
    k5_slots_ok = 0
    k5_slots_total = 0

    k10_slots_ok_all = 0
    k10_slots_total_all = 0
    k10_subset_rows: list[dict[str, Any]] = []

    async with httpx.AsyncClient(timeout=settings.GENERATION_TIMEOUT_SECONDS) as http_client:
        # 1. Single lean K=5 pass across all 15 dev questions (measures BOTH pre-claim & post-claim latency)
        for q in dev_questions:
            row, ok, n = await run_lean_question(
                q, vectors[q["id"]], partner_scope, kept_k=5, shared_http=http_client, budget_state=budget_state
            )
            k5_rows.append(row)
            k5_slots_ok += ok
            k5_slots_total += n

            # $0.00 DB-only K=10 slot recall on all 15 dev questions
            analyzed = analyze_question(q["question"], scope=partner_scope)
            sub10 = [
                await fetch_per_subquery_chunks(sq, partner_scope, vectors[q["id"]], per_slot_limit=12)
                for sq in analyzed.sub_queries
            ]
            kept10 = merge_round_robin(sub10, kept_k=10)
            ok10, n10 = compute_evidence_slot_hit(q, kept10)
            k10_slots_ok_all += ok10
            k10_slots_total_all += n10

        # 2. Targeted 4-question K=10 live faithfulness pass (paired against same 4 K=5 rows)
        for q in dev_questions:
            if q["id"] in K10_SUBSET_IDS:
                row10, _, _ = await run_lean_question(
                    q, vectors[q["id"]], partner_scope, kept_k=10, shared_http=http_client, budget_state=budget_state
                )
                k10_subset_rows.append(row10)

        # 3. Single live Langfuse follow-up trace
        langfuse_res = await run_live_langfuse_followup_trace(
            partner_scope, vectors, http_client, budget_state
        )

    pre_vals = [r["pre_claim_ms"] for r in k5_rows]
    post_vals = [r["post_claim_ms"] for r in k5_rows]
    k5_valid_n = sum(1 for r in k5_rows if r["sentences"] > 0 and r["done_mode"] in ("normal", "complete"))
    k5_claims_ok = sum(r["claims_supported"] for r in k5_rows)
    k5_claims_tot = sum(r["claims_total"] for r in k5_rows)

    k5_sub_rows = [r for r in k5_rows if r["id"] in K10_SUBSET_IDS]
    k5_sub_valid = sum(
        1 for r in k5_sub_rows if r["sentences"] > 0 and r["done_mode"] in ("normal", "complete")
    )
    k5_sub_c_ok = sum(r["claims_supported"] for r in k5_sub_rows)
    k5_sub_c_tot = sum(r["claims_total"] for r in k5_sub_rows)

    k10_sub_valid = sum(
        1 for r in k10_subset_rows if r["sentences"] > 0 and r["done_mode"] in ("normal", "complete")
    )
    k10_sub_c_ok = sum(r["claims_supported"] for r in k10_subset_rows)
    k10_sub_c_tot = sum(r["claims_total"] for r in k10_subset_rows)

    lines = [
        f"M3 Step 11 Ultra-Lean Live Dev Validation (model={settings.OPENAI_CHAT_MODEL}, dev_n={len(dev_questions)}, heldout_n=0, cohere_spend=$0.00, total_llm_calls={budget_state['calls']})",
        "",
        "=== 1. First-Sentence Latency (target < 3000 ms; D1 check, K=5 single pass) ===",
        f"PRE-CLAIM  (without claim_check): p50={percentile(pre_vals, 50):.1f}ms p95={percentile(pre_vals, 95):.1f}ms max={max(pre_vals):.1f}ms",
        f"POST-CLAIM (with    claim_check): p50={percentile(post_vals, 50):.1f}ms p95={percentile(post_vals, 95):.1f}ms max={max(post_vals):.1f}ms",
        "Per-question latency & claim checks:",
    ]
    for r in k5_rows:
        lines.append(
            f"  {r['id']}: pre={r['pre_claim_ms']}ms | post={r['post_claim_ms']}ms "
            f"(claim_avg={r['claim_avg_ms']}ms, claims={r['claims_supported']}/{r['claims_total']}, "
            f"sents={r['sentences']}, mode={r['done_mode']})"
        )

    lines.extend(
        [
            "",
            "=== 2. Kept Passages Comparison (K=5 in 3-8 band vs K=10 in 8-12 band) ===",
            f"  DB Recall@5  (all 15 dev): {k5_slots_ok}/{k5_slots_total} ({k5_slots_ok / k5_slots_total * 100.0:.1f}%)",
            f"  DB Recall@10 (all 15 dev): {k10_slots_ok_all}/{k10_slots_total_all} ({k10_slots_ok_all / k10_slots_total_all * 100.0:.1f}%)",
            f"  Live K=5  (all 15 dev)   : validated_complete={k5_valid_n}/{len(k5_rows)}, claim_support={k5_claims_ok}/{k5_claims_tot} ({(k5_claims_ok / k5_claims_tot * 100.0) if k5_claims_tot else 0.0:.1f}%)",
            f"  Paired 4Q K=5  ({','.join(K10_SUBSET_IDS)}): validated_complete={k5_sub_valid}/{len(k5_sub_rows)}, claim_support={k5_sub_c_ok}/{k5_sub_c_tot}",
            f"  Paired 4Q K=10 ({','.join(K10_SUBSET_IDS)}): validated_complete={k10_sub_valid}/{len(k10_subset_rows)}, claim_support={k10_sub_c_ok}/{k10_sub_c_tot}",
            "",
            "=== 3. Live Langfuse Trace (original vs rewritten follow-up) ===",
            f"  trace_id={langfuse_res['trace_id']}",
            f"  original={langfuse_res['original']}",
            f"  rewritten={langfuse_res['rewritten']}",
            f"  sentences={langfuse_res['sentences']}, latency_ms={langfuse_res['latency_ms']}",
        ]
    )

    report_text = "\n".join(lines) + "\n"
    EVIDENCE_PATH.parent.mkdir(parents=True, exist_ok=True)
    EVIDENCE_PATH.write_text(report_text, encoding="utf-8")
    digest = hashlib.sha256(report_text.encode("utf-8")).hexdigest()
    print(report_text)
    print(f"sha256={digest}")


if __name__ == "__main__":
    asyncio.run(main())
