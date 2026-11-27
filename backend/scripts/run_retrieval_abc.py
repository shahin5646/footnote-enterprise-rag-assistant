"""Controlled retrieval comparison on golden_v1 dev set (Item 1, heldout=0, Cohere <= $0.10).

Evaluates one change at a time over all non-fault answerable dev questions:
  0. Baseline: un-isolated multi-company queries, vector top-20 -> expand_table_parts -> merge
  (a) + Company-isolated sub-queries (_build_subquery_text), vector top-20 -> expand -> merge
  (b) + RRF(vector top-20, FTS top-20) -> expand -> merge
  (c) + Cohere Rerank top_n=5 vs top_n=10 (kept-passages experiment) on (a) and changed (b) candidates
"""

from __future__ import annotations

import asyncio
import datetime
import json
import sys
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

BACKEND_DIR = Path(__file__).resolve().parent.parent
REPO_ROOT = BACKEND_DIR.parent
sys.path.insert(0, str(BACKEND_DIR / "src"))
sys.path.insert(0, str(BACKEND_DIR))

from app.auth.scope import AccessScope, narrow_scope_for_subquery
from app.db.engine import read_async_session_maker
from app.db.models import Chunk
from app.graph.llm import _QUERY_PREFIX, GuardedOpenAIEmbeddings
from app.graph.nodes.analyze import analyze_question
from app.graph.nodes.merge import merge_subquery_evidence
from app.graph.nodes.retrieve import SubQueryEvidence
from app.graph.state import SubQuery
from app.retrieval.queries import (
    full_text_search_chunks,
    reciprocal_rank_fusion,
    vector_search_chunks,
)
from app.retrieval.rerank import (
    SPEND_CEILING_USD,
    expand_table_parts,
    get_cumulative_rerank_spend,
    rerank_chunks_with_fallback,
    reset_cumulative_rerank_spend,
)
from evals.metrics import compute_recall_at_k

PREDICTIONS = [
    "Prediction (a) [company-isolated sub-queries only]: Multi-company queries (G18, G73, G74, G75, G77, G78, G79, G83) will improve R@3/R@5 candidate recall because rival company names no longer dilute embeddings; single-company questions remain unchanged.",
    "Prediction (b) [+ RRF(vector, FTS)]: Exact financial statement headings and specific terms (G14 export controls, G18 Consolidated revenues / p.38 / p.88, G64 operating income) will improve R@1/R@5 vs vector-only; typo/shorthand queries (G30 'msft revnue fy25', G59 'nvda data cntr rev fy25') yield 0 FTS hits and fall back cleanly to vector order.",
    "Prediction (c) [recall by construction — rerank top_n=5 vs top_n=10]: Keeping top_n=10 over the merged pool raises kept-passage R@10 by construction over top_n=5 while preserving R@1 and R@5 (especially >=2-filing comparisons such as G16, G18, G19, G75).",
]


@dataclass
class _PreparedQuestion:
    q: dict[str, Any]
    scope: AccessScope
    query_text: str
    sub_queries: list[SubQuery]
    baseline_sub_queries: list[SubQuery]


def _build_prepared(questions: list[dict[str, Any]], identities: dict[str, Any]) -> list[_PreparedQuestion]:
    prepared: list[_PreparedQuestion] = []
    for q in questions:
        id_name = q.get("identity", "partner")
        allowed = frozenset(identities[id_name]["coverage"])
        scope = AccessScope(
            user_id=uuid.uuid4(),
            role="partner" if id_name == "partner" else "analyst",
            allowed_tickers=allowed,
        )
        history = q.get("turns")
        an = analyze_question(q["question"], scope=scope, history=history)
        raw_q = an.rewritten_question or q["question"]
        baseline_sqs = [
            SubQuery(ticker=sq.ticker, fiscal_year=sq.fiscal_year, query_text=raw_q)
            for sq in an.sub_queries
        ]
        prepared.append(
            _PreparedQuestion(
                q=q,
                scope=scope,
                query_text=raw_q,
                sub_queries=list(an.sub_queries),
                baseline_sub_queries=baseline_sqs,
            )
        )
    return prepared


def _filter_subquery_chunks(chunks: list[Chunk], sq: SubQuery) -> list[Chunk]:
    exact = [
        c
        for c in chunks
        if c.company_ticker.upper() == sq.ticker.upper()
        and (sq.fiscal_year is None or c.fiscal_year == sq.fiscal_year)
    ]
    return exact if exact else [c for c in chunks if c.company_ticker.upper() == sq.ticker.upper()]


async def _run_subqueries(
    session: Any,
    sqs: list[SubQuery],
    scope: AccessScope,
    vectors: dict[str, list[float]],
    *,
    use_rrf: bool,
) -> list[Chunk]:
    results: list[SubQueryEvidence] = []
    for sq in sqs:
        sub_scope = narrow_scope_for_subquery(scope, sq.ticker)
        vec = vectors[sq.query_text]
        vec_hits = list(
            await vector_search_chunks(
                session=session,
                query=sq.query_text,
                scope=sub_scope,
                is_public_data=True,
                query_embedding=vec,
                limit=20,
            )
        )
        if use_rrf:
            fts_hits = list(
                await full_text_search_chunks(
                    session=session,
                    query=sq.query_text,
                    scope=sub_scope,
                    limit=20,
                )
            )
            fused = reciprocal_rank_fusion([vec_hits, fts_hits], limit=20)
        else:
            fused = vec_hits
        chosen = _filter_subquery_chunks(fused, sq)
        expanded = await expand_table_parts(session, chosen, scope=sub_scope) if chosen else []
        results.append(SubQueryEvidence(sub_query=sq, chunks=expanded))

    merged = merge_subquery_evidence(results, scope=scope, token_budget=24000)
    return list(merged.chunks)


def _eval_recalls(
    chunks: list[Chunk],
    q: dict[str, Any],
    all_filing_keys: set[str],
    ks: tuple[int, ...] = (1, 3, 5, 10),
) -> dict[int, float]:
    _status, rec = compute_recall_at_k(chunks, q.get("evidence", []), all_filing_keys, k_values=ks)
    return rec or {k: 0.0 for k in ks}


async def main() -> int:
    reset_cumulative_rerank_spend()
    data = yaml.safe_load((BACKEND_DIR / "evals" / "datasets" / "golden_v1.yaml").read_text(encoding="utf-8"))
    all_filing_keys = set(data["filings"].keys())
    dev_ans = [
        q
        for q in data["questions"]
        if q.get("split") == "dev"
        and q.get("expected_behavior") == "answer"
        and q.get("scenario") != "dependency_failure"
    ]
    prepared = _build_prepared(dev_ans, data["identities"])

    # 1. Embed all unique sub-query strings in one batch call (~$0.00001).
    unique_texts: list[str] = []
    seen_txt: set[str] = set()
    for p in prepared:
        for sq in [*p.baseline_sub_queries, *p.sub_queries]:
            if sq.query_text not in seen_txt:
                seen_txt.add(sq.query_text)
                unique_texts.append(sq.query_text)
        if p.query_text not in seen_txt:
            seen_txt.add(p.query_text)
            unique_texts.append(p.query_text)

    embedder = GuardedOpenAIEmbeddings()
    client = embedder._build_client(is_public_data=True)
    prefixed = [t if t.startswith(_QUERY_PREFIX) else f"{_QUERY_PREFIX}{t}" for t in unique_texts]
    vecs_raw = await client.aembed_documents(prefixed)
    vectors = dict(zip(unique_texts, vecs_raw, strict=True))

    pools: dict[str, dict[str, list[Chunk]]] = {}
    recalls_pre: dict[str, dict[str, dict[int, float]]] = {"baseline": {}, "a_iso": {}, "b_rrf": {}}

    async with read_async_session_maker() as session:
        for p in prepared:
            qid = p.q["id"]
            c_base = await _run_subqueries(session, p.baseline_sub_queries, p.scope, vectors, use_rrf=False)
            c_a = await _run_subqueries(session, p.sub_queries, p.scope, vectors, use_rrf=False)
            c_b = await _run_subqueries(session, p.sub_queries, p.scope, vectors, use_rrf=True)
            pools[qid] = {"baseline": c_base, "a_iso": c_a, "b_rrf": c_b}
            recalls_pre["baseline"][qid] = _eval_recalls(c_base, p.q, all_filing_keys)
            recalls_pre["a_iso"][qid] = _eval_recalls(c_a, p.q, all_filing_keys)
            recalls_pre["b_rrf"][qid] = _eval_recalls(c_b, p.q, all_filing_keys)

    # 2. Cohere Rerank top_n=10 experiment within SPEND_CEILING_USD ($0.10 = 50 calls max).
    #    Run (a) on all 29 questions (29 calls = $0.058), and run (b) when candidate set differs
    #    up to remaining budget (prioritizing G16/G18/G19 and multi-filing questions).
    rerank_a: dict[str, list[Chunk]] = {}
    rerank_b: dict[str, list[Chunk]] = {}
    cohere_calls = 0
    cohere_fallbacks = 0

    for _idx, p in enumerate(prepared):
        qid = p.q["id"]
        if cohere_calls > 0:
            await asyncio.sleep(6.2)
        out_a = await rerank_chunks_with_fallback(
            p.query_text,
            pools[qid]["a_iso"][:40],
            p.scope,
            top_n=10,
            is_public_data=True,
        )
        rerank_a[qid] = out_a.chunks
        if out_a.fallback_used:
            cohere_fallbacks += 1
        else:
            cohere_calls += 1

    # Decide which questions differ in candidate IDs between (a) and (b)
    diff_priority: list[_PreparedQuestion] = []
    unchanged: list[_PreparedQuestion] = []
    for p in prepared:
        qid = p.q["id"]
        ids_a = {c.id for c in pools[qid]["a_iso"][:40]}
        ids_b = {c.id for c in pools[qid]["b_rrf"][:40]}
        if ids_a == ids_b:
            unchanged.append(p)
            rerank_b[qid] = rerank_a[qid]
        else:
            diff_priority.append(p)

    # Ensure G16/G18/G19/multi-filing come first if budget caps changed list
    diff_priority.sort(key=lambda p: (0 if p.q["id"] in {"G16", "G18", "G19", "G14", "G64"} else 1, p.q["id"]))
    rerank_b_live_ids: set[str] = set()
    for p in diff_priority:
        qid = p.q["id"]
        if get_cumulative_rerank_spend() + 0.002 > SPEND_CEILING_USD:
            break
        await asyncio.sleep(6.2)
        out_b = await rerank_chunks_with_fallback(
            p.query_text,
            pools[qid]["b_rrf"][:40],
            p.scope,
            top_n=10,
            is_public_data=True,
        )
        rerank_b[qid] = out_b.chunks
        if out_b.fallback_used:
            cohere_fallbacks += 1
        else:
            cohere_calls += 1
            rerank_b_live_ids.add(qid)

    def _agg(arm_map: dict[str, dict[int, float]]) -> dict[int, float]:
        n = len(arm_map)
        return {k: round(sum(v[k] for v in arm_map.values()) / n, 4) for k in (1, 3, 5, 10)}

    paired_qids = [p.q["id"] for p in prepared if p.q["id"] in rerank_b]
    recalls_c = {
        "a_top5": {p.q["id"]: _eval_recalls(rerank_a[p.q["id"]][:5], p.q, all_filing_keys) for p in prepared},
        "a_top10": {p.q["id"]: _eval_recalls(rerank_a[p.q["id"]][:10], p.q, all_filing_keys) for p in prepared},
        "a_top5_paired": {
            qid: _eval_recalls(rerank_a[qid][:5], next(p.q for p in prepared if p.q["id"] == qid), all_filing_keys)
            for qid in paired_qids
        },
        "a_top10_paired": {
            qid: _eval_recalls(rerank_a[qid][:10], next(p.q for p in prepared if p.q["id"] == qid), all_filing_keys)
            for qid in paired_qids
        },
        "b_top5_paired": {
            qid: _eval_recalls(rerank_b[qid][:5], next(p.q for p in prepared if p.q["id"] == qid), all_filing_keys)
            for qid in paired_qids
        },
        "b_top10_paired": {
            qid: _eval_recalls(rerank_b[qid][:10], next(p.q for p in prepared if p.q["id"] == qid), all_filing_keys)
            for qid in paired_qids
        },
    }

    report = {
        "timestamp": datetime.datetime.now(datetime.UTC).strftime("%Y%m%d_%H%M%S"),
        "dataset": "golden_v1 dev (non-fault answerable)",
        "n_questions": len(prepared),
        "question_ids": [p.q["id"] for p in prepared],
        "predictions": PREDICTIONS,
        "cohere_calls": cohere_calls,
        "cohere_fallbacks": cohere_fallbacks,
        "cohere_list_spend_usd": round(get_cumulative_rerank_spend(), 6),
        "cohere_ceiling_usd": SPEND_CEILING_USD,
        "summary": {
            "0_baseline_pre_rerank": _agg(recalls_pre["baseline"]),
            "a_isolated_pre_rerank": _agg(recalls_pre["a_iso"]),
            "b_rrf_pre_rerank": _agg(recalls_pre["b_rrf"]),
            "c1_a_rerank_top5": _agg(recalls_c["a_top5"]),
            "c2_a_rerank_top10": _agg(recalls_c["a_top10"]),
            "paired_n": len(paired_qids),
            "paired_ids": paired_qids,
            "b_rerank_live_calls": len(rerank_b_live_ids),
            "a_rerank_top5_paired": _agg(recalls_c["a_top5_paired"]),
            "a_rerank_top10_paired": _agg(recalls_c["a_top10_paired"]),
            "b_rerank_top5_paired": _agg(recalls_c["b_top5_paired"]),
            "b_rerank_top10_paired": _agg(recalls_c["b_top10_paired"]),
        },
        "per_question": [
            {
                "id": p.q["id"],
                "type": p.q["type"],
                "base_pre_r5": recalls_pre["baseline"][p.q["id"]][5],
                "a_pre_r5": recalls_pre["a_iso"][p.q["id"]][5],
                "b_pre_r5": recalls_pre["b_rrf"][p.q["id"]][5],
                "a_rerank_r1": recalls_c["a_top5"][p.q["id"]][1],
                "a_rerank_r3": recalls_c["a_top5"][p.q["id"]][3],
                "a_rerank_r5": recalls_c["a_top5"][p.q["id"]][5],
                "a_rerank_top10_r10": recalls_c["a_top10"][p.q["id"]][10],
                "b_rerank_r5": recalls_c["b_top5_paired"].get(p.q["id"], {}).get(5),
                "b_rerank_top10_r10": recalls_c["b_top10_paired"].get(p.q["id"], {}).get(10),
                "a_top10_pages": [(c.company_ticker, c.fiscal_year, c.printed_page) for c in rerank_a[p.q["id"]][:10]],
                "b_top10_pages": (
                    [(c.company_ticker, c.fiscal_year, c.printed_page) for c in rerank_b[p.q["id"]][:10]]
                    if p.q["id"] in rerank_b
                    else None
                ),
            }
            for p in prepared
        ],
    }

    out_path = REPO_ROOT / "docs" / "evidence" / "m6_retrieval_abc_comparison.json"
    out_path.write_text(json.dumps(report, indent=2), encoding="utf-8")
    print("SUMMARY:", json.dumps(report["summary"], indent=2))
    print("G16/G18/G19:", [row for row in report["per_question"] if row["id"] in {"G16", "G18", "G19"}])
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
