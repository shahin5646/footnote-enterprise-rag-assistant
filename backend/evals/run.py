"""Evaluation runner for Footnote golden sets (M0.9).

Executes retrieval Recall@k and grounded answer evaluation over golden_v0.yaml,
strictly isolating dev results from held-out results and distinguishing uningested filings.
"""

from __future__ import annotations

import argparse
import asyncio
import datetime
import gzip
import hashlib
import json
import os
import re
import struct
import subprocess
import sys
import time
import uuid
from collections.abc import AsyncIterator, Sequence
from pathlib import Path
from typing import Any

import httpx
import yaml
from sqlalchemy import text

# Ensure backend and backend/src are on sys.path
BACKEND_DIR = Path(__file__).parent.parent
SRC_DIR = BACKEND_DIR / "src"
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from app.api.routes.chat import _RequestCachedEmbedder, build_production_retriever
from app.api.schemas import (
    ClarifyEvent,
    DoneEvent,
    ErrorEvent,
    IdkEvent,
    NoticeEvent,
    RefusalEvent,
    SentenceEvent,
)
from app.auth.scope import AccessScope
from app.cache.answer_cache import AnswerCacheService
from app.core.chunks import chunk_accession, chunk_loaded_filing, chunk_metadata
from app.core.config import settings
from app.db.engine import async_session_maker
from app.graph.graph import run_chat_graph
from app.graph.llm import GuardedOpenAIEmbeddings
from app.graph.nodes.analyze import analyze_question
from app.graph.nodes.claim_check import verify_claim_support
from app.graph.nodes.generate import (
    format_chunk_passage,
    generate_grounded_answer,
    stream_grounded_tokens,
)
from app.graph.nodes.subquery_rewrite import focus_subqueries
from app.grounding.citations import format_citation_from_chunk
from app.grounding.numbers import verify_numbers_grounded, verify_table_number_units
from app.grounding.stream_validator import (
    ClaimSupportResult,
    clean_sentence_for_display,
    stream_validated_sentences,
)
from app.retrieval.queries import hybrid_search_chunks, vector_search_chunks
from app.retrieval.rerank import expand_table_parts, rerank_chunks, rerank_chunks_with_fallback
from evals.judge import (
    SpendLimitExceededError,
    SpendTracker,
    evaluate_golden_gate,
    evaluate_item_with_judge,
    load_judge_planted_dataset,
)
from evals.metrics import (
    QuestionEvalResult,
    aggregate_metrics_by_split,
    check_golden_facts_present,
    check_wrong_fiscal_year_retrieved,
    compute_faithfulness_from_numbers,
    compute_recall_at_k,
    extract_expected_fiscal_years,
)


def load_golden_dataset(path: Path | None = None, dataset: str = "golden_v0") -> dict[str, Any]:
    """Load golden dataset YAML file by explicit path or dataset name (golden_v0, golden_v1)."""
    if path is None:
        datasets_dir = Path(__file__).parent / "datasets"
        if dataset in ("golden_v0", "golden_v1"):
            path = datasets_dir / f"{dataset}.yaml"
        else:
            candidate = Path(dataset)
            path = candidate if candidate.is_file() else (datasets_dir / dataset)
    if not path.is_file():
        raise FileNotFoundError(f"Golden dataset not found at {path}")
    return yaml.safe_load(path.read_text(encoding="utf-8"))


def get_git_info() -> tuple[str, bool]:
    """Retrieve current short git commit hash and dirty status."""
    try:
        out = subprocess.check_output(
            ["git", "rev-parse", "--short", "HEAD"], stderr=subprocess.DEVNULL
        )
        commit = out.decode().strip()
    except Exception:  # noqa: BLE001
        commit = "unknown"

    try:
        status_out = subprocess.check_output(
            ["git", "status", "--porcelain"], stderr=subprocess.DEVNULL
        )
        dirty = bool(status_out.decode().strip())
    except Exception:  # noqa: BLE001
        dirty = False

    return commit, dirty


async def get_ingested_filing_keys(session: Any, dataset_filings: dict[str, Any]) -> set[str]:
    """Determine which filing keys in golden dataset are currently ready in the DB."""
    query = text("SELECT accession, status FROM filings WHERE status = 'ready'")
    result = await session.execute(query)
    ready_accessions = {row[0] for row in result.fetchall()}

    ingested_keys: set[str] = set()
    for f_key, f_meta in dataset_filings.items():
        if f_meta.get("accession") in ready_accessions:
            ingested_keys.add(f_key)

    # In M0 thin slice, if DB is populated with Apple FY2025
    if not ingested_keys and ready_accessions:
        # Fallback by year/ticker if needed
        ingested_keys.add("aapl_fy2025")

    return ingested_keys


def load_frozen_dev_query_vectors() -> dict[str, list[float]]:
    """Load pre-computed frozen query embeddings for the 15 evaluable dev questions."""
    fixtures_dir = BACKEND_DIR / "tests" / "fixtures"
    bin_path = fixtures_dir / "ci_dev_query_vectors.bin.gz"
    json_path = fixtures_dir / "ci_dev_query_vectors.json"
    if not bin_path.is_file() or not json_path.is_file():
        return {}

    with open(json_path, encoding="utf-8") as f:
        meta = json.load(f)
    with gzip.open(bin_path, "rb") as f:
        raw_bytes = f.read()

    vectors: dict[str, list[float]] = {}
    floats_per_vec = 1536
    for i, item in enumerate(meta):
        offset = i * floats_per_vec * 2
        chunk_b = raw_bytes[offset : offset + floats_per_vec * 2]
        vec = list(struct.unpack(f"<{floats_per_vec}e", chunk_b))
        vectors[item["id"]] = vec
    return vectors


def _serialize_chunk_for_replay(chunk: Any) -> dict[str, Any]:
    """Serialize chunk attributes needed for deterministic $0.00 --replay validation."""
    meta = chunk_metadata(chunk)
    filing = chunk_loaded_filing(chunk)
    acc = chunk_accession(chunk)
    form = (
        getattr(chunk, "form", None)
        or meta.get("form")
        or (getattr(filing, "form", None) if filing is not None else "10-K")
    )
    sim = getattr(chunk, "similarity_score", None)
    return {
        "id": str(getattr(chunk, "id", "") or ""),
        "company_ticker": str(getattr(chunk, "company_ticker", "") or ""),
        "fiscal_year": int(getattr(chunk, "fiscal_year", 0) or 0),
        "printed_page": int(getattr(chunk, "printed_page", 0) or 0),
        "section": str(getattr(chunk, "section", "") or ""),
        "accession": str(acc) if acc else "",
        "form": str(form or "10-K"),
        "kind": str(getattr(chunk, "kind", "text") or "text"),
        "table_unit": getattr(chunk, "table_unit", None),
        "header": str(getattr(chunk, "header", "") or ""),
        "text": str(getattr(chunk, "text", "") or ""),
        "similarity_score": float(sim) if sim is not None else None,
        "metadata": dict(meta),
    }


def _chunk_text_sha256(chunk_dict: dict[str, Any]) -> str:
    """Return compact SHA-256 digest of a serialized chunk's header and body for ref-only audit trails."""
    raw = f"{chunk_dict.get('header', '')}\n{chunk_dict.get('text', '')}".encode()
    return hashlib.sha256(raw).hexdigest()[:16]


def load_saved_per_question_costs(
    results_dir: Path | None = None,
) -> tuple[dict[str, float], dict[str, float], list[str]]:
    """Load per-question saved list costs (mean total cost_usd & OpenAI-only est) from clean full/graph runs."""
    r_dir = results_dir or (Path(__file__).parent / "results")
    if not r_dir.exists():
        return {}, {}, []

    clean_runs: list[tuple[Path, dict[str, Any]]] = []
    for fpath in sorted(r_dir.glob("*.json")):
        name = fpath.name
        if "_dirty" in name or "_replay" in name or "judge_calibration" in name:
            continue
        try:
            payload = json.loads(fpath.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        if not isinstance(payload, dict) or payload.get("mode") != "full":
            continue
        if (payload.get("config") or {}).get("retrieval_method") != "graph":
            continue
        if payload.get("questions"):
            clean_runs.append((fpath, payload))

    if not clean_runs:
        return {}, {}, []

    latest_commit = clean_runs[-1][1].get("commit")
    matching = [(p, d) for p, d in clean_runs if d.get("commit") == latest_commit] or [clean_runs[-1]]

    total_samples: dict[str, list[float]] = {}
    openai_samples: dict[str, list[float]] = {}
    for _p, payload in matching:
        for item in payload.get("questions", []):
            qid = str(item.get("id") or "")
            raw_cost = item.get("cost_usd")
            if not qid or not isinstance(raw_cost, (int, float)):
                continue
            c_val = float(raw_cost)
            cohere_cost = 0.002 if item.get("rerank_latency_ms") is not None else 0.0
            oai_val = max(0.0, c_val - cohere_cost)
            total_samples.setdefault(qid, []).append(c_val)
            openai_samples.setdefault(qid, []).append(oai_val)

    per_id_total = {qid: sum(vals) / len(vals) for qid, vals in total_samples.items() if vals}
    per_id_openai = {qid: sum(vals) / len(vals) for qid, vals in openai_samples.items() if vals}
    source_names = [p.name for p, _ in matching]
    return per_id_total, per_id_openai, source_names


def estimate_run_budget(
    num_questions: int,
    *,
    mode: str,
    run_judge: bool,
    retrieval_method: str,
    balance_usd: float = 1.00,
    floor_usd: float = 0.30,
    question_ids: Sequence[str] | None = None,
    results_dir: Path | None = None,
) -> dict[str, Any]:
    """Estimate list and 1.5x OpenAI spend using saved per-question costs when target IDs are given."""
    per_id_costs: dict[str, float] = {}
    per_id_openai: dict[str, float] = {}
    source_files: list[str] = []

    if mode == "full" and retrieval_method == "graph":
        saved_total, saved_openai, source_files = load_saved_per_question_costs(results_dir=results_dir)
        fallback_list = (
            sum(saved_total.values()) / len(saved_total)
            if saved_total
            else (0.006175 if run_judge else 0.005900)
        )
        fallback_openai = (
            sum(saved_openai.values()) / len(saved_openai)
            if saved_openai
            else max(0.0, fallback_list - 0.002)
        )
        if question_ids:
            est_list = 0.0
            est_openai_list = 0.0
            for qid in question_ids:
                c_tot = saved_total.get(qid, fallback_list)
                c_oai = saved_openai.get(qid, fallback_openai)
                per_id_costs[qid] = round(c_tot, 6)
                per_id_openai[qid] = round(c_oai, 6)
                est_list += c_tot
                est_openai_list += c_oai
            est_list = round(est_list, 6)
            est_openai_list = round(est_openai_list, 6)
        else:
            est_list = round(max(0, num_questions) * fallback_list, 6)
            est_openai_list = round(max(0, num_questions) * fallback_openai, 6)
    elif mode == "full":
        per_q_list = 0.004000
        est_list = round(max(0, num_questions) * per_q_list, 6)
        est_openai_list = est_list
    else:
        per_q_list = 0.000100
        est_list = round(max(0, num_questions) * per_q_list, 6)
        est_openai_list = est_list

    est_1_5x = round(est_list * 1.5, 6)
    est_openai_1_5x = round(est_openai_list * 1.5, 6)
    left_list = round(balance_usd - est_list, 6)
    left_1_5x = round(balance_usd - est_1_5x, 6)
    return {
        "question_count": len(question_ids) if question_ids else num_questions,
        "balance_usd": balance_usd,
        "floor_usd": floor_usd,
        "est_list_usd": est_list,
        "est_1_5x_usd": est_1_5x,
        "est_openai_only_list_usd": est_openai_list,
        "est_openai_only_1_5x_usd": est_openai_1_5x,
        "balance_left_list_usd": left_list,
        "balance_left_1_5x_usd": left_1_5x,
        "within_floor_1_5x": left_1_5x >= floor_usd,
        "per_id_costs_usd": per_id_costs,
        "per_id_openai_only_usd": per_id_openai,
        "cost_sources": source_files,
    }


def append_openai_spend_ledger(
    *,
    run_label: str,
    est_list_usd: float,
    est_1_5x_usd: float,
    balance_entered_usd: float,
    balance_after_usd: float,
    status: str = "planned",
    notes: str = "",
    ledger_path: Path | None = None,
) -> Path:
    """Append an entry to logs/openai_spend_ledger.log (append-only, gitignored)."""
    default_target = BACKEND_DIR.parent / "logs" / "openai_spend_ledger.log"
    if ledger_path is None and os.environ.get("PYTEST_CURRENT_TEST"):
        return default_target
    target = ledger_path or default_target
    target.parent.mkdir(parents=True, exist_ok=True)
    if not target.exists():
        target.write_text(
            "# OpenAI Spend Ledger (append-only)\n"
            "# timestamp_utc | run | est_list_usd | est_1_5x_usd | balance_entered_usd | balance_after_usd | status | notes\n",
            encoding="utf-8",
        )
    ts = datetime.datetime.now(datetime.UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    line = (
        f"{ts} | {run_label} | ${est_list_usd:.6f} | ${est_1_5x_usd:.6f} | "
        f"${balance_entered_usd:.4f} | ${balance_after_usd:.4f} | {status} | {notes}\n"
    )
    with target.open("a", encoding="utf-8") as fh:
        fh.write(line)
    return target


def _load_replay_sidecar(
    replay_path: Path, payload: dict[str, Any]
) -> dict[str, list[dict[str, Any]]]:
    """Load sidecar chunk payloads linked from a saved evaluation run, if present."""
    candidate_sidecars: list[Path] = []
    payload_file_rel = payload.get("replay_payload_file")
    if payload_file_rel:
        candidate_sidecars.append(replay_path.parent / str(payload_file_rel))
    candidate_sidecars.append(replay_path.parent / "replay_cache" / f"{replay_path.stem}_chunks.json")
    for sidecar_path in candidate_sidecars:
        if sidecar_path.is_file():
            return json.loads(sidecar_path.read_text(encoding="utf-8"))
    return {}


def _reconstruct_replay_scope(
    raw_scope: dict[str, Any], evidence: Sequence[dict[str, Any]]
) -> AccessScope:
    """Rebuild AccessScope from saved replay metadata or gold-evidence tickers."""
    if raw_scope:
        return AccessScope(
            user_id=uuid.UUID(raw_scope.get("user_id") or str(uuid.uuid4())),
            role=str(raw_scope.get("role", "analyst")),
            allowed_tickers=frozenset(raw_scope.get("allowed_tickers", [])),
        )
    tickers = {str(ev.get("ticker", "")).upper() for ev in evidence if ev.get("ticker")}
    return AccessScope(user_id=uuid.uuid4(), role="analyst", allowed_tickers=frozenset(tickers))


def _score_answer_grounding(
    answer: str,
    eval_chunks: Sequence[Any],
    facts: list[dict[str, Any]],
    *,
    has_sentences: bool,
    withheld: bool,
    require_chunks_for_numbers: bool,
    require_tables_for_units: bool,
) -> tuple[
    Any,
    bool | None,
    list[str],
    bool | None,
    list[str],
    bool | None,
    list[dict[str, Any]],
    float | None,
]:
    """Run deterministic number grounding, table-unit check, and golden-fact match."""
    cited_texts = [f"{getattr(c, 'header', '')}\n{getattr(c, 'text', '')}" for c in eval_chunks]
    num_res = (
        verify_numbers_grounded(answer, cited_texts, cited_chunks=eval_chunks)
        if (has_sentences and (eval_chunks or not require_chunks_for_numbers))
        else None
    )
    table_passages = [
        getattr(c, "text", "") for c in eval_chunks if getattr(c, "kind", "") == "table"
    ]
    unit_res = (
        verify_table_number_units(answer, table_passages)
        if (has_sentences and (table_passages or not require_tables_for_units))
        else None
    )
    numeric_grounding = num_res.is_verified if num_res else (False if withheld else None)
    unverified_numbers = list(num_res.unverified_numbers) if num_res else []
    unit_check_valid = unit_res.is_valid if unit_res else None
    unscaled_table_numbers = list(unit_res.unscaled_table_numbers) if unit_res else []

    gf_present, missing_gf = check_golden_facts_present(answer, facts)
    correctness = (1.0 if gf_present else 0.0) if gf_present is not None else None
    return (
        num_res,
        numeric_grounding,
        unverified_numbers,
        unit_check_valid,
        unscaled_table_numbers,
        gf_present,
        missing_gf,
        correctness,
    )


def _load_validated_replay_chunks(
    qid: str,
    item: dict[str, Any],
    sidecar_chunks_by_id: dict[str, list[dict[str, Any]]],
) -> tuple[list[Any], list[dict[str, Any]], list[dict[str, Any]]]:
    """Load saved chunks for one question and verify SHA-256 digests when recorded."""
    from types import SimpleNamespace

    raw_chunks = sidecar_chunks_by_id.get(qid)
    if raw_chunks is None:
        raw_chunks = item.get("replay_chunks") or []
    chunk_refs = list(item.get("replay_chunk_refs") or [])
    if chunk_refs and raw_chunks:
        expected_hashes = {
            str(r.get("chunk_id", "")): str(r.get("sha256", "")) for r in chunk_refs
        }
        for rc in raw_chunks:
            if isinstance(rc, dict):
                cid = str(rc.get("id", ""))
                exp_h = expected_hashes.get(cid)
                if exp_h and _chunk_text_sha256(rc) != exp_h:
                    raise ValueError(f"Replay sidecar chunk sha256 mismatch for {qid}:{cid}")
    eval_chunks = [SimpleNamespace(**rc) for rc in raw_chunks if isinstance(rc, dict)]
    return eval_chunks, raw_chunks, chunk_refs


async def _replay_streamed_generations(
    raw_gens: list[str],
    saved_claim_outputs: list[dict[str, Any]],
    eval_chunks: list[Any],
    scope: AccessScope,
) -> tuple[str, list[Any], bool, bool, list[dict[str, Any]], list[Any]]:
    """Replay saved token generations through stream_validated_sentences using saved claim checks."""

    async def _replay_claim_verifier(
        sent: str,
        _passages: list[str],
        *,
        _saved: list[dict[str, Any]] = saved_claim_outputs,
    ) -> ClaimSupportResult:
        norm = " ".join(sent.split())
        for entry in _saved:
            if " ".join(str(entry.get("sentence", "")).split()) == norm:
                return ClaimSupportResult(
                    supported=bool(entry.get("supported", False)),
                    reason=entry.get("reason"),
                    claim_check_ms=float(entry.get("claim_check_ms") or 0.0),
                )
        return ClaimSupportResult(
            supported=False,
            reason="replay_claim_verifier_miss",
            claim_check_ms=0.0,
        )

    async def _replay_stream(
        attempt: int,
        *,
        _gens: list[str] = raw_gens,
    ) -> AsyncIterator[str]:
        idx = min(max(0, attempt - 1), len(_gens) - 1)
        for tok in re.findall(r"\S+\s*", _gens[idx]):
            yield tok

    events: list[Any] = []
    trace: list[dict[str, Any]] = []
    async for ev in stream_validated_sentences(
        _replay_stream,
        eval_chunks,
        scope=scope,
        claim_verifier=_replay_claim_verifier,
    ):
        if ev.type == "sentence":
            display_text = clean_sentence_for_display(ev.text)
            events.append(("sentence", display_text, list(ev.citations)))
        elif ev.type == "idk":
            events.append(("idk", ev.text))
        elif ev.type == "notice":
            trace.append(
                {
                    "gate": "stream_validator",
                    "event": "notice",
                    "notice_kind": ev.notice_kind,
                    "failure_reason": ev.failure_reason,
                    "unverified_numbers": list(ev.unverified_numbers),
                    "retried": ev.retried,
                    "claim_check_ms": ev.claim_check_ms,
                    "sentence": ev.withheld_sentence,
                }
            )
            events.append(("notice", ev.notice_kind, ev.text))

    sent_parts = [e for e in events if e[0] == "sentence"]
    idk_parts = [e for e in events if e[0] == "idk"]
    notice_parts = [e for e in events if e[0] == "notice"]
    answer = " ".join(e[1] for e in sent_parts) if sent_parts else (idk_parts[-1][1] if idk_parts else "")
    citations = [cit for e in sent_parts for cit in e[2]]
    is_idk = bool(idk_parts) and not bool(sent_parts)
    withheld = any(n[1] == "withheld" for n in notice_parts)
    return answer, citations, is_idk, withheld, trace, sent_parts


async def _replay_one_question(
    item: dict[str, Any],
    *,
    q_meta: dict[str, Any],
    ingested_filings: set[str],
    sidecar_chunks_by_id: dict[str, list[dict[str, Any]]],
) -> QuestionEvalResult:
    """Re-run deterministic validation, grounding, and metrics for one saved eval item."""
    qid = item.get("id", "")
    evidence = q_meta.get("evidence", [])
    facts = q_meta.get("answer_facts", [])
    raw_scope = item.get("replay_scope") or {}
    scope = _reconstruct_replay_scope(raw_scope, evidence)
    eval_chunks, raw_chunks, chunk_refs = _load_validated_replay_chunks(
        qid, item, sidecar_chunks_by_id
    )
    raw_gens: list[str] = list(item.get("raw_generations") or [])
    saved_claim_outputs: list[dict[str, Any]] = list(item.get("claim_verifier_outputs") or [])

    if raw_gens:
        answer, citations, is_idk, withheld, trace, sent_parts = await _replay_streamed_generations(
            raw_gens, saved_claim_outputs, eval_chunks, scope
        )
    else:
        answer = str(item.get("answer") or "")
        citations = list(item.get("citations") or [])
        is_idk = bool(item.get("is_idk", False))
        withheld = bool(item.get("withheld", False))
        trace = list(item.get("validation_trace") or [])
        sent_parts = [("sentence", answer, citations)] if (answer and not is_idk and not withheld) else []

    (
        num_res,
        numeric_grounding,
        unverified_numbers,
        unit_check_valid,
        unscaled_table_numbers,
        gf_present,
        missing_gf,
        correctness,
    ) = _score_answer_grounding(
        answer,
        eval_chunks,
        facts,
        has_sentences=bool(sent_parts),
        withheld=withheld,
        require_chunks_for_numbers=True,
        require_tables_for_units=True,
    )
    status = str(item.get("status", "evaluable"))
    numeric_exactness = (
        (1.0 if (numeric_grounding is True and not withheld) else 0.0)
        if status == "evaluable"
        else None
    )

    if answer == (item.get("answer") or "") and item.get("judge_supported") is not None:
        judge_supported = item.get("judge_supported")
        judge_reason = item.get("judge_reason")
        judge_quoted_evidence = item.get("judge_quoted_evidence")
        judge_relevancy = item.get("judge_relevancy")
        faithfulness = item.get("faithfulness")
    else:
        judge_supported = None
        judge_reason = "replay_answer_changed_not_rejudged"
        judge_quoted_evidence = None
        judge_relevancy = None
        faithfulness = (
            compute_faithfulness_from_numbers(
                num_res.answer_numbers, num_res.grounded_numbers, num_res.unverified_numbers
            )
            if (num_res and not withheld)
            else 0.0
        )

    recalls_raw = item.get("recall_at_k")
    recalls = {int(k): float(v) for k, v in recalls_raw.items()} if isinstance(recalls_raw, dict) else None
    if eval_chunks and evidence:
        status, recalls = compute_recall_at_k(
            retrieved_chunks=eval_chunks,
            gold_evidence=evidence,
            ingested_filings=ingested_filings,
            k_values=(1, 3, 5),
        )

    return QuestionEvalResult(
        question_id=qid,
        split=str(item.get("split", "dev")),
        question_type=str(item.get("type", "number_lookup")),
        risk=str(q_meta.get("risk", "high")),
        scenario=str(q_meta.get("scenario", "normal")),
        expected_behavior=str(q_meta.get("expected_behavior", "answer")),
        status=status,
        required_filings=list(item.get("required_filings") or []),
        retrieved_chunk_ids=list(item.get("retrieved_chunk_ids") or []),
        retrieved_pages=list(item.get("retrieved_pages") or []),
        cosine_distances=list(item.get("cosine_distances") or []),
        gold_pages_per_filing=dict(item.get("gold_pages") or {}),
        recall_at_k=recalls,
        faithfulness=faithfulness,
        numeric_exactness=numeric_exactness,
        top1_score=item.get("top1_score"),
        top5_score=item.get("top5_score"),
        similarity_scores=list(item.get("similarity_scores") or []),
        wrong_fiscal_year_retrieved=bool(item.get("wrong_fiscal_year_retrieved", False)),
        answer=answer,
        citations=citations,
        numeric_grounding=numeric_grounding,
        unverified_numbers=unverified_numbers,
        unit_check_valid=unit_check_valid,
        unscaled_table_numbers=unscaled_table_numbers,
        golden_facts_present=gf_present,
        missing_golden_facts=missing_gf,
        finish_reason="replay",
        cost_usd=0.0,
        correctness=correctness,
        is_idk=is_idk,
        withheld=withheld,
        validation_trace=trace,
        judge_supported=judge_supported,
        judge_reason=judge_reason,
        judge_quoted_evidence=judge_quoted_evidence,
        judge_relevancy=judge_relevancy,
        raw_generations=raw_gens,
        claim_verifier_outputs=saved_claim_outputs,
        replay_chunk_refs=chunk_refs
        or [
            {"chunk_id": str(rc.get("id", "")), "sha256": _chunk_text_sha256(rc)}
            for rc in raw_chunks
            if isinstance(rc, dict)
        ],
        replay_chunks=[rc for rc in raw_chunks if isinstance(rc, dict)],
        replay_scope=raw_scope,
    )


async def replay_eval_results(
    replay_path: Path,
    *,
    dataset: str = "golden_v1",
    ids: set[str] | None = None,
) -> tuple[list[QuestionEvalResult], dict[str, Any], str, str, str]:
    """Re-run deterministic validator, abstention split, calc verification, and idk routing at $0.00."""
    payload = json.loads(replay_path.read_text(encoding="utf-8"))
    sidecar_chunks_by_id = _load_replay_sidecar(replay_path, payload)

    data = load_golden_dataset(dataset=dataset)
    gold_by_id = {q["id"]: q for q in data.get("questions", [])}
    ingested_filings = set(data.get("filings", {}).keys())

    replayed = [
        await _replay_one_question(
            item,
            q_meta=gold_by_id.get(item.get("id", ""), {}),
            ingested_filings=ingested_filings,
            sidecar_chunks_by_id=sidecar_chunks_by_id,
        )
        for item in payload.get("questions", [])
        if not ids or item.get("id", "") in ids
    ]
    summaries = aggregate_metrics_by_split(replayed)
    return (
        replayed,
        summaries,
        str(payload.get("split", "dev")),
        str(payload.get("mode", "full")),
        str(payload.get("model", settings.OPENAI_CHAT_MODEL)),
    )


def _extract_gold_pages_per_filing(evidence: list[dict[str, Any]]) -> dict[str, list[int]]:
    """Collect sorted gold printed page numbers per referenced filing."""
    gold_pages_per_filing: dict[str, list[int]] = {}
    for ev in evidence:
        f_name = ev.get("filing", "unknown")
        pages: set[int] = set()
        p = ev.get("primary_page")
        if p is not None and p > 0:
            pages.add(p)
        for ap in ev.get("acceptable_pages", []):
            if ap > 0:
                pages.add(ap)
        gold_pages_per_filing[f_name] = sorted(pages)
    return gold_pages_per_filing


def _build_eval_scope(
    q: dict[str, Any],
    identities: dict[str, Any] | None,
    evidence: list[dict[str, Any]],
) -> AccessScope:
    """Resolve retrieval AccessScope from explicit identity coverage or question evidence."""
    identity_name = q.get("identity")
    if identities and identity_name in identities:
        allowed_cov = frozenset(identities[identity_name].get("coverage", []))
        return AccessScope(
            user_id=uuid.uuid4(),
            role="partner" if identity_name == "partner" else "analyst",
            allowed_tickers=allowed_cov,
        )
    if evidence:
        target_tickers = {
            str(ev.get("ticker", "AAPL")).upper() for ev in evidence if ev.get("ticker")
        }
    else:
        target_tickers = {"AAPL", "AMZN", "GOOGL", "MSFT", "NVDA"}
    return AccessScope(
        user_id=uuid.uuid4(), role="analyst", allowed_tickers=frozenset(target_tickers)
    )


def _summarize_similarity_scores(
    chunks: Sequence[Any],
) -> tuple[list[float], float | None, float | None]:
    """Return non-null chunk similarity scores plus top-1 and top-5 (or last) summary."""
    sim_scores = [
        float(c.similarity_score)
        for c in chunks
        if getattr(c, "similarity_score", None) is not None
    ]
    top1_score = sim_scores[0] if len(sim_scores) >= 1 else None
    top5_score = sim_scores[4] if len(sim_scores) >= 5 else (sim_scores[-1] if sim_scores else None)
    return sim_scores, top1_score, top5_score


def _collect_graph_stream_outcome(
    events: Sequence[Any], graph_error: str | None
) -> tuple[list[Any], str, list[str], bool, bool, str]:
    """Extract answer text, citations, abstention/withheld flags, and finish reason from events."""
    sentence_evs = [e for e in events if isinstance(e, SentenceEvent)]
    notice_evs = [e for e in events if isinstance(e, NoticeEvent)]
    idk_evs = [e for e in events if isinstance(e, IdkEvent)]
    refusal_evs = [e for e in events if isinstance(e, RefusalEvent)]
    clarify_evs = [e for e in events if isinstance(e, ClarifyEvent)]
    error_evs = [e for e in events if isinstance(e, ErrorEvent)]
    done_evs = [e for e in events if isinstance(e, DoneEvent)]

    if sentence_evs:
        answer = " ".join(s.text for s in sentence_evs)
    elif idk_evs:
        answer = idk_evs[-1].message
    elif refusal_evs:
        answer = refusal_evs[-1].message
    elif clarify_evs:
        answer = clarify_evs[-1].question
    elif error_evs:
        answer = error_evs[-1].message
    else:
        answer = f"Error during graph run: {graph_error}" if graph_error else ""

    citations = [c.label for s in sentence_evs for c in s.citations]
    withheld = any(n.kind == "withheld" for n in notice_evs)
    is_idk = bool(idk_evs) and not bool(sentence_evs)
    finish_reason = done_evs[-1].mode if done_evs else ("error" if graph_error else "stop")
    return sentence_evs, answer, citations, withheld, is_idk, finish_reason


async def _compute_graph_judge_metrics(
    *,
    qid: str,
    question_text: str,
    answer: str,
    status: str,
    mode: str,
    withheld: bool,
    numeric_grounding: bool | None,
    num_res: Any,
    run_judge: bool,
    eval_chunks: Sequence[Any],
    model: str | None,
    spend_tracker: SpendTracker | None,
    usage_totals: dict[str, Any],
    http_client: httpx.AsyncClient,
) -> tuple[float | None, float | None, bool | None, str | None, str | None, float | None]:
    """Compute numeric exactness, faithfulness, and optional LLM judge outputs for graph eval."""
    if not (status == "evaluable" and mode == "full"):
        return None, None, None, None, None, None

    numeric_exactness = 1.0 if (numeric_grounding is True and not withheld) else 0.0
    faithfulness = (
        compute_faithfulness_from_numbers(
            num_res.answer_numbers, num_res.grounded_numbers, num_res.unverified_numbers
        )
        if num_res
        else 0.0
    )
    judge_supported: bool | None = None
    judge_reason: str | None = None
    judge_quoted_evidence: str | None = None
    judge_relevancy: float | None = None

    if run_judge and eval_chunks and answer:
        passages = [
            format_chunk_passage(c, tag=f"P{i}", citation=format_citation_from_chunk(c))
            for i, c in enumerate(eval_chunks, 1)
        ]
        j_res = await evaluate_item_with_judge(
            item_id=qid,
            question=question_text,
            passages=passages,
            answer=answer,
            is_public_data=True,
            judge_model=settings.JUDGE_CHAT_MODEL or "gpt-5.4-nano-2026-03-17",
            generator_model=model or settings.OPENAI_CHAT_MODEL,
            prompt_version="v2",
            use_cache=False,
            short_circuit_deterministic=True,
            spend_tracker=spend_tracker,
            question_spent_usd=usage_totals["cost_usd"],
            http_client=http_client,
        )
        judge_supported = j_res.judge_supported
        judge_reason = j_res.reason
        judge_quoted_evidence = j_res.quoted_evidence
        judge_relevancy = j_res.relevancy_score
        faithfulness = 1.0 if j_res.effective_supported else 0.0
        usage_totals["prompt"] += j_res.prompt_tokens
        usage_totals["completion"] += j_res.completion_tokens
        # Pinned to nano rates for zero behavior change vs prior literal pricing.
        usage_totals["cost_usd"] += SpendTracker.cost_for_tokens(
            "gpt-5.4-nano", j_res.prompt_tokens, j_res.completion_tokens
        )

    return (
        numeric_exactness,
        faithfulness,
        judge_supported,
        judge_reason,
        judge_quoted_evidence,
        judge_relevancy,
    )


def _make_graph_eval_hooks(
    *,
    question_text: str,
    session: Any,
    embedder: Any,
    model: str | None,
    prompt_version: str | None,
    rerank_top_n: int,
    spend_tracker: SpendTracker | None,
    eval_http_client: httpx.AsyncClient,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Create stateful graph evaluation hooks and a shared capture dict."""
    prod_retriever = build_production_retriever(session, question=question_text, embedder=embedder)
    chat_model_name = model or settings.OPENAI_CHAT_MODEL
    cap: dict[str, Any] = {
        "pre_chunks": [],
        "final_chunks": [],
        "rerank_lat": [],
        "rerank_cost": [],
        "validation_trace": [],
        "raw_generations": [],
        "claim_verifier_outputs": [],
        "usage": {"prompt": 0, "completion": 0, "cost_usd": 0.0},
    }

    def _record_tok_usage(usage_dict: dict[str, Any], used_model: str | None = None) -> None:
        p_t = int(usage_dict.get("prompt_tokens") or usage_dict.get("input_tokens") or 0)
        c_t = int(usage_dict.get("completion_tokens") or usage_dict.get("output_tokens") or 0)
        m_name = used_model or chat_model_name
        cap["usage"]["prompt"] += p_t
        cap["usage"]["completion"] += c_t
        call_cost = (
            spend_tracker.record_usage(m_name, p_t, c_t)
            if spend_tracker is not None
            else SpendTracker.cost_for_tokens(m_name, p_t, c_t)
        )
        cap["usage"]["cost_usd"] += call_cost

    def _check_call_budget(chunks_for_est: Sequence[Any] = ()) -> None:
        if spend_tracker is None:
            return
        est_chars = len(question_text) + sum(
            len(getattr(c, "text", "") or "") for c in chunks_for_est
        )
        spend_tracker.check_before_call(
            estimated_cost_usd=spend_tracker.estimate_input_cost(chat_model_name, est_chars),
            question_spent_usd=cap["usage"]["cost_usd"],
        )

    async def _spy_retriever(sq: Any, sc: AccessScope) -> list[Any]:
        res = list(await prod_retriever(sq, sc))
        cap["pre_chunks"].extend(res)
        return res

    async def _spy_rerank(rq: str, ch: list[Any], sc: AccessScope) -> Any:
        out = await rerank_chunks_with_fallback(
            rq,
            ch,
            sc,
            top_n=max(rerank_top_n, len(ch)),
            is_public_data=True,
            client=eval_http_client,
        )
        cap["final_chunks"].extend(out.chunks)
        cap["rerank_lat"].append(out.latency_ms)
        cap["rerank_cost"].append(float(out.metadata.get("spend_usd", 0.0)))
        return out

    async def _spy_rewrite(q_txt: str, sqs: list[Any]) -> list[Any]:
        rewrite_model = settings.JUDGE_CHAT_MODEL or settings.OPENAI_CHAT_MODEL
        return await focus_subqueries(
            q_txt,
            sqs,
            is_public_data=True,
            on_usage=lambda u: _record_tok_usage(u, rewrite_model),
            http_client=eval_http_client,
        )

    async def _graph_tokens(
        _attempt: int, rewritten_q: str, chunks: list[Any]
    ) -> AsyncIterator[str]:
        _check_call_budget(chunks)
        buf: list[str] = []
        try:
            async for tok in stream_grounded_tokens(
                rewritten_q,
                chunks,
                model=model,
                prompt_version=prompt_version,
                is_tagged_prompt=False,
                on_usage=lambda u: _record_tok_usage(u, chat_model_name),
                http_client=eval_http_client,
            ):
                buf.append(tok)
                yield tok
        finally:
            cap["raw_generations"].append("".join(buf))

    async def _graph_claim_verifier(sent: str, passages: list[str]) -> Any:
        _check_call_budget()
        res = await verify_claim_support(
            sent,
            passages,
            is_public_data=True,
            on_usage=lambda u: _record_tok_usage(u, settings.OPENAI_CHAT_MODEL),
            http_client=eval_http_client,
        )
        cap["claim_verifier_outputs"].append(
            {
                "sentence": sent,
                "passage_count": len(passages),
                "supported": bool(res.supported),
                "reason": res.reason,
                "claim_check_ms": float(res.claim_check_ms),
            }
        )
        if not res.supported:
            cap["validation_trace"].append(
                {
                    "gate": "claim_verifier",
                    "sentence": sent,
                    "reason": res.reason,
                    "claim_check_ms": res.claim_check_ms,
                }
            )
        return res

    hooks = {
        "retriever": _spy_retriever,
        "reranker": _spy_rerank,
        "subquery_rewriter": _spy_rewrite,
        "token_stream_factory": _graph_tokens,
        "claim_verifier": _graph_claim_verifier,
    }
    return cap, hooks


async def _evaluate_graph_question(
    *,
    q: dict[str, Any],
    scope: AccessScope,
    session: Any,
    ingested_filings: set[str],
    required_filings: list[str],
    gold_pages_per_filing: dict[str, list[int]],
    mode: str,
    model: str | None,
    prompt_version: str | None,
    cache_service: AnswerCacheService | None,
    bypass_cache: bool,
    run_judge: bool,
    spend_tracker: SpendTracker | None,
    rerank_top_n: int,
) -> QuestionEvalResult:
    """Evaluate one question through the full LangGraph chat runner and spy hooks."""
    qid = q["id"]
    question_text = q["question"]
    evidence = q.get("evidence", [])

    # Share one client and per-question query-vector cache across subqueries and judge calls.
    eval_http_client = httpx.AsyncClient()
    try:
        try:
            raw_embedder = GuardedOpenAIEmbeddings(http_client=eval_http_client)
        except TypeError:
            raw_embedder = GuardedOpenAIEmbeddings()
        embedder: Any = (
            _RequestCachedEmbedder(raw_embedder)
            if hasattr(raw_embedder, "embed_query")
            else raw_embedder
        )
        cap, hooks = _make_graph_eval_hooks(
            question_text=question_text,
            session=session,
            embedder=embedder,
            model=model,
            prompt_version=prompt_version,
            rerank_top_n=rerank_top_n,
            spend_tracker=spend_tracker,
            eval_http_client=eval_http_client,
        )
        t0 = time.perf_counter()
        events: list[Any] = []
        graph_error: str | None = None
        try:
            async for ev in run_chat_graph(
                question_text,
                scope=scope,
                retriever=hooks["retriever"],
                token_stream_factory=hooks["token_stream_factory"],
                claim_verifier=hooks["claim_verifier"],
                reranker=hooks["reranker"],
                subquery_rewriter=hooks["subquery_rewriter"],
                table_expander=lambda ch, sc: expand_table_parts(session, ch, scope=sc),
                cache_service=cache_service,
                cache_embedder=embedder if cache_service is not None else None,
                cache_session=session,
                history=q.get("turns"),
                bypass_cache=bypass_cache,
                on_validation_trace=lambda info: cap["validation_trace"].append(
                    {"gate": "stream_validator", **info}
                ),
                on_final_chunks=lambda final_chs: cap["final_chunks"].__setitem__(
                    slice(None), list(final_chs)
                ),
                record_trace=False,
                http_client=eval_http_client,
            ):
                events.append(ev)
        except SpendLimitExceededError:
            raise
        except Exception as exc:  # noqa: BLE001
            graph_error = str(exc)
        latency_s = time.perf_counter() - t0

        eval_chunks = cap["final_chunks"] if cap["final_chunks"] else cap["pre_chunks"]
        sim_scores, top1_score, top5_score = _summarize_similarity_scores(eval_chunks)
        wrong_fiscal_year = check_wrong_fiscal_year_retrieved(
            eval_chunks, extract_expected_fiscal_years(evidence)
        )
        status, recalls = compute_recall_at_k(
            retrieved_chunks=eval_chunks,
            gold_evidence=evidence,
            ingested_filings=ingested_filings,
            k_values=(1, 3, 5),
        )
        sentence_evs, answer, citations, withheld, is_idk, finish_reason = (
            _collect_graph_stream_outcome(events, graph_error)
        )
        (
            num_res,
            numeric_grounding,
            unverified_numbers,
            unit_check_valid,
            unscaled_table_numbers,
            gf_present,
            missing_gf,
            correctness,
        ) = _score_answer_grounding(
            answer,
            eval_chunks,
            q.get("answer_facts", []),
            has_sentences=bool(sentence_evs),
            withheld=withheld,
            require_chunks_for_numbers=False,
            require_tables_for_units=False,
        )
        (
            numeric_exactness,
            faithfulness,
            judge_supported,
            judge_reason,
            judge_quoted_evidence,
            judge_relevancy,
        ) = await _compute_graph_judge_metrics(
            qid=qid,
            question_text=question_text,
            answer=answer,
            status=status,
            mode=mode,
            withheld=withheld,
            numeric_grounding=numeric_grounding,
            num_res=num_res,
            run_judge=run_judge,
            eval_chunks=eval_chunks,
            model=model,
            spend_tracker=spend_tracker,
            usage_totals=cap["usage"],
            http_client=eval_http_client,
        )
    finally:
        await eval_http_client.aclose()

    serialized_replay = [_serialize_chunk_for_replay(c) for c in eval_chunks]
    return QuestionEvalResult(
        question_id=qid,
        split=q.get("split", "dev"),
        question_type=q.get("type", "number_lookup"),
        risk=q.get("risk", "high"),
        scenario=q.get("scenario", "normal"),
        expected_behavior=q.get("expected_behavior", "answer"),
        status=status,
        required_filings=required_filings,
        retrieved_chunk_ids=[str(getattr(c, "id", "") or "") for c in eval_chunks],
        retrieved_pages=[getattr(c, "printed_page", 0) for c in eval_chunks],
        cosine_distances=[1.0 - s for s in sim_scores],
        gold_pages_per_filing=gold_pages_per_filing,
        recall_at_k=recalls,
        faithfulness=faithfulness,
        numeric_exactness=numeric_exactness,
        top1_score=top1_score,
        top5_score=top5_score,
        similarity_scores=sim_scores,
        wrong_fiscal_year_retrieved=wrong_fiscal_year,
        answer=answer,
        citations=citations,
        numeric_grounding=numeric_grounding,
        unverified_numbers=unverified_numbers,
        unit_check_valid=unit_check_valid,
        unscaled_table_numbers=unscaled_table_numbers,
        golden_facts_present=gf_present,
        missing_golden_facts=missing_gf,
        finish_reason=finish_reason,
        prompt_tokens=cap["usage"]["prompt"],
        completion_tokens=cap["usage"]["completion"],
        total_tokens=cap["usage"]["prompt"] + cap["usage"]["completion"],
        latency_s=latency_s,
        rerank_latency_ms=sum(cap["rerank_lat"]) if cap["rerank_lat"] else None,
        cost_usd=cap["usage"]["cost_usd"] + sum(cap["rerank_cost"]),
        correctness=correctness,
        is_idk=is_idk,
        withheld=withheld,
        validation_trace=cap["validation_trace"],
        judge_supported=judge_supported,
        judge_reason=judge_reason,
        judge_quoted_evidence=judge_quoted_evidence,
        judge_relevancy=judge_relevancy,
        raw_generations=cap["raw_generations"],
        claim_verifier_outputs=cap["claim_verifier_outputs"],
        replay_chunk_refs=[
            {"chunk_id": str(rc.get("id", "")), "sha256": _chunk_text_sha256(rc)}
            for rc in serialized_replay
        ],
        replay_chunks=serialized_replay,
        replay_scope={
            "user_id": str(scope.user_id),
            "role": scope.role,
            "allowed_tickers": sorted(scope.allowed_tickers),
            "is_unrestricted": bool(scope.is_unrestricted),
        },
        error=graph_error,
    )


async def _retrieve_direct_chunks(
    session: Any,
    *,
    question: str,
    scope: AccessScope,
    query_vector: list[float] | None,
    retrieval_method: str,
    embedder: Any,
) -> tuple[Any, float | None, float]:
    """Run vector, hybrid, or vector+rerank retrieval for direct evaluation."""
    if retrieval_method == "hybrid":
        chunks = await hybrid_search_chunks(
            session=session,
            query=question,
            scope=scope,
            limit=5,
            is_public_data=True,
            query_embedding=query_vector,
            embedding_client=embedder,  # type: ignore[arg-type]
        )
        return chunks, None, 0.0
    if retrieval_method == "rerank":
        candidate_chunks = await vector_search_chunks(
            session=session,
            query=question,
            scope=scope,
            limit=20,
            is_public_data=True,
            query_embedding=query_vector,
            embedding_client=embedder,  # type: ignore[arg-type]
        )
        chunks, rerank_latency_ms, rerank_meta = await rerank_chunks(
            query=question,
            chunks=list(candidate_chunks),
            scope=scope,
            top_n=5,
            is_public_data=True,
        )
        return chunks, rerank_latency_ms, float(rerank_meta.get("spend_usd", 0.0))

    chunks = await vector_search_chunks(
        session=session,
        query=question,
        scope=scope,
        limit=5,
        is_public_data=True,
        query_embedding=query_vector,
        embedding_client=embedder,  # type: ignore[arg-type]
    )
    return chunks, None, 0.0


def _compute_cosine_distances(chunks: Sequence[Any]) -> list[float]:
    """Compute cosine distances from chunk distance or similarity attributes."""
    distances: list[float] = []
    for c in chunks:
        d_val = getattr(c, "distance", None)
        if d_val is not None:
            distances.append(float(d_val))
        else:
            s_val = getattr(c, "similarity_score", None)
            distances.append(float(1.0 - s_val) if s_val is not None else 0.0)
    return distances


async def _generate_direct_answer(
    *,
    question_text: str,
    retrieved_chunks: Any,
    facts: list[dict[str, Any]],
    model: str | None,
    prompt_version: str | None,
    latency_s: float,
    cost_usd: float,
) -> dict[str, Any]:
    """Generate and deterministically score a direct non-graph answer."""
    out: dict[str, Any] = {
        "answer": "",
        "citations": [],
        "numeric_grounding": None,
        "unverified_numbers": [],
        "unit_check_valid": None,
        "unscaled_table_numbers": [],
        "golden_facts_present": None,
        "missing_golden_facts": [],
        "finish_reason": None,
        "prompt_tokens": 0,
        "completion_tokens": 0,
        "total_tokens": 0,
        "latency_s": latency_s,
        "cost_usd": cost_usd,
        "correctness": None,
        "faithfulness": None,
        "numeric_exactness": None,
    }
    try:
        target_model = model or settings.OPENAI_CHAT_MODEL
        t0 = time.perf_counter()
        gen_res = await generate_grounded_answer(
            question=question_text,
            chunks=retrieved_chunks,
            model=target_model,
            prompt_version=prompt_version,
        )
        out["latency_s"] = time.perf_counter() - t0
        out["answer"] = gen_res.answer
        out["citations"] = gen_res.citations
        out["numeric_grounding"] = gen_res.number_check.is_verified
        out["unverified_numbers"] = gen_res.number_check.unverified_numbers
        out["unit_check_valid"] = gen_res.table_unit_check.is_valid
        out["unscaled_table_numbers"] = gen_res.table_unit_check.unscaled_table_numbers
        out["finish_reason"] = gen_res.finish_reason

        usage = gen_res.usage or {}
        prompt_tokens = usage.get("prompt_tokens", 0)
        completion_tokens = usage.get("completion_tokens", 0)
        out["prompt_tokens"] = prompt_tokens
        out["completion_tokens"] = completion_tokens
        out["total_tokens"] = usage.get("total_tokens", prompt_tokens + completion_tokens)
        # Pinned to mini rates for zero behavior change vs prior literal pricing.
        out["cost_usd"] = SpendTracker.cost_for_tokens(
            "gpt-5.4-mini", prompt_tokens, completion_tokens
        )

        gf_present, missing_gf = check_golden_facts_present(gen_res.answer, facts)
        out["golden_facts_present"] = gf_present
        out["missing_golden_facts"] = missing_gf
        if gf_present is not None:
            out["correctness"] = 1.0 if gf_present else 0.0

        out["faithfulness"] = compute_faithfulness_from_numbers(
            gen_res.number_check.answer_numbers,
            gen_res.number_check.grounded_numbers,
            gen_res.number_check.unverified_numbers,
        )
        out["numeric_exactness"] = 1.0 if gen_res.number_check.is_verified else 0.0
    except Exception as e:  # noqa: BLE001
        out.update(
            answer=f"Error during generation: {e}",
            numeric_grounding=False,
            unit_check_valid=False,
            finish_reason="error",
            faithfulness=0.0,
            numeric_exactness=0.0,
            correctness=0.0,
        )
    return out


async def _evaluate_direct_question(
    *,
    q: dict[str, Any],
    scope: AccessScope,
    session: Any,
    ingested_filings: set[str],
    required_filings: list[str],
    gold_pages_per_filing: dict[str, list[int]],
    mode: str,
    model: str | None,
    query_vector: list[float] | None,
    retrieval_method: str,
    prompt_version: str | None,
    cache_service: AnswerCacheService | None,
    bypass_cache: bool,
) -> QuestionEvalResult:
    """Evaluate one question using direct vector/hybrid/rerank retrieval and single-turn generation."""
    qid = q["id"]
    question_text = q["question"]
    evidence = q.get("evidence", [])

    if cache_service is not None:
        analyzed = analyze_question(question_text, scope=scope)
        await cache_service.lookup(
            scope=scope,
            analyzed=analyzed,
            query_embedding=query_vector,
            bypass_cache=bypass_cache,
            session=session,
        )

    embedder = GuardedOpenAIEmbeddings() if query_vector is None else None
    try:
        retrieved_chunks, rerank_latency_ms, rerank_cost_usd = await _retrieve_direct_chunks(
            session,
            question=question_text,
            scope=scope,
            query_vector=query_vector,
            retrieval_method=retrieval_method,
            embedder=embedder,
        )
    except Exception as e:  # noqa: BLE001
        return QuestionEvalResult(
            question_id=qid,
            split=q.get("split", "dev"),
            question_type=q.get("type", "number_lookup"),
            risk=q.get("risk", "high"),
            scenario=q.get("scenario", "normal"),
            expected_behavior=q.get("expected_behavior", "answer"),
            status="error",
            required_filings=required_filings,
            error=f"Retrieval error: {e}",
        )

    sim_scores, top1_score, top5_score = _summarize_similarity_scores(retrieved_chunks)
    wrong_fiscal_year = check_wrong_fiscal_year_retrieved(
        retrieved_chunks, extract_expected_fiscal_years(evidence)
    )
    status, recalls = compute_recall_at_k(
        retrieved_chunks=retrieved_chunks,
        gold_evidence=evidence,
        ingested_filings=ingested_filings,
        k_values=(1, 3, 5),
    )

    is_ret_rerank = mode == "retrieval" and retrieval_method == "rerank"
    init_latency = (rerank_latency_ms or 0.0) / 1000.0 if is_ret_rerank else 0.0
    init_cost = rerank_cost_usd if is_ret_rerank else 0.0
    gen = (
        await _generate_direct_answer(
            question_text=question_text,
            retrieved_chunks=retrieved_chunks,
            facts=q.get("answer_facts", []),
            model=model,
            prompt_version=prompt_version,
            latency_s=init_latency,
            cost_usd=init_cost,
        )
        if mode == "full" and retrieved_chunks and status == "evaluable"
        else {
            "answer": "",
            "citations": [],
            "numeric_grounding": None,
            "unverified_numbers": [],
            "unit_check_valid": None,
            "unscaled_table_numbers": [],
            "golden_facts_present": None,
            "missing_golden_facts": [],
            "finish_reason": None,
            "prompt_tokens": 0,
            "completion_tokens": 0,
            "total_tokens": 0,
            "latency_s": init_latency,
            "cost_usd": init_cost,
            "correctness": None,
            "faithfulness": None,
            "numeric_exactness": None,
        }
    )

    return QuestionEvalResult(
        question_id=qid,
        split=q.get("split", "dev"),
        question_type=q.get("type", "number_lookup"),
        risk=q.get("risk", "high"),
        scenario=q.get("scenario", "normal"),
        expected_behavior=q.get("expected_behavior", "answer"),
        status=status,
        required_filings=required_filings,
        retrieved_chunk_ids=[str(getattr(c, "id", "") or "") for c in retrieved_chunks],
        retrieved_pages=[getattr(c, "printed_page", 0) for c in retrieved_chunks],
        cosine_distances=_compute_cosine_distances(retrieved_chunks),
        gold_pages_per_filing=gold_pages_per_filing,
        recall_at_k=recalls,
        top1_score=top1_score,
        top5_score=top5_score,
        similarity_scores=sim_scores,
        wrong_fiscal_year_retrieved=wrong_fiscal_year,
        rerank_latency_ms=rerank_latency_ms,
        **gen,
    )


async def evaluate_question(
    q: dict[str, Any],
    session: Any,
    ingested_filings: set[str],
    mode: str = "retrieval",
    model: str | None = None,
    query_vector: list[float] | None = None,
    retrieval_method: str = "vector",
    prompt_version: str | None = None,
    cache_service: AnswerCacheService | None = None,
    bypass_cache: bool = True,
    identities: dict[str, Any] | None = None,
    run_judge: bool = False,
    spend_tracker: SpendTracker | None = None,
    rerank_top_n: int = 10,
) -> QuestionEvalResult:
    """Evaluate one question from the golden set."""
    evidence = q.get("evidence", [])
    required_filings = [ev.get("filing", "") for ev in evidence if ev.get("filing")]
    gold_pages_per_filing = _extract_gold_pages_per_filing(evidence)
    scope = _build_eval_scope(q, identities, evidence)

    if retrieval_method == "graph":
        return await _evaluate_graph_question(
            q=q,
            scope=scope,
            session=session,
            ingested_filings=ingested_filings,
            required_filings=required_filings,
            gold_pages_per_filing=gold_pages_per_filing,
            mode=mode,
            model=model,
            prompt_version=prompt_version,
            cache_service=cache_service,
            bypass_cache=bypass_cache,
            run_judge=run_judge,
            spend_tracker=spend_tracker,
            rerank_top_n=rerank_top_n,
        )

    return await _evaluate_direct_question(
        q=q,
        scope=scope,
        session=session,
        ingested_filings=ingested_filings,
        required_filings=required_filings,
        gold_pages_per_filing=gold_pages_per_filing,
        mode=mode,
        model=model,
        query_vector=query_vector,
        retrieval_method=retrieval_method,
        prompt_version=prompt_version,
        cache_service=cache_service,
        bypass_cache=bypass_cache,
    )


def _print_dev_retrieval_table(
    results: Sequence[QuestionEvalResult], *, include_heldout_detail: bool
) -> None:
    print(
        f"{'ID':<5} {'Type':<14} {'Status':<16} {'R@1':<5} {'R@3':<5} {'R@5':<5} {'Sim(top1,top5)':<16} {'WrongFY':<8} {'Retrieved (k=5)':<18} {'Gold Pages'}"
    )
    print("-" * 115)

    for r in results:
        if r.split == "heldout" and not include_heldout_detail:
            continue
        if r.recall_at_k is not None:
            r1 = f"{r.recall_at_k.get(1, 0.0):.1f}"
            r3 = f"{r.recall_at_k.get(3, 0.0):.1f}"
            r5 = f"{r.recall_at_k.get(5, 0.0):.1f}"
        else:
            r1 = r3 = r5 = "n/a"

        if r.top1_score is not None and r.top5_score is not None:
            sim_str = f"{r.top1_score:.3f}/{r.top5_score:.3f}"
        elif r.top1_score is not None:
            sim_str = f"{r.top1_score:.3f}/n/a"
        else:
            sim_str = "n/a"

        wrong_fy_str = "YES (!)" if r.wrong_fiscal_year_retrieved else "no"
        retr_str = str(r.retrieved_pages[:5])
        gold_str = str(r.gold_pages_per_filing) if r.gold_pages_per_filing else "None"
        print(
            f"{r.question_id:<5} {r.question_type:<14} {r.status:<16} {r1:<5} {r3:<5} {r5:<5} {sim_str:<16} {wrong_fy_str:<8} {retr_str:<18} {gold_str}"
        )


def _print_split_summary_block(
    split_name: str,
    s: Any,
    results: Sequence[QuestionEvalResult],
    *,
    mode: str,
    retrieval_method: str,
) -> None:
    print(f"\n--- SPLIT: {split_name.upper()} ({s.total_questions} total questions) ---")
    if split_name == "heldout":
        print("  [!] HELD-OUT SPLIT: Blind evaluation only.")
        print(
            "      Per-question rows are withheld from the report to prevent tuning contamination."
        )
        print("      Never tune prompt instructions or models against held-out errors.")

    print(f"  Evaluable Questions:       {s.evaluable_questions} of {s.total_questions}")
    print(f"  Not Ingested (excluded):   {s.not_ingested_questions}")
    print(
        f"  Refusal / Coverage / N/A:  {s.refusal_coverage_questions} (not measured in retrieval mode)"
    )
    print(f"  Wrong FY Retrieved:        {s.wrong_fiscal_year_count} questions")

    if s.evaluable_questions >= 10:
        print(f"  Recall@1 (evaluable):      {s.recall_at_1 * 100:.1f}%")
        print(f"  Recall@3 (evaluable):      {s.recall_at_3 * 100:.1f}%")
        print(f"  Recall@5 (evaluable):      {s.recall_at_5 * 100:.1f}%")
    elif s.evaluable_questions > 0:
        r1_hits = round(s.recall_at_1 * s.evaluable_questions)
        r3_hits = round(s.recall_at_3 * s.evaluable_questions)
        r5_hits = round(s.recall_at_5 * s.evaluable_questions)
        print(
            f"  Recall@1 (evaluable):      {r1_hits} of {s.evaluable_questions} (percentage suppressed: evaluable n < 10)"
        )
        print(
            f"  Recall@3 (evaluable):      {r3_hits} of {s.evaluable_questions} (percentage suppressed: evaluable n < 10)"
        )
        print(
            f"  Recall@5 (evaluable):      {r5_hits} of {s.evaluable_questions} (percentage suppressed: evaluable n < 10)"
        )
    else:
        print(
            "  Recall@1..5:               n/a (no evaluable ingested questions in this split)"
        )

    faith_str = (
        f"{s.mean_faithfulness:.3f}"
        if s.mean_faithfulness is not None
        else "n/a (retrieval mode only)"
    )
    num_exact_str = (
        f"{s.numeric_exactness_rate * 100:.1f}%"
        if s.numeric_exactness_rate is not None
        else "n/a (retrieval mode only)"
    )
    corr_str = (
        f"{s.mean_correctness * 100:.1f}% ({s.golden_facts_pass_count} of {s.golden_facts_eval_count})"
        if s.mean_correctness is not None
        else "n/a"
    )
    print(f"  Mean Faithfulness:         {faith_str}")
    print(f"  Numeric Exactness Rate:    {num_exact_str}")
    print(f"  Correctness (Facts):       {corr_str}")
    if s.evaluable_questions > 0 and mode == "full":
        print(
            f"  Numeric Grounding Pass:    {s.numeric_grounding_pass_count} of {s.evaluable_questions}"
        )
        print(
            f"  Unit Check Pass:           {s.unit_check_pass_count} of {s.evaluable_questions}"
        )
        print(
            f"  Total Tokens:              prompt={s.total_prompt_tokens}, completion={s.total_completion_tokens}"
        )
        print(f"  Total Cost:                ${s.total_cost_usd:.6f}")
    elif s.evaluable_questions > 0 and retrieval_method == "rerank":
        latencies = [
            r.rerank_latency_ms
            for r in results
            if r.split == split_name and r.status == "evaluable" and r.rerank_latency_ms is not None
        ]
        total_rerank_cost = sum(r.cost_usd for r in results if r.split == split_name)
        if latencies:
            avg_l = sum(latencies) / len(latencies)
            min_l = min(latencies)
            max_l = max(latencies)
            sorted_l = sorted(latencies)
            p95_idx = min(int(0.95 * len(sorted_l)), len(sorted_l) - 1)
            p95_l = sorted_l[p95_idx]
            print(
                f"  Re-rank Latency (ms):      avg={avg_l:.1f}ms | min={min_l:.1f}ms | max={max_l:.1f}ms | p95={p95_l:.1f}ms"
            )
        print(f"  Total Re-rank Cost:        ${total_rerank_cost:.6f}")

    if s.by_type:
        print("  Evaluable Breakdown by Question Type:")
        for t_name, t_metrics in s.by_type.items():
            m_len = int(t_metrics["evaluable_count"])
            r5_val = t_metrics["recall_at_5"]
            if r5_val is not None:
                if m_len >= 10:
                    r5_str = f"{r5_val * 100:.1f}%"
                else:
                    hits = round(r5_val * m_len)
                    r5_str = f"{hits} of {m_len} (% suppressed: n < 10)"
            else:
                r5_str = "n/a"
            print(f"    - {t_name:<16} (evaluable n={m_len}): Recall@5 = {r5_str}")


def _print_full_generation_details(
    results: Sequence[QuestionEvalResult], *, include_heldout_detail: bool
) -> None:
    print("\n" + "=" * 115)
    print("GENERATION & GROUNDING PER-QUESTION REPORT (Dev evaluable questions)")
    print("=" * 115)
    evaluable_gens = [
        r
        for r in results
        if r.status == "evaluable" and (r.split == "dev" or include_heldout_detail)
    ]
    for r in evaluable_gens:
        print(f"\n--- [{r.question_id}] ({r.question_type}) ---")
        print(f"  Answer:        {r.answer}")
        print(f"  Citations:     {r.citations}")
        ground_str = (
            "PASS"
            if r.numeric_grounding
            else f"FAIL (unverified numbers: {r.unverified_numbers})"
        )
        print(f"  Num Grounding: {ground_str}")
        unit_str = (
            "PASS"
            if r.unit_check_valid
            else f"FAIL (unscaled table numbers: {r.unscaled_table_numbers})"
        )
        print(f"  Unit Check:    {unit_str}")
        if r.golden_facts_present is True:
            gf_str = "PASS"
        elif r.golden_facts_present is False:
            missing_vals = [f.get("value") for f in r.missing_golden_facts]
            gf_str = f"FAIL (missing facts: {missing_vals})"
        else:
            gf_str = "n/a (no golden facts defined)"
        print(f"  Golden Facts:  {gf_str}")
        faith_val = f"{r.faithfulness:.3f}" if r.faithfulness is not None else "n/a"
        corr_val = f"{r.correctness:.1f}" if r.correctness is not None else "n/a"
        print(f"  Faithfulness:  {faith_val} | Correctness: {corr_val}")
        print(f"  Finish Reason: {r.finish_reason}")
        print(
            f"  Tokens:        prompt={r.prompt_tokens}, completion={r.completion_tokens}, total={r.total_tokens}"
        )
        print(f"  Latency:       {r.latency_s:.2f} s | Cost: ${r.cost_usd:.6f}")


def print_evaluation_report(
    summaries: dict[str, Any],
    results: list[QuestionEvalResult],
    mode: str,
    retrieval_method: str = "vector",
    include_heldout_detail: bool = False,
) -> None:
    """Print clean evaluation report strictly separating dev and held-out."""
    print("\n" + "=" * 115)
    print(f"FOOTNOTE EVALUATION RUNNER (M0.9) — Mode: {mode.upper()}")
    print("=" * 115)

    _print_dev_retrieval_table(results, include_heldout_detail=include_heldout_detail)

    print("\n" + "=" * 115)
    print("SPLIT SUMMARIES")
    print("=" * 115)
    for split_name in ["dev", "heldout"]:
        s = summaries.get(split_name)
        if s:
            _print_split_summary_block(
                split_name, s, results, mode=mode, retrieval_method=retrieval_method
            )

    if mode == "full":
        _print_full_generation_details(results, include_heldout_detail=include_heldout_detail)

    print("\n" + "=" * 115)


def _serialize_split_summary(v: Any) -> dict[str, Any]:
    return {
        "total_questions": v.total_questions,
        "evaluable_questions": v.evaluable_questions,
        "not_ingested_questions": v.not_ingested_questions,
        "refusal_coverage_questions": v.refusal_coverage_questions,
        "wrong_fiscal_year_count": v.wrong_fiscal_year_count,
        "recall_at_1": v.recall_at_1,
        "recall_at_3": v.recall_at_3,
        "recall_at_5": v.recall_at_5,
        "mean_faithfulness": v.mean_faithfulness,
        "numeric_exactness_rate": v.numeric_exactness_rate,
        "mean_correctness": v.mean_correctness,
        "golden_facts_pass_count": v.golden_facts_pass_count,
        "golden_facts_eval_count": v.golden_facts_eval_count,
        "numeric_grounding_pass_count": v.numeric_grounding_pass_count,
        "unit_check_pass_count": v.unit_check_pass_count,
        "total_prompt_tokens": v.total_prompt_tokens,
        "total_completion_tokens": v.total_completion_tokens,
        "total_cost_usd": v.total_cost_usd,
    }


def _serialize_question_result(r: QuestionEvalResult) -> dict[str, Any]:
    return {
        "id": r.question_id,
        "split": r.split,
        "type": r.question_type,
        "status": r.status,
        "required_filings": r.required_filings,
        "gold_pages": r.gold_pages_per_filing,
        "retrieved_chunk_ids": r.retrieved_chunk_ids,
        "retrieved_pages": r.retrieved_pages,
        "cosine_distances": r.cosine_distances,
        "top1_score": r.top1_score,
        "top5_score": r.top5_score,
        "similarity_scores": r.similarity_scores,
        "wrong_fiscal_year_retrieved": r.wrong_fiscal_year_retrieved,
        "recall_at_k": r.recall_at_k,
        "faithfulness": r.faithfulness,
        "numeric_exactness": r.numeric_exactness,
        "answer": r.answer,
        "citations": r.citations,
        "numeric_grounding": r.numeric_grounding,
        "unverified_numbers": r.unverified_numbers,
        "unit_check_valid": r.unit_check_valid,
        "unscaled_table_numbers": r.unscaled_table_numbers,
        "golden_facts_present": r.golden_facts_present,
        "missing_golden_facts": r.missing_golden_facts,
        "finish_reason": r.finish_reason,
        "prompt_tokens": r.prompt_tokens,
        "completion_tokens": r.completion_tokens,
        "total_tokens": r.total_tokens,
        "latency_s": r.latency_s,
        "rerank_latency_ms": r.rerank_latency_ms,
        "cost_usd": r.cost_usd,
        "correctness": r.correctness,
        "is_idk": r.is_idk,
        "withheld": r.withheld,
        "validation_trace": r.validation_trace,
        "judge_supported": r.judge_supported,
        "judge_reason": r.judge_reason,
        "judge_quoted_evidence": r.judge_quoted_evidence,
        "judge_relevancy": r.judge_relevancy,
        "raw_generations": r.raw_generations,
        "claim_verifier_outputs": r.claim_verifier_outputs,
        "replay_chunk_refs": r.replay_chunk_refs,
        "replay_scope": r.replay_scope,
    }


def save_run_results(
    results: list[QuestionEvalResult],
    summaries: dict[str, Any],
    split: str,
    mode: str,
    model: str,
    retrieval_method: str = "vector",
    results_dir: Path | None = None,
    file_suffix: str = "",
) -> Path:
    """Save execution run results to backend/evals/results/<timestamp>_<commit>.json."""
    if results_dir is None:
        results_dir = Path(__file__).parent / "results"
    results_dir.mkdir(parents=True, exist_ok=True)

    timestamp = datetime.datetime.now(datetime.UTC).strftime("%Y%m%d_%H%M%S")
    git_commit, git_dirty = get_git_info()
    dirty_suffix = "_dirty" if git_dirty else ""
    extra_suffix = f"_{file_suffix}" if file_suffix else ""
    file_path = results_dir / f"{timestamp}_{git_commit}{dirty_suffix}{extra_suffix}.json"

    replay_payload_rel: str | None = None
    replay_payload = {r.question_id: r.replay_chunks for r in results if r.replay_chunks}
    if replay_payload:
        replay_cache_dir = results_dir / "replay_cache"
        replay_cache_dir.mkdir(parents=True, exist_ok=True)
        replay_payload_rel = f"replay_cache/{file_path.stem}_chunks.json"
        (results_dir / replay_payload_rel).write_text(
            json.dumps(replay_payload, indent=2),
            encoding="utf-8",
        )

    data = {
        "timestamp": timestamp,
        "commit": git_commit,
        "dirty": git_dirty,
        "split": split,
        "mode": mode,
        "model": model,
        "replay_payload_file": replay_payload_rel,
        "config": {
            "retrieval_method": retrieval_method,
            "rerank_model": settings.COHERE_RERANK_MODEL if retrieval_method == "rerank" else None,
            "embedding_model": settings.OPENAI_EMBEDDING_MODEL,
            "chat_model": settings.OPENAI_CHAT_MODEL,
            "fallback_model": settings.FALLBACK_CHAT_MODEL,
        },
        "summaries": {k: _serialize_split_summary(v) for k, v in summaries.items()},
        "questions": [_serialize_question_result(r) for r in results],
    }

    file_path.write_text(json.dumps(data, indent=2), encoding="utf-8")
    return file_path


def _enforce_eval_gate(summaries: dict[str, Any], target_split: str) -> None:
    """Exit non-zero if aggregate split metrics fail any M8 CI golden gate threshold."""
    summary = summaries.get(target_split)
    gate_res = evaluate_golden_gate(
        faithfulness=summary.mean_faithfulness if summary else None,
        numeric_exactness=summary.numeric_exactness_rate if summary else None,
        coverage_leaks=0,
    )
    if not gate_res.passed:
        print(f"[GATE FAILED] {'; '.join(gate_res.failures)}", file=sys.stderr)
        sys.exit(1)
    print("[GATE PASSED] All configured CI evaluation gates met.")


def _build_eval_cli_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Footnote Golden Set Evaluation Runner")
    parser.add_argument(
        "--split",
        choices=["dev", "heldout", "all"],
        default="dev",
        help="Dataset split to evaluate (default: dev)",
    )
    parser.add_argument(
        "--mode",
        choices=["retrieval", "full"],
        default="retrieval",
        help="Evaluation mode (default: retrieval)",
    )
    parser.add_argument(
        "--retrieval-method",
        choices=["vector", "hybrid", "rerank", "graph"],
        default="vector",
        help="Retrieval method (default: vector; 'graph' runs full production LangGraph pipeline)",
    )
    parser.add_argument(
        "--judge",
        action="store_true",
        help="Run calibrated LLM judge alongside production graph evaluation",
    )
    parser.add_argument(
        "--only-answerable",
        action="store_true",
        help="Evaluate only non-fault answerable questions (answer / answer_with_fiscal_year_statement)",
    )
    parser.add_argument(
        "--ids",
        type=str,
        default=None,
        help="Optional comma-separated question IDs to evaluate (e.g. G01,G03,G28)",
    )
    parser.add_argument(
        "--limit", type=int, default=None, help="Optional limit on number of questions"
    )
    parser.add_argument(
        "--dataset",
        type=str,
        default="golden_v0",
        help="Golden dataset name (golden_v0, golden_v1) or YAML path (default: golden_v0)",
    )
    parser.add_argument(
        "--prompt-version",
        type=str,
        default=None,
        help="QA prompt version override (e.g., v1, v2)",
    )
    parser.add_argument(
        "--gate",
        action="store_true",
        help="Enforce CI gate thresholds and exit non-zero if violated",
    )
    parser.add_argument(
        "--judge-validate",
        action="store_true",
        help="Validate evals/judge_planted.jsonl structure and report planted-error coverage",
    )
    parser.add_argument("--model", type=str, default=None, help="LLM model ID override")
    parser.add_argument(
        "--max-spend",
        type=float,
        default=None,
        help="Optional cumulative API spend cap in USD tracked from token usage",
    )
    parser.add_argument(
        "--max-question-spend",
        type=float,
        default=None,
        help="Optional per-question OpenAI API spend cap in USD",
    )
    parser.add_argument(
        "--use-cache",
        action="store_true",
        help="Allow answer cache hits (default: False; eval runs bypass cache per §9)",
    )
    parser.add_argument(
        "--replay",
        type=str,
        default=None,
        help="Path to a saved eval JSON; re-runs validator/abstention/calc/idk routing at $0.00",
    )
    parser.add_argument(
        "--estimate-only",
        action="store_true",
        help="Print question count, list & 1.5x spend estimates, and post-run balance without calling APIs",
    )
    parser.add_argument(
        "--balance",
        type=float,
        default=1.00,
        help="Optional spend budget in USD for pre-flight floor check (default: 1.00)",
    )
    parser.add_argument(
        "--min-balance-floor",
        type=float,
        default=0.30,
        help="Minimum OpenAI balance floor in USD that must remain after 1.5x run cost (default: 0.30)",
    )
    parser.add_argument(
        "--confirm-live",
        action="store_true",
        help="Confirm live OpenAI spend after inspecting pre-flight list & 1.5x budget estimate",
    )
    parser.add_argument(
        "--confirm-heldout",
        action="store_true",
        help="Explicit confirmation required to evaluate held-out questions",
    )
    return parser


async def _handle_replay_cli(args: argparse.Namespace) -> None:
    wanted = {item.strip() for item in args.ids.split(",") if item.strip()} if args.ids else None
    results, summaries, r_split, r_mode, r_model = await replay_eval_results(
        Path(args.replay),
        dataset=args.dataset if args.dataset != "golden_v0" else "golden_v1",
        ids=wanted,
    )
    print(f"Replayed {len(results)} question(s) from {args.replay} at $0.00.")
    print_evaluation_report(
        summaries,
        results,
        mode=r_mode,
        retrieval_method="replay",
        include_heldout_detail=False,
    )
    saved_path = save_run_results(
        results=results,
        summaries=summaries,
        split=r_split,
        mode=r_mode,
        model=r_model,
        retrieval_method="replay",
        file_suffix="replay",
    )
    print(f"Replay results saved to: {saved_path}")
    if args.gate:
        target_split = "dev" if r_split == "all" else r_split
        _enforce_eval_gate(summaries, target_split)


def _select_eval_questions(
    data: dict[str, Any], args: argparse.Namespace
) -> list[dict[str, Any]]:
    questions = data.get("questions", [])
    if args.split != "all":
        questions = [q for q in questions if q.get("split") == args.split]
    if args.only_answerable:
        questions = [
            q
            for q in questions
            if q.get("expected_behavior") in ("answer", "answer_with_fiscal_year_statement")
            and q.get("scenario") != "dependency_failure"
        ]
    if args.ids:
        wanted = {item.strip() for item in args.ids.split(",") if item.strip()}
        questions = [q for q in questions if q.get("id") in wanted]
    if args.limit:
        questions = questions[: args.limit]
    return questions


def _print_budget_preflight(
    questions: Sequence[dict[str, Any]], budget: dict[str, Any]
) -> None:
    print(
        f"[BUDGET PRE-FLIGHT] n={budget['question_count']} | "
        f"list_est=${budget['est_list_usd']:.4f} (openai_only=${budget['est_openai_only_list_usd']:.4f}, balance_left=${budget['balance_left_list_usd']:.4f}) | "
        f"est_1_5x=${budget['est_1_5x_usd']:.4f} (openai_only_1_5x=${budget['est_openai_only_1_5x_usd']:.4f}, balance_left=${budget['balance_left_1_5x_usd']:.4f}, floor=${budget['floor_usd']:.2f})"
    )
    if budget.get("per_id_costs_usd"):
        src_str = ", ".join(budget.get("cost_sources") or [])
        print(f"  Cost source: {src_str}")
        per_id_parts = [
            f"{qid}=${budget['per_id_costs_usd'][qid]:.6f}"
            for qid in [str(q["id"]) for q in questions]
            if qid in budget["per_id_costs_usd"]
        ]
        print(f"  Per-ID saved list costs: {', '.join(per_id_parts)}")


async def _execute_eval_question_loop(
    questions: Sequence[dict[str, Any]],
    args: argparse.Namespace,
    data: dict[str, Any],
    target_model: str,
    frozen_vectors: dict[str, list[float]],
) -> list[QuestionEvalResult]:
    results: list[QuestionEvalResult] = []
    spend_tracker = (
        SpendTracker(
            max_spend_usd=args.max_spend,  # type: ignore[arg-type]
            max_per_question_usd=args.max_question_spend,
        )
        if args.max_spend is not None or args.max_question_spend is not None
        else None
    )
    spend_brake_hit = False
    async with async_session_maker() as session:
        ingested_filings = await get_ingested_filing_keys(session, data.get("filings", {}))
        print(f"Currently ready filings in DB: {sorted(ingested_filings)}")

        for idx, q in enumerate(questions, 1):
            if spend_tracker is not None:
                try:
                    spend_tracker.check_before_call()
                except SpendLimitExceededError as exc:
                    print(f"\n[SPEND BRAKE] Halting evaluation: {exc}", file=sys.stderr)
                    spend_brake_hit = True
                    break
            print(f"[{idx}/{len(questions)}] Evaluating {q['id']} ({q.get('type')})...", end="\r")
            try:
                res = await evaluate_question(
                    q,
                    session=session,
                    ingested_filings=ingested_filings,
                    mode=args.mode,
                    model=args.model,
                    query_vector=frozen_vectors.get(q["id"]),
                    retrieval_method=args.retrieval_method,
                    prompt_version=args.prompt_version,
                    bypass_cache=not args.use_cache,
                    identities=data.get("identities"),
                    run_judge=args.judge,
                    spend_tracker=spend_tracker,
                )
            except SpendLimitExceededError as exc:
                print(f"\n[SPEND BRAKE] Halting mid-question on {q['id']}: {exc}", file=sys.stderr)
                spend_brake_hit = True
                break
            results.append(res)
            if (
                args.retrieval_method != "graph"
                and spend_tracker is not None
                and (res.prompt_tokens > 0 or res.completion_tokens > 0)
            ):
                try:
                    spend_tracker.record_usage(target_model, res.prompt_tokens, res.completion_tokens)
                except SpendLimitExceededError as exc:
                    print(f"\n[SPEND BRAKE] Halting evaluation: {exc}", file=sys.stderr)
                    spend_brake_hit = True
                    break
            if res.error and ("402" in res.error or "429" in res.error):
                print(f"\n[FATAL] Halting evaluation: {res.error}")
                break
            if (
                args.retrieval_method == "rerank"
                or (args.retrieval_method == "graph" and res.rerank_latency_ms is not None)
            ) and idx < len(questions):
                # Pace sequential Cohere calls by 6.2s to avoid 10 req/min rate limits
                await asyncio.sleep(6.2)
    print()
    if spend_brake_hit:
        raise SpendLimitExceededError(
            f"Evaluation halted by --max-spend={args.max_spend:.4f} cap after {len(results)} question(s)."
        )
    return results


async def main() -> None:
    args = _build_eval_cli_parser().parse_args()

    if args.replay:
        await _handle_replay_cli(args)
        return

    if args.split in ("heldout", "all") and not args.confirm_heldout:
        print("\n[ERROR] Held-out split requested without '--confirm-heldout'.", file=sys.stderr)
        print(
            "To protect statistical validity, held-out questions must not be evaluated during dev iterations.",
            file=sys.stderr,
        )
        print(
            "Pass '--confirm-heldout' if running an authorized gate verification run.",
            file=sys.stderr,
        )
        sys.exit(1)

    if args.judge_validate:
        planted_items = load_judge_planted_dataset()
        err_count = sum(1 for it in planted_items if it.planted_error)
        print(
            f"Loaded judge_planted.jsonl: {len(planted_items)} items ({err_count} planted errors)."
        )

    data = load_golden_dataset(dataset=args.dataset)
    questions = _select_eval_questions(data, args)

    print(
        f"Running evaluation on {len(questions)} questions (Dataset: {args.dataset}, Split: {args.split}, Mode: {args.mode})..."
    )
    budget = estimate_run_budget(
        len(questions),
        mode=args.mode,
        run_judge=bool(args.judge),
        retrieval_method=args.retrieval_method,
        balance_usd=args.balance,
        floor_usd=args.min_balance_floor,
        question_ids=[str(q["id"]) for q in questions],
    )
    _print_budget_preflight(questions, budget)
    if args.estimate_only:
        return
    if (args.mode == "full" or args.judge) and not args.confirm_live:
        print(
            "[BUDGET GUARD] Refusing live OpenAI run without '--confirm-live' go-ahead.",
            file=sys.stderr,
        )
        sys.exit(2)
    if (args.mode == "full" or args.judge) and not budget["within_floor_1_5x"]:
        print(
            f"[BUDGET FLOOR] Halting: 1.5x estimate leaves ${budget['balance_left_1_5x_usd']:.4f} < floor ${budget['floor_usd']:.2f}.",
            file=sys.stderr,
        )
        sys.exit(2)

    frozen_vectors = load_frozen_dev_query_vectors()
    if frozen_vectors:
        print(
            f"Loaded {len(frozen_vectors)} frozen query vectors for deterministic dev evaluation."
        )

    target_model = args.model or settings.OPENAI_CHAT_MODEL
    results = await _execute_eval_question_loop(
        questions, args, data, target_model, frozen_vectors
    )

    summaries = aggregate_metrics_by_split(results)
    print_evaluation_report(
        summaries,
        results,
        mode=args.mode,
        retrieval_method=args.retrieval_method,
        include_heldout_detail=False,
    )

    saved_path = save_run_results(
        results=results,
        summaries=summaries,
        split=args.split,
        mode=args.mode,
        model=target_model,
        retrieval_method=args.retrieval_method,
    )
    print(f"Run results saved to: {saved_path}")
    if args.mode == "full" or args.judge:
        actual_cost = sum(r.cost_usd for r in results)
        append_openai_spend_ledger(
            run_label=f"{saved_path.stem} (n={len(results)})",
            est_list_usd=float(budget["est_list_usd"]),
            est_1_5x_usd=float(budget["est_1_5x_usd"]),
            balance_entered_usd=float(args.balance),
            balance_after_usd=round(float(args.balance) - actual_cost, 6),
            status="completed",
            notes=f"actual_saved_cost_usd=${actual_cost:.6f}",
        )

    if args.gate:
        target_split = "dev" if args.split == "all" else args.split
        _enforce_eval_gate(summaries, target_split)


if __name__ == "__main__":
    asyncio.run(main())
