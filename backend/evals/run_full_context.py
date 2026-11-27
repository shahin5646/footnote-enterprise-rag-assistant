"""Full-context baseline evaluation runner (M0.11).

Status: unit-tested, not live-verified.

Evaluates golden set questions by placing the entire relevant Form 10-K filing into
the prompt context, providing an empirical ceiling comparison against RAG retrieval.
"""

from __future__ import annotations

import argparse
import asyncio
import datetime
import json
import logging
import re
import sys
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

import yaml
from langchain_core.messages import HumanMessage, SystemMessage
from sqlalchemy import select

# Ensure backend and backend/src are on sys.path
BACKEND_DIR = Path(__file__).resolve().parent.parent
SRC_DIR = BACKEND_DIR / "src"
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from app.core.config import settings
from app.core.security import assert_egress_allowed
from app.db.engine import async_session_maker
from app.db.models import Chunk, Filing
from app.graph.llm import extract_usage_counts, invoke_chat_with_retry
from app.graph.nodes.generate import load_qa_prompt
from app.grounding.citations import format_citation_from_chunk, resolve_citations
from app.grounding.numbers import verify_numbers_grounded, verify_table_number_units
from evals.metrics import compute_faithfulness_from_numbers
from evals.run import get_git_info

logger = logging.getLogger(__name__)

# Accession numbers for the baseline dev filings
FILING_ACCESSIONS: dict[str, str] = {
    "aapl_fy2021": "0000320193-21-000105",
    "aapl_fy2023": "0000320193-23-000106",
    "aapl_fy2025": "0000320193-25-000079",
    "amzn_fy2024": "0001018724-25-000004",
    "googl_fy2023": "0001652044-24-000022",
    "googl_fy2024": "0001652044-25-000014",
    "msft_fy2025": "0000950170-25-100235",
    "nvda_fy2024": "0001045810-24-000029",
    "nvda_fy2025": "0001045810-25-000023",
}

# Explicit definition of required vs optional facts on dev single-filing questions
DEV_FACT_DEFINITIONS: dict[str, dict[str, list[str]]] = {
    "G01": {"required": ["209,586", "201,183", "4%"], "optional": []},
    "G03": {"required": ["39,834", "24,631"], "optional": []},
    "G04": {"required": ["107,556"], "optional": ["90,757"]},
    "G06": {"required": ["175,033"], "optional": ["162,450"]},
    "G07": {"required": ["281,724"], "optional": ["245,122"]},
    "G09": {"required": ["115,186"], "optional": ["47,525"]},
    "G11": {"required": ["85,200"], "optional": ["9%"]},
    "G12": {"required": ["12%", "11%", "11%"], "optional": []},
    "G14": {"required": ["export controls", "China market", "Middle East", "Asia-Pacific"], "optional": []},
    "G15": {"required": ["limited suppliers", "datacenter", "capacity", "AI services"], "optional": []},
    "G28": {"required": ["383,285", "(3)%"], "optional": []},
    "G30": {"required": ["281,724"], "optional": []},
}

SINGLE_FILING_DEV_IDS: list[str] = [
    "G01", "G03", "G04", "G06", "G07", "G09",
    "G11", "G12", "G14", "G15", "G28", "G30",
]


@dataclass
class FullContextQuestionResult:
    id: str
    type: str
    question: str
    filing: str
    accession: str
    answer: str
    citations: list[str]
    finish_reason: str
    prompt_tokens: int
    completion_tokens: int
    total_tokens: int
    latency_s: float
    cost_usd: float
    numeric_grounding: bool
    unverified_numbers: list[str]
    unit_check: bool
    unscaled_numbers: list[str]
    faithfulness: float
    cached_tokens: int = 0
    prompt_tokens_details: dict[str, Any] = field(default_factory=dict)
    required_facts: list[str] = field(default_factory=list)
    matched_required: list[str] = field(default_factory=list)
    missing_required: list[str] = field(default_factory=list)
    optional_facts: list[str] = field(default_factory=list)
    matched_optional: list[str] = field(default_factory=list)
    missing_optional: list[str] = field(default_factory=list)


def build_full_context_passage_block(
    chunks: list[Any],
) -> tuple[str, dict[str, str], dict[str, str]]:
    """Assemble all filing chunks into a numbered passage block for the prompt."""
    passage_citations: dict[str, str] = {}
    passage_texts: dict[str, str] = {}
    passage_blocks: list[str] = []

    for p_idx, c in enumerate(chunks, start=1):
        tag = f"P{p_idx}"
        citation = format_citation_from_chunk(c)
        passage_citations[tag] = citation
        passage_texts[tag] = f"{c.header}\n{c.text}"

        if getattr(c, "kind", "") == "table":
            units_decl = (
                c.metadata_.get("units", "units not stated")
                if getattr(c, "metadata_", None)
                else "units not stated"
            )
            passage_blocks.append(
                f"[{tag}] (Source: {citation}) [Table Units: {units_decl}]\n{c.header}\n\n{c.text}"
            )
        else:
            passage_blocks.append(f"[{tag}] (Source: {citation})\n{c.header}\n\n{c.text}")

    combined_passages = "\n\n".join(passage_blocks)
    return combined_passages, passage_citations, passage_texts


def match_facts(
    facts: list[str],
    text: str,
) -> tuple[list[str], list[str]]:
    """Check presence of facts in generated text, handling commas, percent signs, and parens."""
    norm_text = text.replace("−", "-").replace("–", "-")
    clean_text = norm_text.replace(",", "").replace("%", "")

    matched: list[str] = []
    missing: list[str] = []

    for f in facts:
        f_norm = f.replace(",", "").replace("%", "").replace("(", "").replace(")", "").strip()
        if f in text or f in norm_text or (f_norm and f_norm in clean_text):
            matched.append(f)
        else:
            missing.append(f)

    return matched, missing


def format_full_context_report(results: list[FullContextQuestionResult]) -> str:
    """Format markdown summary report over full-context results."""
    lines: list[str] = [
        "# M0.11 Full-Context Baseline Report",
        "",
        "| QID | Filing | Tokens (in/out) | Latency | Cost ($) | Req Facts | Grounding | Unit Check |",
        "| :--- | :--- | :---: | :---: | :---: | :---: | :---: | :---: |",
    ]

    for r in results:
        req_summary = f"{len(r.matched_required)}/{len(r.required_facts)}" if r.required_facts else "n/a"
        g_status = "PASS" if r.numeric_grounding else "FAIL"
        u_status = "PASS" if r.unit_check else "FAIL"
        lines.append(
            f"| **{r.id}** | `{r.filing}` | {r.prompt_tokens:,} / {r.completion_tokens} | "
            f"{r.latency_s:.2f}s | ${r.cost_usd:.5f} | {req_summary} | {g_status} | {u_status} |"
        )

    total_p = sum(r.prompt_tokens for r in results)
    total_c = sum(r.completion_tokens for r in results)
    total_cost = sum(r.cost_usd for r in results)
    total_lat = sum(r.latency_s for r in results)

    totals_str = (
        f"**Totals ({len(results)} questions):** {total_p:,} prompt tokens, "
        f"{total_c:,} completion tokens, ${total_cost:.6f} total cost, {total_lat:.2f}s total latency."
    )
    averages_str = (
        f"**Averages:** {total_p / len(results):,.1f} prompt tokens/query, "
        f"${total_cost / len(results):.5f}/query, {total_lat / len(results):.2f}s/query."
    )
    lines.extend(["", totals_str, averages_str])
    return "\n".join(lines)


def save_full_context_results(
    results: list[FullContextQuestionResult],
    results_dir: Path | None = None,
) -> Path:
    """Save full-context evaluation run results to backend/evals/results."""
    if results_dir is None:
        results_dir = Path(__file__).parent / "results"
    results_dir.mkdir(parents=True, exist_ok=True)

    timestamp = datetime.datetime.now(datetime.UTC).strftime("%Y%m%d_%H%M%S")
    git_commit, git_dirty = get_git_info()
    dirty_suffix = "_dirty" if git_dirty else ""
    file_path = results_dir / f"{timestamp}_{git_commit}{dirty_suffix}_full_context.json"

    data = {
        "timestamp": timestamp,
        "commit": git_commit,
        "dirty": git_dirty,
        "model": settings.OPENAI_CHAT_MODEL,
        "pricing": {
            "prompt_per_1m": 0.75,
            "completion_per_1m": 4.50,
        },
        "questions": [asdict(r) for r in results],
    }

    file_path.write_text(json.dumps(data, indent=2), encoding="utf-8")
    return file_path


async def fetch_filing_chunks(session: Any, accession: str) -> list[Chunk]:
    """Query DB for all chunks belonging to a filing accession, ordered by page and id."""
    stmt = (
        select(Chunk)
        .join(Filing, Chunk.filing_id == Filing.id)
        .where(Filing.accession == accession)
        .order_by(Chunk.printed_page.asc(), Chunk.id.asc())
    )
    res = await session.execute(stmt)
    return list(res.scalars().all())


async def run_full_context_benchmark(
    limit: int | None = None,
    spend_cap_usd: float = 1.00,
    question_ids: list[str] | None = None,
) -> tuple[list[FullContextQuestionResult], Path]:
    """Execute full context baseline run over golden dev questions."""
    yaml_path = BACKEND_DIR / "evals" / "datasets" / "golden_v0.yaml"
    dataset = yaml.safe_load(yaml_path.read_text(encoding="utf-8"))
    questions = [q for q in dataset["questions"] if q["id"] in SINGLE_FILING_DEV_IDS]

    if question_ids:
        questions = [q for q in questions if q["id"] in question_ids]

    if limit:
        questions = questions[:limit]

    # Pre-fetch chunks
    filings_needed = {q["evidence"][0]["filing"]: FILING_ACCESSIONS[q["evidence"][0]["filing"]] for q in questions}
    chunks_by_filing: dict[str, list[Chunk]] = {}
    async with async_session_maker() as session:
        for f_key, acc in filings_needed.items():
            chunks_by_filing[f_key] = await fetch_filing_chunks(session, acc)

    system_prompt, user_template = load_qa_prompt()
    total_spend = 0.0
    results: list[FullContextQuestionResult] = []

    for _idx, q in enumerate(questions, 1):
        qid = q["id"]
        q_text = q["question"]
        f_key = q["evidence"][0]["filing"]
        chunks = chunks_by_filing[f_key]

        combined_passages, passage_citations, passage_texts = build_full_context_passage_block(chunks)
        user_content = user_template.format(question=q_text, passages_block=combined_passages)

        assert_egress_allowed(is_public_data=True)
        t0 = time.perf_counter()
        ai_msg = await invoke_chat_with_retry(
            settings.OPENAI_CHAT_MODEL,
            [
                SystemMessage(content=system_prompt),
                HumanMessage(content=user_content),
            ],
            is_public_data=True,
            timeout=180.0,
            user_agent="Footnote-FullContext-Eval/1.0",
        )
        dt = time.perf_counter() - t0

        prompt_tokens, completion_tokens, usage = extract_usage_counts(ai_msg)
        total_tokens = int(usage.get("total_tokens", prompt_tokens + completion_tokens))
        usage_meta = getattr(ai_msg, "usage_metadata", None) or {}
        in_details = usage_meta.get("input_token_details", {}) or {}
        pt_details = dict(in_details) if isinstance(in_details, dict) else {}
        cached_tokens = int(pt_details.get("cache_read", 0) or pt_details.get("cached_tokens", 0))

        cost = (prompt_tokens / 1_000_000.0) * 0.75 + (completion_tokens / 1_000_000.0) * 4.50
        total_spend += cost

        answer = (ai_msg.content if isinstance(ai_msg.content, str) else str(ai_msg.content or "")).strip()
        resp_meta = ai_msg.response_metadata or {}
        finish_reason = str(resp_meta.get("finish_reason", "stop"))

        # Validate citations and grounding
        _, cited_citations = resolve_citations(answer, passage_citations)
        cited_tags = set(re.findall(r"\[P(\d+)\]", answer))
        cited_passage_texts = [
            passage_texts[f"P{t}"] for t in sorted(cited_tags, key=int) if f"P{t}" in passage_texts
        ]
        if not cited_passage_texts:
            cited_passage_texts = list(passage_texts.values())

        num_check = verify_numbers_grounded(answer, cited_passage_texts)
        table_passages = [c.text for c in chunks if getattr(c, "kind", "") == "table"]
        unit_check = verify_table_number_units(answer, table_passages)
        faithfulness = compute_faithfulness_from_numbers(
            num_check.answer_numbers,
            num_check.grounded_numbers,
            num_check.unverified_numbers,
        )

        # Facts matching
        split_facts = DEV_FACT_DEFINITIONS.get(qid, {"required": [], "optional": []})
        req_facts = split_facts["required"]
        opt_facts = split_facts["optional"]
        m_req, miss_req = match_facts(req_facts, answer)
        m_opt, miss_opt = match_facts(opt_facts, answer)

        q_result = FullContextQuestionResult(
            id=qid,
            type=q.get("type", "unknown"),
            question=q_text,
            filing=f_key,
            accession=FILING_ACCESSIONS[f_key],
            answer=answer,
            citations=cited_citations,
            finish_reason=finish_reason,
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
            total_tokens=total_tokens,
            latency_s=dt,
            cost_usd=cost,
            numeric_grounding=num_check.is_verified,
            unverified_numbers=num_check.unverified_numbers,
            unit_check=unit_check.is_valid,
            unscaled_numbers=unit_check.unscaled_numbers,
            faithfulness=faithfulness,
            cached_tokens=cached_tokens,
            prompt_tokens_details=pt_details,
            required_facts=req_facts,
            matched_required=m_req,
            missing_required=miss_req,
            optional_facts=opt_facts,
            matched_optional=m_opt,
            missing_optional=miss_opt,
        )
        results.append(q_result)

        if total_spend > spend_cap_usd:
            logger.warning("Spend cap exceeded ($%.4f > $%.2f). Stopping.", total_spend, spend_cap_usd)
            break

    saved_path = save_full_context_results(results)
    return results, saved_path


async def main() -> None:
    parser = argparse.ArgumentParser(description="Footnote Full-Context Baseline Runner")
    parser.add_argument("--limit", type=int, default=None, help="Limit number of questions to evaluate")
    parser.add_argument("--spend-cap", type=float, default=1.00, help="Spend cap in USD (default: 1.00)")
    parser.add_argument("--question-ids", nargs="+", default=None, help="Specific question IDs to evaluate")
    args = parser.parse_args()

    results, saved_path = await run_full_context_benchmark(
        limit=args.limit,
        spend_cap_usd=args.spend_cap,
        question_ids=args.question_ids,
    )
    report = format_full_context_report(results)
    print(report)
    print(f"\nSaved results to: {saved_path}")


if __name__ == "__main__":
    asyncio.run(main())
