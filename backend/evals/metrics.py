"""Evaluation metrics for Footnote (M0.9).

Computes retrieval Recall@k, numeric exactness, and faithfulness
with strict split isolation and explicit handling of uningested filings.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

from app.core.chunks import chunk_accession


@dataclass
class QuestionEvalResult:
    """Evaluation result for a single golden-set question."""

    question_id: str
    split: str  # 'dev' or 'heldout'
    question_type: str
    risk: str
    scenario: str
    expected_behavior: str
    status: str  # 'evaluable', 'not_ingested', 'refusal_coverage'
    required_filings: list[str] = field(default_factory=list)
    retrieved_chunk_ids: list[str] = field(default_factory=list)
    retrieved_pages: list[int] = field(default_factory=list)
    cosine_distances: list[float] = field(default_factory=list)
    gold_pages_per_filing: dict[str, list[int]] = field(default_factory=dict)
    recall_at_k: dict[int, float] | None = None
    faithfulness: float | None = None
    numeric_exactness: float | None = None
    top1_score: float | None = None
    top5_score: float | None = None
    similarity_scores: list[float] = field(default_factory=list)
    wrong_fiscal_year_retrieved: bool = False
    answer: str = ""
    citations: list[str] = field(default_factory=list)
    numeric_grounding: bool | None = None
    unverified_numbers: list[str] = field(default_factory=list)
    unit_check_valid: bool | None = None
    unscaled_table_numbers: list[str] = field(default_factory=list)
    golden_facts_present: bool | None = None
    missing_golden_facts: list[dict[str, Any]] = field(default_factory=list)
    finish_reason: str | None = None
    prompt_tokens: int = 0
    completion_tokens: int = 0
    total_tokens: int = 0
    latency_s: float = 0.0
    rerank_latency_ms: float | None = None
    cost_usd: float = 0.0
    correctness: float | None = None
    is_idk: bool = False
    withheld: bool = False
    validation_trace: list[dict[str, Any]] = field(default_factory=list)
    judge_supported: bool | None = None
    judge_reason: str | None = None
    judge_quoted_evidence: str | None = None
    judge_relevancy: float | None = None
    raw_generations: list[str] = field(default_factory=list)
    claim_verifier_outputs: list[dict[str, Any]] = field(default_factory=list)
    replay_chunk_refs: list[dict[str, str]] = field(default_factory=list)
    replay_chunks: list[dict[str, Any]] = field(default_factory=list)
    replay_scope: dict[str, Any] = field(default_factory=dict)
    error: str | None = None


@dataclass
class SplitMetricsSummary:
    """Aggregated metrics for an evaluation split."""

    split_name: str
    total_questions: int
    evaluable_questions: int
    not_ingested_questions: int
    refusal_coverage_questions: int
    recall_at_1: float | None
    recall_at_3: float | None
    recall_at_5: float | None
    mean_faithfulness: float | None
    numeric_exactness_rate: float | None
    wrong_fiscal_year_count: int = 0
    mean_correctness: float | None = None
    golden_facts_pass_count: int = 0
    golden_facts_eval_count: int = 0
    numeric_grounding_pass_count: int = 0
    unit_check_pass_count: int = 0
    total_prompt_tokens: int = 0
    total_completion_tokens: int = 0
    total_cost_usd: float = 0.0
    by_type: dict[str, dict[str, Any]] = field(default_factory=dict)


def extract_expected_fiscal_years(evidence: list[dict[str, Any]]) -> set[int]:
    """Extract expected fiscal year integers from question evidence."""
    years: set[int] = set()
    for ev in evidence:
        filing = ev.get("filing", "")
        m = re.search(r"fy(\d{4})", filing, re.IGNORECASE)
        if m:
            years.add(int(m.group(1)))
        period_end = ev.get("period_end", "")
        if period_end and len(period_end) >= 4 and period_end[:4].isdigit():
            years.add(int(period_end[:4]))
    return years


def check_wrong_fiscal_year_retrieved(
    retrieved_chunks: list[Any],
    expected_fiscal_years: set[int],
) -> bool:
    """Detect if any retrieved chunk belongs to a fiscal year outside expected years.

    Returns True if expected years are known and at least one retrieved chunk
    has a fiscal_year not present in expected_fiscal_years.
    """
    if not expected_fiscal_years or not retrieved_chunks:
        return False

    for chunk in retrieved_chunks:
        c_year = getattr(chunk, "fiscal_year", None)
        if c_year is not None and c_year not in expected_fiscal_years:
            return True
    return False


def get_chunk_accession(chunk: Any) -> str | None:
    """Extract filing accession from chunk ORM model, dict, or metadata."""
    return chunk_accession(chunk)


def build_target_pairs(ev: dict[str, Any]) -> set[tuple[str, int]]:
    """Build target (accession, page) pairs for an evidence item.

    Pairs, not separate sets:
    - Primary filing accession is paired only with its primary_page and acceptable_pages.
    - also_acceptable filings are paired strictly with THEIR OWN acceptable_pages.
    """
    pairs: set[tuple[str, int]] = set()
    primary_acc = ev.get("accession")
    if primary_acc:
        primary_page = ev.get("primary_page")
        if primary_page is not None and int(primary_page) > 0:
            pairs.add((str(primary_acc), int(primary_page)))
        for p in ev.get("acceptable_pages", []):
            if p is not None and int(p) > 0:
                pairs.add((str(primary_acc), int(p)))

    for aa in ev.get("also_acceptable", []):
        aa_acc = aa.get("accession")
        if aa_acc:
            aa_primary = aa.get("primary_page")
            if aa_primary is not None and int(aa_primary) > 0:
                pairs.add((str(aa_acc), int(aa_primary)))
            for p in aa.get("acceptable_pages", []):
                if p is not None and int(p) > 0:
                    pairs.add((str(aa_acc), int(p)))
    return pairs


def compute_recall_at_k(
    retrieved_chunks: list[Any],
    gold_evidence: list[dict[str, Any]],
    ingested_filings: set[str],
    k_values: tuple[int, ...] = (1, 3, 5),
) -> tuple[str, dict[int, float] | None]:
    """Compute Recall@k for retrieved chunks against gold evidence pages.

    Returns:
        tuple[status, recalls_or_none]
        - status: 'evaluable', 'not_ingested', or 'refusal_coverage'
        - recalls_or_none: dict[k, 1.0|0.0] if evaluable, else None.
    """
    if not gold_evidence:
        # Refusal, out-of-scope, coverage, or ungrounded questions
        return "refusal_coverage", None

    # Check whether all required filings are present in the ingested corpus
    required_filings = [ev.get("filing", "") for ev in gold_evidence if ev.get("filing")]
    if not required_filings:
        return "refusal_coverage", None

    for f in required_filings:
        if f not in ingested_filings:
            # At least one required filing is not in the database
            return "not_ingested", None

    # Question is evaluable: compute Recall@k
    # Every required evidence item must specify an accession for strict matcher verification
    for ev in gold_evidence:
        if not ev.get("accession"):
            raise ValueError(f"Evaluable question evidence item missing required accession: {ev}")

    # Multi-evidence rule: every evidence item in gold_evidence must be satisfied
    # by at least one chunk in top_k that matches ticker AND (accession, page) pair.
    recalls: dict[int, float] = {}
    for k in k_values:
        top_k = retrieved_chunks[:k]
        all_ev_satisfied = True

        for ev in gold_evidence:
            ticker = ev.get("ticker", "").upper()
            target_pairs = build_target_pairs(ev)

            # Check if at least one chunk in top_k matches this evidence item (ticker + (accession, page) pair)
            ev_hit = False
            for chunk in top_k:
                chunk_ticker = (
                    getattr(chunk, "company_ticker", None)
                    or (chunk.get("company_ticker") if isinstance(chunk, dict) else None)
                    or (chunk.get("ticker") if isinstance(chunk, dict) else None)
                    or ""
                ).upper()
                chunk_page = (
                    getattr(chunk, "printed_page", None)
                    if hasattr(chunk, "printed_page")
                    else (chunk.get("printed_page", 0) if isinstance(chunk, dict) else 0)
                )
                chunk_acc = get_chunk_accession(chunk)

                ticker_match = chunk_ticker == ticker
                pair_match = bool(chunk_acc and (chunk_acc, chunk_page) in target_pairs)

                if ticker_match and pair_match:
                    ev_hit = True
                    break

            if not ev_hit:
                all_ev_satisfied = False
                break

        recalls[k] = 1.0 if all_ev_satisfied else 0.0

    return "evaluable", recalls


def compute_faithfulness_from_numbers(
    answer_numbers: list[str],
    grounded_numbers: list[str],
    _unverified_numbers: list[str],
) -> float:
    """Compute numeric faithfulness score (0.0 to 1.0).

    Answers with no numbers are scored 1.0 (faithfulness is preserved).
    Answers with numbers are scored by ratio of verified numbers to total numbers.
    """
    if not answer_numbers:
        return 1.0
    total = len(answer_numbers)
    verified = len(grounded_numbers)
    return max(0.0, min(1.0, verified / total))


def check_golden_facts_present(
    answer: str,
    answer_facts: list[dict[str, Any]],
) -> tuple[bool | None, list[dict[str, Any]]]:
    """Check whether every fact value from answer_facts is present in the generated answer.

    Returns:
        tuple[is_present, missing_facts]
        If answer_facts is empty, returns (None, []).
    """
    if not answer_facts:
        return None, []

    missing: list[dict[str, Any]] = []
    norm_answer = answer.replace("−", "-").replace("–", "-")

    for fact in answer_facts:
        val = str(fact.get("value", "")).strip()
        if not val:
            continue

        # 1. Exact string match
        if val in answer or val in norm_answer:
            continue

        # 2. Number without commas (e.g. 209586 instead of 209,586)
        val_no_commas = val.replace(",", "")
        if val_no_commas in answer or val_no_commas in norm_answer:
            continue

        # 3. Percent variations (e.g. (3)% -> -3% or "3% decrease" or "3%")
        if "%" in val:
            digits = re.sub(r"[^\d.]", "", val)
            if digits and (
                re.search(rf"\b{re.escape(digits)}\s*%", answer)
                or re.search(rf"\b{re.escape(digits)}\s*percent", answer, re.IGNORECASE)
            ):
                continue

        missing.append(fact)

    is_present = len(missing) == 0
    return is_present, missing


def check_comparison_unit_and_gap(
    answer: str,
    answer_facts: list[dict[str, Any]],
) -> tuple[bool, list[str]]:
    """Verify comparison facts include values, expected scale units, no raw tags, and no duplicate sentences."""
    issues: list[str] = []
    gf_ok, missing = check_golden_facts_present(answer, answer_facts)
    if gf_ok is False:
        issues.extend(f"missing_fact:{m.get('label')}:{m.get('value')}" for m in missing)

    required_scales: set[str] = set()
    for fact in answer_facts:
        unit = str(fact.get("unit", "")).lower()
        if "million" in unit:
            required_scales.add("million")
        elif "billion" in unit:
            required_scales.add("billion")

    if "million" in required_scales:
        if not re.search(r"\bmillions?\b", answer, re.IGNORECASE):
            issues.append("missing_unit:million")
        if "billion" not in required_scales and re.search(r"\bbillions?\b", answer, re.IGNORECASE):
            issues.append("mixed_unit:billion")

    if re.search(r"\[P?\d+\]", answer):
        issues.append("raw_citation_tag_present")

    sents = [
        " ".join(part.lower().split())
        for part in re.split(r"(?<=[.!?])\s+", answer.strip())
        if part.strip()
    ]
    if len(sents) != len(set(sents)):
        issues.append("duplicate_sentence")

    return len(issues) == 0, issues


def aggregate_metrics_by_split(
    results: list[QuestionEvalResult],
) -> dict[str, SplitMetricsSummary]:
    """Aggregate question results partitioned strictly by split (dev vs heldout)."""
    splits: dict[str, list[QuestionEvalResult]] = {"dev": [], "heldout": []}
    for r in results:
        if r.split in splits:
            splits[r.split].append(r)
        else:
            splits.setdefault(r.split, []).append(r)

    summaries: dict[str, SplitMetricsSummary] = {}
    for split_name, q_results in splits.items():
        total_n = len(q_results)
        evaluable_list = [
            r for r in q_results if r.status == "evaluable" and r.recall_at_k is not None
        ]
        not_ingested_count = sum(1 for r in q_results if r.status == "not_ingested")
        refusal_coverage_count = sum(1 for r in q_results if r.status == "refusal_coverage")

        eval_n = len(evaluable_list)
        wrong_fy_count = sum(1 for r in q_results if r.wrong_fiscal_year_retrieved)

        if eval_n > 0:
            r1 = sum(r.recall_at_k[1] for r in evaluable_list if r.recall_at_k) / eval_n
            r3 = sum(r.recall_at_k[3] for r in evaluable_list if r.recall_at_k) / eval_n
            r5 = sum(r.recall_at_k[5] for r in evaluable_list if r.recall_at_k) / eval_n
        else:
            r1 = r3 = r5 = None

        # Faithfulness and numeric exactness only over questions where an answer was generated
        gen_list = [r for r in q_results if r.faithfulness is not None]
        gen_n = len(gen_list)
        if gen_n > 0:
            faith = sum(r.faithfulness for r in gen_list if r.faithfulness is not None) / gen_n
            num_exact = (
                sum(r.numeric_exactness for r in gen_list if r.numeric_exactness is not None)
                / gen_n
            )
        else:
            faith = None
            num_exact = None

        # Correctness / golden facts
        eval_facts = [r for r in evaluable_list if r.golden_facts_present is not None]
        gf_pass = sum(1 for r in eval_facts if r.golden_facts_present is True)
        gf_eval = len(eval_facts)
        mean_correctness = (gf_pass / gf_eval) if gf_eval > 0 else None

        num_ground_pass = sum(1 for r in evaluable_list if r.numeric_grounding is True)
        unit_pass = sum(1 for r in evaluable_list if r.unit_check_valid is True)

        total_prompt_tok = sum(r.prompt_tokens for r in q_results)
        total_comp_tok = sum(r.completion_tokens for r in q_results)
        total_cost = sum(r.cost_usd for r in q_results)

        # Breakdown by question type for evaluable questions
        by_type: dict[str, dict[str, Any]] = {}
        for t in {r.question_type for r in evaluable_list}:
            subset = [r for r in evaluable_list if r.question_type == t]
            m_len = len(subset)
            by_type[t] = {
                "evaluable_count": m_len,
                "recall_at_5": sum(r.recall_at_k[5] for r in subset if r.recall_at_k) / m_len
                if m_len
                else None,
            }

        summaries[split_name] = SplitMetricsSummary(
            split_name=split_name,
            total_questions=total_n,
            evaluable_questions=eval_n,
            not_ingested_questions=not_ingested_count,
            refusal_coverage_questions=refusal_coverage_count,
            recall_at_1=r1,
            recall_at_3=r3,
            recall_at_5=r5,
            mean_faithfulness=faith,
            numeric_exactness_rate=num_exact,
            wrong_fiscal_year_count=wrong_fy_count,
            mean_correctness=mean_correctness,
            golden_facts_pass_count=gf_pass,
            golden_facts_eval_count=gf_eval,
            numeric_grounding_pass_count=num_ground_pass,
            unit_check_pass_count=unit_pass,
            total_prompt_tokens=total_prompt_tok,
            total_completion_tokens=total_comp_tok,
            total_cost_usd=total_cost,
            by_type=by_type,
        )

    return summaries
