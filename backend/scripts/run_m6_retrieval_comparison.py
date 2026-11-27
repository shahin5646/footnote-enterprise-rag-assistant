"""M6 Step 2 ($0.00 API Spend): Single-Search vs Planner-Scoped Multi-Filing Retrieval Comparison.

Compares Postgres full-text search (keyword_search_chunks / full_text_search_chunks) on live Supabase DB
across all 23 `multi_filing` questions in `golden_v1.yaml` (zero embedding/LLM API spend):
1. Baseline (Single-Search): single `full_text_search_chunks(session, q, scope, limit=10)` over user AccessScope.
2. Multi-Filing Planner + Strict SQL Narrowing: `analyze_question` splits company x fiscal_year targets,
   narrows `AccessScope` per sub-query via `narrow_scope_for_subquery`, retrieves FTS candidates filtered
   by target fiscal_year (with fallback within ticker if year-tagged text isn't explicit), and merges via
   round-robin interleaving (`k=10`).

Outputs sanitized filing/page recall + Wilson 95% CIs (ZERO raw filing prose) to
`docs/evidence/m6_retrieval_comparison.log`.
"""

from __future__ import annotations

import asyncio
import sys
import uuid
from pathlib import Path
from typing import Any

BACKEND_DIR = Path(__file__).resolve().parent.parent
SRC_DIR = BACKEND_DIR / "src"
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine

from app.auth.scope import AccessScope, narrow_scope_for_subquery
from app.core.config import settings
from app.db.models import Chunk
from app.graph.nodes.analyze import analyze_question
from app.graph.nodes.merge import merge_subquery_evidence
from app.graph.nodes.retrieve import SubQueryEvidence
from app.retrieval.queries import full_text_search_chunks
from evals.judge import wilson_interval
from evals.metrics import compute_recall_at_k
from evals.run import load_golden_dataset

REPORT_PATH = (
    BACKEND_DIR.parent / "docs" / "evidence" / "m6_retrieval_comparison.log"
)

_STOP_WORDS = frozenset(
    {
        "how", "did", "does", "much", "what", "were", "was", "are", "is", "the", "and", "or",
        "in", "on", "of", "to", "from", "for", "with", "between", "across", "by", "vs",
        "compare", "comparing", "track", "change", "grow", "report", "reported", "fiscal",
        "fy", "inc", "corp", "corporation", "company",
    }
)
_COMPANY_TOKENS = frozenset(
    {"apple", "amazon", "alphabet", "google", "microsoft", "nvidia", "aapl", "amzn", "googl", "msft", "nvda"}
)


def _fts_keywords(text: str, *, drop_companies: bool = False) -> str:
    """Extract clean websearch_to_tsquery OR terms for SEC filing phrasing differences."""
    cleaned = "".join(ch if ch.isalnum() or ch.isspace() else " " for ch in text.lower())
    words: list[str] = []
    seen: set[str] = set()
    for w in cleaned.split():
        if w in _STOP_WORDS or len(w) <= 1 or w.isdigit():
            continue
        if drop_companies and w in _COMPANY_TOKENS:
            continue
        if w not in seen:
            seen.add(w)
            words.append(w)
    return " OR ".join(words) if words else text


def _scope_for_identity(data: dict[str, Any], identity_name: str) -> AccessScope:
    identities = data.get("identities", {})
    cfg = identities.get(identity_name, {})
    coverage = frozenset(str(t).upper() for t in cfg.get("coverage", []))
    role = "partner" if identity_name == "partner" else "analyst"
    return AccessScope(
        user_id=uuid.uuid4(),
        role=role,
        allowed_tickers=frozenset() if role == "partner" else coverage,
    )


async def _single_search_baseline(
    session: AsyncSession,
    question: str,
    scope: AccessScope,
    *,
    k: int = 10,
) -> list[Chunk]:
    fts_q = _fts_keywords(question, drop_companies=False)
    return list(await full_text_search_chunks(session, fts_q, scope, limit=k))


async def _planner_scoped_retrieval(
    session: AsyncSession,
    question: str,
    scope: AccessScope,
    *,
    per_subquery_limit: int = 12,
    merged_budget_chunks: int = 10,
) -> tuple[str, list[Chunk], list[str]]:
    analyzed = analyze_question(question, scope=scope)
    if analyzed.status != "resolvable":
        return analyzed.status, [], []

    fts_terms = _fts_keywords(analyzed.rewritten_question, drop_companies=True)
    sub_results: list[SubQueryEvidence] = []
    for sq in analyzed.sub_queries:
        sub_scope = narrow_scope_for_subquery(scope, sq.ticker)
        hits = list(
            await full_text_search_chunks(
                session,
                fts_terms,
                sub_scope,
                limit=per_subquery_limit,
            )
        )
        fy_filtered = [
            c
            for c in hits
            if sq.fiscal_year is None or c.fiscal_year == sq.fiscal_year
        ]
        chosen = fy_filtered if fy_filtered else hits
        sub_results.append(SubQueryEvidence(sub_query=sq, chunks=chosen))

    # Give generous token budget in comparison so top-K chunk slots are compared fairly on recall.
    merged = merge_subquery_evidence(
        sub_results,
        scope=scope,
        token_budget=12000,
    )
    return analyzed.status, merged.chunks[:merged_budget_chunks], merged.missing_targets


async def run_comparison() -> int:
    data = load_golden_dataset(dataset="golden_v1")
    filings_keys = set(data.get("filings", {}).keys())
    mf_questions = [q for q in data.get("questions", []) if q.get("type") == "multi_filing"]

    engine = create_async_engine(settings.async_database_url)
    rows: list[dict[str, Any]] = []

    try:
        async with (
            engine.connect() as conn,
            AsyncSession(bind=conn, expire_on_commit=False) as session,
        ):
            for q in mf_questions:
                    qid = str(q["id"])
                    split = str(q.get("split", "dev"))
                    exp_beh = str(q.get("expected_behavior", "answer"))
                    evidence = list(q.get("evidence", []))
                    scope = _scope_for_identity(data, str(q.get("identity", "partner")))

                    if exp_beh != "answer" or not evidence:
                        status, _, _ = await _planner_scoped_retrieval(
                            session, str(q["question"]), scope
                        )
                        rows.append(
                            {
                                "id": qid,
                                "split": split,
                                "evaluable": False,
                                "expected": exp_beh,
                                "planner_status": status,
                                "abstain_ok": status == exp_beh,
                            }
                        )
                        continue

                    base_chunks = await _single_search_baseline(session, str(q["question"]), scope, k=10)
                    _, plan_chunks, missing = await _planner_scoped_retrieval(
                        session, str(q["question"]), scope, merged_budget_chunks=10
                    )

                    _, base_rec = compute_recall_at_k(
                        base_chunks, evidence, filings_keys, k_values=(5, 10)
                    )
                    _, plan_rec = compute_recall_at_k(
                        plan_chunks, evidence, filings_keys, k_values=(5, 10)
                    )
                    rows.append(
                        {
                            "id": qid,
                            "split": split,
                            "evaluable": True,
                            "gold_count": len(evidence),
                            "base_r5": float((base_rec or {}).get(5, 0.0)),
                            "base_r10": float((base_rec or {}).get(10, 0.0)),
                            "plan_r5": float((plan_rec or {}).get(5, 0.0)),
                            "plan_r10": float((plan_rec or {}).get(10, 0.0)),
                            "missing": missing,
                        }
                    )
    finally:
        await engine.dispose()

    lines: list[str] = [
        "=== M6 Step 2 Retrieval-Only Baseline Comparison ($0.00 API Spend, Supabase FTS) ===",
        "Comparison: Single-Search Baseline (full_text_search limit=10 across user scope)",
        "         vs Planner + Strict SQL Ticker Narrowing + Round-Robin Merge (top-10 merged)",
        "Note: Section-by-section 'what changed' across years was skipped, so removed language across years can be missed.",
        "",
    ]

    for split_label in ("dev", "heldout", "all"):
        sub = [
            r
            for r in rows
            if r["evaluable"] and (split_label == "all" or r["split"] == split_label)
        ]
        n = len(sub)
        b5 = sum(1 for r in sub if r["base_r5"] >= 1.0)
        b10 = sum(1 for r in sub if r["base_r10"] >= 1.0)
        p5 = sum(1 for r in sub if r["plan_r5"] >= 1.0)
        p10 = sum(1 for r in sub if r["plan_r10"] >= 1.0)
        ci_b5 = tuple(round(x, 4) for x in wilson_interval(b5, n))
        ci_b10 = tuple(round(x, 4) for x in wilson_interval(b10, n))
        ci_p5 = tuple(round(x, 4) for x in wilson_interval(p5, n))
        ci_p10 = tuple(round(x, 4) for x in wilson_interval(p10, n))
        lines.append(
            f"- {split_label} (n={n} answerable): "
            f"Single@5={b5}/{n} ({b5/n:.3f}) CI95={ci_b5}, Single@10={b10}/{n} ({b10/n:.3f}) CI95={ci_b10} | "
            f"Planner@5={p5}/{n} ({p5/n:.3f}) CI95={ci_p5}, Planner@10={p10}/{n} ({p10/n:.3f}) CI95={ci_p10}"
        )

    abst = [r for r in rows if not r["evaluable"]]
    abst_ok = sum(1 for r in abst if r["abstain_ok"])
    lines.append(f"- abstain (period-guard multi_filing): {abst_ok}/{len(abst)} exact ({[r['id'] for r in abst]})")
    lines.append("")
    lines.append("Per-Question Recall (all_filings_found @5/@10):")
    for r in rows:
        if not r["evaluable"]:
            lines.append(
                f"  {r['id']} [{r['split']}] abstain: expected={r['expected']} actual={r['planner_status']} ok={r['abstain_ok']}"
            )
        else:
            lines.append(
                f"  {r['id']} [{r['split']}] targets={r['gold_count']} | "
                f"Single@5={r['base_r5']:.0f} Single@10={r['base_r10']:.0f} | "
                f"Planner@5={r['plan_r5']:.0f} Planner@10={r['plan_r10']:.0f} missing={r['missing']}"
            )

    text = "\n".join(lines) + "\n"
    REPORT_PATH.parent.mkdir(parents=True, exist_ok=True)
    REPORT_PATH.write_text(text, encoding="utf-8")
    print(text)
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(run_comparison()))
