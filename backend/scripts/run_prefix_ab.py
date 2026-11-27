"""Read-only 3-arm embedding prefix A/B comparison over 28 golden_v1 dev questions.

Compares against the production corpus via READ_DATABASE_URL / read_async_session_maker:
  1. query_prefix: "query: " + query
  2. live_prefix:  GuardedOpenAIEmbeddings._QUERY_PREFIX + query
  3. no_prefix:    raw query with no prefix

Executes both the 37 company-isolated sub-queries (matching build_production_retriever)
and the 28 raw questions via vector_search_chunks, with zero LLM and zero Cohere calls.
"""

from __future__ import annotations

import argparse
import asyncio
import datetime
import json
import sys
import uuid
from pathlib import Path
from typing import Any

import httpx
import yaml
from sqlalchemy import text

BACKEND_DIR = Path(__file__).resolve().parent.parent
REPO_ROOT = BACKEND_DIR.parent
if str(BACKEND_DIR / "src") not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR / "src"))
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.auth.scope import AccessScope, narrow_scope_for_subquery
from app.core.config import settings
from app.db.engine import engine, read_async_session_maker, read_engine
from app.db.models import Chunk
from app.graph.llm import _QUERY_PREFIX as LIVE_PREFIX
from app.graph.llm import GuardedOpenAIEmbeddings
from app.graph.nodes.analyze import analyze_question
from app.graph.nodes.merge import merge_subquery_evidence
from app.graph.state import SubQuery, SubQueryEvidence
from app.retrieval.queries import vector_search_chunks
from app.retrieval.rerank import expand_table_parts
from evals.metrics import (
    check_wrong_fiscal_year_retrieved,
    compute_recall_at_k,
    extract_expected_fiscal_years,
)

ARMS: dict[str, str] = {
    "query_prefix": "query: ",
    "live_prefix": LIVE_PREFIX,
    "no_prefix": "",
}
DEFAULT_BUDGET_USD = 1.00
MIN_BALANCE_FLOOR_USD = 0.30
EMBED_PRICE_PER_1M_USD = 0.020
OUTPUT_JSON_PATH = REPO_ROOT / "logs" / "phase3_prefix_ab_results.json"
LIVE_OUTPUT_JSON_PATH = REPO_ROOT / "logs" / "phase3_prefix_ab_live_post_p1.json"


def load_dev_questions() -> tuple[list[dict[str, Any]], dict[str, Any], set[str]]:
    """Load the 28 non-fault answerable dev questions from golden_v1 (held-out untouched)."""
    data = yaml.safe_load(
        (BACKEND_DIR / "evals" / "datasets" / "golden_v1.yaml").read_text(encoding="utf-8")
    )
    dev_ans = [
        q
        for q in data["questions"]
        if q.get("split") == "dev"
        and q.get("expected_behavior") == "answer"
        and q.get("scenario") != "dependency_failure"
    ]
    return dev_ans, data["identities"], set(data["filings"].keys())


def build_scope_for_question(q: dict[str, Any], identities: dict[str, Any]) -> AccessScope:
    id_name = q.get("identity", "partner")
    allowed = frozenset(identities[id_name]["coverage"])
    return AccessScope(
        user_id=uuid.uuid4(),
        role="partner" if id_name == "partner" else "analyst",
        allowed_tickers=allowed,
    )


def prepare_ab_inputs(
    questions: list[dict[str, Any]],
    identities: dict[str, Any],
    arms: dict[str, str] = ARMS,
) -> tuple[list[dict[str, Any]], list[tuple[str, str, str]], int]:
    """Build per-question sub-queries and deduplicated (arm, raw_text, prefixed_text) triples."""
    prepared: list[dict[str, Any]] = []
    subquery_total = 0
    seen_pairs: set[tuple[str, str]] = set()
    embed_pairs: list[tuple[str, str, str]] = []

    for q in questions:
        scope = build_scope_for_question(q, identities)
        an = analyze_question(q["question"], scope=scope, history=q.get("turns"))
        sub_queries = list(an.sub_queries)
        subquery_total += len(sub_queries)
        raw_q = q["question"]

        prepared.append(
            {
                "q": q,
                "scope": scope,
                "raw_query": raw_q,
                "sub_queries": sub_queries,
            }
        )

        for arm_name, prefix in arms.items():
            for txt in [raw_q, *[sq.query_text for sq in sub_queries]]:
                if (arm_name, txt) not in seen_pairs:
                    seen_pairs.add((arm_name, txt))
                    embed_pairs.append((arm_name, txt, f"{prefix}{txt}"))

    return prepared, embed_pairs, subquery_total


async def _apply_read_guards(
    session: Any,
    *,
    use_footnote_role: bool,
) -> None:
    """Apply read-only transaction guards on every transaction."""
    await session.execute(text("SET LOCAL transaction_read_only = on"))
    await session.execute(text("SET LOCAL statement_timeout = '10000'"))
    if use_footnote_role:
        await session.execute(text("SET LOCAL ROLE footnote_api"))


async def _probe_db_guards() -> dict[str, Any]:
    """Verify read_async_session_maker connectivity and probe SET LOCAL ROLE footnote_api safely."""
    footnote_role_active = False
    role_probe_note = "not_tested"
    async with read_async_session_maker() as s, s.begin():
        await s.execute(text("SET LOCAL transaction_read_only = on"))
        await s.execute(text("SET LOCAL statement_timeout = '10000'"))
        base_role = str((await s.execute(text("SELECT current_user"))).scalar() or "unknown")
        try:
            async with s.begin_nested():
                await s.execute(text("SET LOCAL ROLE footnote_api"))
                footnote_role_active = True
                active_role = str((await s.execute(text("SELECT current_user"))).scalar() or "unknown")
                role_probe_note = f"active ({active_role})"
        except Exception as exc:  # noqa: BLE001
            role_probe_note = f"unavailable ({type(exc).__name__}); using transaction_read_only=on"

        await _apply_read_guards(s, use_footnote_role=footnote_role_active)
        n_ready = int(
            (await s.execute(text("SELECT count(*) FROM filings WHERE status = 'ready'"))).scalar()
            or 0
        )
        n_chunks = int((await s.execute(text("SELECT count(*) FROM chunks"))).scalar() or 0)
        in_recovery = bool((await s.execute(text("SELECT pg_is_in_recovery()"))).scalar())

    return {
        "read_database_url_configured": bool((settings.READ_DATABASE_URL or "").strip()),
        "assert_read_only_sql_hook": True,
        "transaction_read_only": True,
        "statement_timeout_ms": 10000,
        "footnote_api_role_active": footnote_role_active,
        "role_probe_note": role_probe_note,
        "base_session_role": base_role,
        "pg_is_in_recovery": in_recovery,
        "ready_filings": n_ready,
        "total_chunks": n_chunks,
    }


async def _embed_with_app_client(
    embed_pairs: list[tuple[str, str, str]],
) -> tuple[dict[tuple[str, str], list[float]], int]:
    """Generate query vectors using GuardedOpenAIEmbeddings._build_client (same client as live app)."""
    token_totals = {"total": 0}

    async def _capture_usage(response: httpx.Response) -> None:
        if response.status_code != 200:
            return
        await response.aread()
        try:
            usage = response.json().get("usage", {})
            token_totals["total"] += int(
                usage.get("total_tokens") or usage.get("prompt_tokens") or 0
            )
        except (ValueError, TypeError):
            pass

    async with httpx.AsyncClient(
        timeout=60.0,
        event_hooks={"response": [_capture_usage]},
    ) as http_client:
        embedder = GuardedOpenAIEmbeddings(http_client=http_client)
        client = embedder._build_client(is_public_data=True)
        vectors: dict[tuple[str, str], list[float]] = {}
        batch_size = 64
        for i in range(0, len(embed_pairs), batch_size):
            batch = embed_pairs[i : i + batch_size]
            vecs = await client.aembed_documents([full for _, _, full in batch])
            for (arm_name, raw_txt, _), vec in zip(batch, vecs, strict=True):
                vectors[(arm_name, raw_txt)] = list(vec)
        return vectors, token_totals["total"]


async def _run_subquery_mode(
    prepared: list[dict[str, Any]],
    vectors: dict[tuple[str, str], list[float]],
    arm_name: str,
    filing_keys: set[str],
    *,
    use_footnote_role: bool,
) -> dict[str, dict[str, Any]]:
    """Replicate build_production_retriever (vector_search_chunks limit=20 + expand + merge)."""
    out: dict[str, dict[str, Any]] = {}
    async with read_async_session_maker() as s:
        for item in prepared:
            q = item["q"]
            qid = q["id"]
            scope: AccessScope = item["scope"]
            sqs: list[SubQuery] = item["sub_queries"]
            sub_results: list[SubQueryEvidence] = []
            async with s.begin():
                await _apply_read_guards(s, use_footnote_role=use_footnote_role)
                for sq in sqs:
                    sub_scope = narrow_scope_for_subquery(scope, sq.ticker)
                    vec = vectors[(arm_name, sq.query_text)]
                    base = list(
                        await vector_search_chunks(
                            s,
                            sq.query_text,
                            sub_scope,
                            is_public_data=True,
                            query_embedding=vec,
                            limit=20,
                            fiscal_year=sq.fiscal_year,
                        )
                    )
                    chosen = [
                        c
                        for c in base
                        if c.company_ticker.upper() == sq.ticker.upper()
                        and (sq.fiscal_year is None or c.fiscal_year == sq.fiscal_year)
                    ]
                    expanded = await expand_table_parts(s, chosen, scope=sub_scope) if chosen else []
                    sub_results.append(SubQueryEvidence(sub_query=sq, chunks=expanded))

            merged = merge_subquery_evidence(sub_results, scope=scope)
            chunks: list[Chunk] = list(merged.chunks)
            status, rec = compute_recall_at_k(
                chunks, q.get("evidence", []), filing_keys, k_values=(1, 3, 5, 10)
            )
            exp_fy = extract_expected_fiscal_years(q.get("evidence", []))
            wrong_fy = check_wrong_fiscal_year_retrieved(chunks, exp_fy)
            top1_raw = getattr(chunks[0], "similarity_score", None) if chunks else None
            out[qid] = {
                "status": status,
                "recall": rec or {1: 0.0, 3: 0.0, 5: 0.0, 10: 0.0},
                "wrong_fy": wrong_fy,
                "n_chunks": len(chunks),
                "top1_sim": round(float(top1_raw), 6) if top1_raw is not None else None,
            }
    return out


async def _run_raw_mode(
    prepared: list[dict[str, Any]],
    vectors: dict[tuple[str, str], list[float]],
    arm_name: str,
    filing_keys: set[str],
    *,
    use_footnote_role: bool,
) -> dict[str, dict[str, Any]]:
    """Run vector_search_chunks directly on the 28 raw dev questions (limit=20, scoped)."""
    out: dict[str, dict[str, Any]] = {}
    async with read_async_session_maker() as s:
        for item in prepared:
            q = item["q"]
            qid = q["id"]
            scope: AccessScope = item["scope"]
            raw_q: str = item["raw_query"]
            async with s.begin():
                await _apply_read_guards(s, use_footnote_role=use_footnote_role)
                vec = vectors[(arm_name, raw_q)]
                chunks = list(
                    await vector_search_chunks(
                        s,
                        raw_q,
                        scope,
                        is_public_data=True,
                        query_embedding=vec,
                        limit=20,
                    )
                )
            status, rec = compute_recall_at_k(
                chunks, q.get("evidence", []), filing_keys, k_values=(1, 3, 5, 10)
            )
            exp_fy = extract_expected_fiscal_years(q.get("evidence", []))
            wrong_fy = check_wrong_fiscal_year_retrieved(chunks, exp_fy)
            top1_raw = getattr(chunks[0], "similarity_score", None) if chunks else None
            out[qid] = {
                "status": status,
                "recall": rec or {1: 0.0, 3: 0.0, 5: 0.0, 10: 0.0},
                "wrong_fy": wrong_fy,
                "n_chunks": len(chunks),
                "top1_sim": round(float(top1_raw), 6) if top1_raw is not None else None,
            }
    return out


def summarize_mode(
    mode_results: dict[str, dict[str, dict[str, Any]]],
    qids: list[str],
) -> dict[str, Any]:
    """Compute macro averages, wrong_fy counts, mean top-1 cosine, and wins/losses vs live_prefix."""
    summary: dict[str, Any] = {"arms": {}, "vs_live_prefix": {}}
    n = len(qids)
    for arm_name, per_q in mode_results.items():
        sims = [per_q[qid]["top1_sim"] for qid in qids if per_q[qid]["top1_sim"] is not None]
        summary["arms"][arm_name] = {
            "macro_recall": {
                f"R@{k}": round(sum(per_q[qid]["recall"][k] for qid in qids) / n, 4)
                for k in (1, 3, 5, 10)
            },
            "hits": {
                f"R@{k}": int(sum(per_q[qid]["recall"][k] for qid in qids))
                for k in (1, 3, 5, 10)
            },
            "wrong_fiscal_year_count": sum(1 for qid in qids if per_q[qid]["wrong_fy"]),
            "wrong_fiscal_year_qids": [qid for qid in qids if per_q[qid]["wrong_fy"]],
            "mean_top1_cosine": round(sum(sims) / len(sims), 6) if sims else None,
            "mean_n_chunks": round(sum(per_q[qid]["n_chunks"] for qid in qids) / n, 2),
        }

    for arm_name in ("query_prefix", "no_prefix"):
        if arm_name not in mode_results or "live_prefix" not in mode_results:
            continue
        comp: dict[str, Any] = {}
        for k in (1, 3, 5, 10):
            wins = [
                qid
                for qid in qids
                if mode_results[arm_name][qid]["recall"][k]
                > mode_results["live_prefix"][qid]["recall"][k]
            ]
            losses = [
                qid
                for qid in qids
                if mode_results[arm_name][qid]["recall"][k]
                < mode_results["live_prefix"][qid]["recall"][k]
            ]
            comp[f"R@{k}"] = {"wins": wins, "losses": losses, "net": len(wins) - len(losses)}
        comp["wrong_fiscal_year"] = {
            "added": [
                qid
                for qid in qids
                if mode_results[arm_name][qid]["wrong_fy"]
                and not mode_results["live_prefix"][qid]["wrong_fy"]
            ],
            "removed": [
                qid
                for qid in qids
                if not mode_results[arm_name][qid]["wrong_fy"]
                and mode_results["live_prefix"][qid]["wrong_fy"]
            ],
        }
        summary["vs_live_prefix"][arm_name] = comp
    return summary


def _compare_live_to_query_baseline(
    subq_live: dict[str, dict[str, Any]],
    raw_live: dict[str, dict[str, Any]],
    subq_summary: dict[str, Any],
    raw_summary: dict[str, Any],
    qids: list[str],
) -> dict[str, Any]:
    """Compare live_prefix run results against query_prefix saved in phase3_prefix_ab_results.json."""
    baseline = json.loads(OUTPUT_JSON_PATH.read_text(encoding="utf-8"))

    def _per_q_mismatches(
        live_per_q: dict[str, dict[str, Any]],
        base_per_q: dict[str, dict[str, Any]],
    ) -> list[str]:
        mismatches: list[str] = []
        for qid in qids:
            live_rec = {str(k): v for k, v in live_per_q[qid]["recall"].items()}
            base_rec = {str(k): v for k, v in base_per_q[qid]["recall"].items()}
            if live_rec != base_rec or live_per_q[qid]["wrong_fy"] != base_per_q[qid]["wrong_fy"]:
                mismatches.append(qid)
        return mismatches

    def _discrete_equal(a: dict[str, Any], b: dict[str, Any]) -> bool:
        keys = ("macro_recall", "hits", "wrong_fiscal_year_count", "wrong_fiscal_year_qids", "mean_n_chunks")
        return all(a[k] == b[k] for k in keys)

    subq_live_arm = subq_summary["arms"]["live_prefix"]
    subq_base_arm = baseline["subquery_37"]["arms"]["query_prefix"]
    raw_live_arm = raw_summary["arms"]["live_prefix"]
    raw_base_arm = baseline["raw_28"]["arms"]["query_prefix"]

    subq_sum_eq = _discrete_equal(subq_live_arm, subq_base_arm)
    raw_sum_eq = _discrete_equal(raw_live_arm, raw_base_arm)
    subq_cos_diff = round(abs(subq_live_arm["mean_top1_cosine"] - subq_base_arm["mean_top1_cosine"]), 6)
    raw_cos_diff = round(abs(raw_live_arm["mean_top1_cosine"] - raw_base_arm["mean_top1_cosine"]), 6)
    subq_q_diff = _per_q_mismatches(subq_live, baseline["per_question_subquery_37"]["query_prefix"])
    raw_q_diff = _per_q_mismatches(raw_live, baseline["per_question_raw_28"]["query_prefix"])
    return {
        "baseline_file": OUTPUT_JSON_PATH.name,
        "subquery_37_summary_equal": subq_sum_eq,
        "raw_28_summary_equal": raw_sum_eq,
        "subquery_37_mean_top1_cosine_abs_diff": subq_cos_diff,
        "raw_28_mean_top1_cosine_abs_diff": raw_cos_diff,
        "subquery_37_per_question_mismatches": subq_q_diff,
        "raw_28_per_question_mismatches": raw_q_diff,
        "all_equal": subq_sum_eq and raw_sum_eq and not subq_q_diff and not raw_q_diff,
    }


async def run_experiment(*, preflight_only: bool, live_only: bool = False) -> dict[str, Any]:
    if not (settings.OPENAI_API_KEY or "").strip():
        raise RuntimeError("OPENAI_API_KEY must be set.")

    selected_arms = {"live_prefix": LIVE_PREFIX} if live_only else ARMS
    balance_before = DEFAULT_BUDGET_USD
    out_path = LIVE_OUTPUT_JSON_PATH if live_only else OUTPUT_JSON_PATH

    questions, identities, filing_keys = load_dev_questions()
    prepared, embed_pairs, subquery_total = prepare_ab_inputs(
        questions, identities, arms=selected_arms
    )
    unique_subquery_count = len(
        {sq.query_text for item in prepared for sq in item["sub_queries"]}
    )
    est_tokens = sum(len(full) for _, _, full in embed_pairs) / 4.0
    est_list_usd = (est_tokens / 1_000_000.0) * EMBED_PRICE_PER_1M_USD
    est_1_5x_usd = est_list_usd * 1.5
    if balance_before - est_1_5x_usd < MIN_BALANCE_FLOOR_USD:
        raise RuntimeError(
            f"Projected balance ${balance_before - est_1_5x_usd:.4f} below ${MIN_BALANCE_FLOOR_USD:.2f}"
        )

    try:
        db_guards = await _probe_db_guards()
        if preflight_only:
            return {
                "preflight": True,
                "live_only": live_only,
                "n_questions": len(prepared),
                "unique_subquery_count": unique_subquery_count,
                "subquery_call_count": subquery_total,
                "unique_embed_strings": len(embed_pairs),
                "est_tokens": round(est_tokens, 1),
                "est_list_usd": round(est_list_usd, 7),
                "projected_balance_after_usd": round(balance_before - est_1_5x_usd, 6),
                "db_guards": db_guards,
            }

        vectors, actual_tokens = await _embed_with_app_client(embed_pairs)
        actual_list_usd = (actual_tokens / 1_000_000.0) * EMBED_PRICE_PER_1M_USD
        actual_1_5x_usd = actual_list_usd * 1.5
        balance_after = balance_before - actual_1_5x_usd
        if balance_after < MIN_BALANCE_FLOOR_USD:
            raise RuntimeError(
                f"Post-embed balance ${balance_after:.4f} fell below ${MIN_BALANCE_FLOOR_USD:.2f}"
            )

        use_role = bool(db_guards["footnote_api_role_active"])
        qids = [item["q"]["id"] for item in prepared]

        subq_results: dict[str, dict[str, dict[str, Any]]] = {}
        raw_results: dict[str, dict[str, dict[str, Any]]] = {}
        for arm_name in selected_arms:
            subq_results[arm_name] = await _run_subquery_mode(
                prepared, vectors, arm_name, filing_keys, use_footnote_role=use_role
            )
            raw_results[arm_name] = await _run_raw_mode(
                prepared, vectors, arm_name, filing_keys, use_footnote_role=use_role
            )

        subq_summary = summarize_mode(subq_results, qids)
        raw_summary = summarize_mode(raw_results, qids)
        report: dict[str, Any] = {
            "timestamp_utc": datetime.datetime.now(datetime.UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "dataset": "golden_v1 dev (non-fault answerable, n=28; held-out untouched)",
            "search_function": "app.retrieval.queries.vector_search_chunks (pure vector, limit=20; same as build_production_retriever)",
            "embed_client": "app.graph.llm.GuardedOpenAIEmbeddings._build_client",
            "embed_model": settings.OPENAI_EMBEDDING_MODEL,
            "embed_dimensions": settings.OPENAI_EMBEDDING_DIMENSIONS,
            "live_only": live_only,
            "n_questions": len(prepared),
            "unique_subquery_count": unique_subquery_count,
            "subquery_call_count": subquery_total,
            "unique_embed_strings": len(embed_pairs),
            "actual_embed_tokens": actual_tokens,
            "actual_list_usd": round(actual_list_usd, 7),
            "actual_1_5x_usd": round(actual_1_5x_usd, 7),
            "balance_before_usd": balance_before,
            "balance_after_usd": round(balance_after, 6),
            "db_guards": db_guards,
            "arms_spec": selected_arms,
            "subquery_37": subq_summary,
            "raw_28": raw_summary,
            "per_question_subquery_37": subq_results,
            "per_question_raw_28": raw_results,
        }
        if live_only:
            report["parity_with_query_prefix"] = _compare_live_to_query_baseline(
                subq_results["live_prefix"],
                raw_results["live_prefix"],
                subq_summary,
                raw_summary,
                qids,
            )
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(json.dumps(report, indent=2), encoding="utf-8")
        return report
    finally:
        await read_engine.dispose()
        await engine.dispose()


def main() -> None:
    parser = argparse.ArgumentParser(description="Run read-only 3-arm embedding prefix A/B test.")
    parser.add_argument("--preflight", action="store_true", help="Probe DB guards and cost without OpenAI calls.")
    parser.add_argument("--live-only", action="store_true", help="Run only live_prefix and verify parity with query_prefix.")
    args = parser.parse_args()
    res = asyncio.run(run_experiment(preflight_only=args.preflight, live_only=args.live_only))
    summary = {k: v for k, v in res.items() if not k.startswith("per_question_")}
    print(json.dumps(summary, indent=2))


if __name__ == "__main__":
    main()
