"""B12 Offline Trajectory Evaluation for Multi-Filing Planning and Tool-Failure Resilience ($0.00).

Evaluates:
1. Planner `(ticker, fiscal_year)` precision, recall, exact-plan rate (with Wilson 95% CIs),
   and step counts across `dev` and `heldout` `multi_filing` questions in `golden_v1.yaml`.
2. Separate deterministic tool-failure fault-injection scenarios executed end-to-end
   through `run_chat_graph` (retriever errors, reranker outage, step/time/token caps).
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
import uuid
from collections.abc import AsyncIterator, Sequence
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

BACKEND_DIR = Path(__file__).resolve().parent.parent
SRC_DIR = BACKEND_DIR / "src"
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from app.api.schemas import DoneEvent, IdkEvent, NoticeEvent, SentenceEvent, StreamEvent
from app.auth.scope import AccessScope
from app.db.models import Chunk
from app.graph.graph import run_chat_graph
from app.graph.nodes.analyze import analyze_question
from app.graph.state import SubQuery
from app.retrieval.rerank import RerankOutcome
from evals.judge import wilson_interval
from evals.run import load_golden_dataset

DEFAULT_REPORT_PATH = (
    BACKEND_DIR.parent / "docs" / "evidence" / "m6_trajectory_report.log"
)


@dataclass(frozen=True)
class QuestionTrajectoryResult:
    """Planner trajectory outcome for a single `multi_filing` golden item."""

    question_id: str
    split: str
    expected_behavior: str
    actual_status: str
    gold_targets: list[str]
    predicted_targets: list[str]
    true_positives: int
    false_positives: int
    false_negatives: int
    precision: float
    recall: float
    exact_match: bool
    step_count: int
    abstain_correct: bool | None


@dataclass(frozen=True)
class SplitTrajectorySummary:
    """Aggregated trajectory metrics + Wilson 95% CIs for one split."""

    split: str
    total_questions: int
    answerable_questions: int
    abstain_questions: int
    abstain_correct: int
    abstain_ci: tuple[float, float]
    micro_precision: float
    micro_precision_ci: tuple[float, float]
    micro_recall: float
    micro_recall_ci: tuple[float, float]
    exact_plan_matches: int
    exact_plan_rate: float
    exact_plan_ci: tuple[float, float]
    mean_steps: float
    max_steps: int


@dataclass(frozen=True)
class ToolFailureCaseResult:
    """Outcome of a single end-to-end tool-failure / cap fault-injection scenario."""

    case_id: str
    description: str
    passed: bool
    emitted_event_types: list[str]
    notice_kinds: list[str]
    done_mode: str | None
    detail: str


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


def _format_target(ticker: str, fy: int | None) -> str:
    return f"{ticker.upper()}:FY{fy}" if fy is not None else f"{ticker.upper()}:ANY"


def _gold_targets_for_item(
    item: dict[str, Any],
    filings: dict[str, Any],
) -> set[tuple[str, int | None]]:
    if item.get("expected_behavior") != "answer":
        return set()
    targets: set[tuple[str, int | None]] = set()
    for ev in item.get("evidence", []):
        ticker = str(ev.get("ticker", "")).upper()
        filing_key = str(ev.get("filing", ""))
        filing_meta = filings.get(filing_key, {})
        pe = str(filing_meta.get("period_end") or ev.get("period_end") or "")
        fy = int(pe[:4]) if len(pe) >= 4 and pe[:4].isdigit() else None
        if ticker:
            targets.add((ticker, fy))
    return targets


def evaluate_multifiling_trajectories(
    dataset: str = "golden_v1",
) -> tuple[list[QuestionTrajectoryResult], dict[str, SplitTrajectorySummary]]:
    """Score planner `(ticker, fiscal_year)` precision, recall, and step counts on golden data."""
    data = load_golden_dataset(dataset=dataset)
    filings = data.get("filings", {})
    mf_questions = [q for q in data.get("questions", []) if q.get("type") == "multi_filing"]

    per_item: list[QuestionTrajectoryResult] = []
    for item in mf_questions:
        scope = _scope_for_identity(data, str(item.get("identity", "partner")))
        analyzed = analyze_question(str(item["question"]), scope=scope)
        gold_set = _gold_targets_for_item(item, filings)
        pred_set = {(sq.ticker.upper(), sq.fiscal_year) for sq in analyzed.sub_queries}

        expected_behavior = str(item.get("expected_behavior", "answer"))
        is_abstain = expected_behavior in {"dont_know_period", "refusal", "absence"} and not gold_set
        abstain_ok: bool | None = None
        if is_abstain:
            abstain_ok = analyzed.status in {"dont_know_period", "refusal", "absent"} and not pred_set

        tp = len(gold_set & pred_set)
        fp = len(pred_set - gold_set)
        fn = len(gold_set - pred_set)
        prec = 1.0 if (is_abstain and abstain_ok) else (tp / len(pred_set) if pred_set else 0.0)
        rec = 1.0 if (is_abstain and abstain_ok) else (tp / len(gold_set) if gold_set else 0.0)
        exact = (gold_set == pred_set) and (True if abstain_ok is None else abstain_ok)

        per_item.append(
            QuestionTrajectoryResult(
                question_id=str(item["id"]),
                split=str(item.get("split", "dev")),
                expected_behavior=expected_behavior,
                actual_status=analyzed.status,
                gold_targets=sorted(_format_target(t, fy) for t, fy in gold_set),
                predicted_targets=sorted(_format_target(t, fy) for t, fy in pred_set),
                true_positives=tp,
                false_positives=fp,
                false_negatives=fn,
                precision=round(prec, 4),
                recall=round(rec, 4),
                exact_match=exact,
                step_count=len(analyzed.sub_queries),
                abstain_correct=abstain_ok,
            )
        )

    summaries: dict[str, SplitTrajectorySummary] = {}
    for split_name in ("dev", "heldout", "all"):
        rows = per_item if split_name == "all" else [r for r in per_item if r.split == split_name]
        if not rows:
            continue
        ans_rows = [r for r in rows if r.abstain_correct is None]
        abs_rows = [r for r in rows if r.abstain_correct is not None]
        tp_sum = sum(r.true_positives for r in ans_rows)
        pred_sum = sum(r.true_positives + r.false_positives for r in ans_rows)
        gold_sum = sum(r.true_positives + r.false_negatives for r in ans_rows)
        exact_cnt = sum(1 for r in rows if r.exact_match)
        abs_ok = sum(1 for r in abs_rows if r.abstain_correct)
        steps = [r.step_count for r in rows]

        micro_p = tp_sum / pred_sum if pred_sum else 0.0
        micro_r = tp_sum / gold_sum if gold_sum else 0.0
        summaries[split_name] = SplitTrajectorySummary(
            split=split_name,
            total_questions=len(rows),
            answerable_questions=len(ans_rows),
            abstain_questions=len(abs_rows),
            abstain_correct=abs_ok,
            abstain_ci=wilson_interval(abs_ok, len(abs_rows)),
            micro_precision=round(micro_p, 4),
            micro_precision_ci=tuple(round(x, 4) for x in wilson_interval(tp_sum, pred_sum)),  # type: ignore[arg-type]
            micro_recall=round(micro_r, 4),
            micro_recall_ci=tuple(round(x, 4) for x in wilson_interval(tp_sum, gold_sum)),  # type: ignore[arg-type]
            exact_plan_matches=exact_cnt,
            exact_plan_rate=round(exact_cnt / len(rows), 4),
            exact_plan_ci=tuple(round(x, 4) for x in wilson_interval(exact_cnt, len(rows))),  # type: ignore[arg-type]
            mean_steps=round(sum(steps) / len(steps), 2),
            max_steps=max(steps),
        )
    return per_item, summaries


def _chunk(ticker: str, fiscal_year: int, page: int, text: str) -> Chunk:
    return Chunk(
        id=f"traj_{ticker.lower()}_{fiscal_year}_p{page}_{uuid.uuid4().hex[:6]}",
        sector="Technology",
        filing_id=uuid.uuid4(),
        company_ticker=ticker,
        fiscal_year=fiscal_year,
        printed_page=page,
        section="Item 7",
        kind="text",
        header=f"{ticker} FY{fiscal_year}",
        text=text,
        metadata_={
            "company_ticker": ticker,
            "form": "10-K",
            "fiscal_year": fiscal_year,
            "printed_page": page,
            "source_url": f"https://www.sec.gov/{ticker.lower()}_{fiscal_year}",
        },
    )


async def run_tool_failure_suite() -> list[ToolFailureCaseResult]:
    """Execute B12 fault-injection tool-failure cases against `run_chat_graph` ($0.00)."""
    partner = AccessScope(user_id=uuid.uuid4(), role="partner", allowed_tickers=frozenset())
    aapl_chunk = _chunk("AAPL", 2024, 22, "Apple total net sales were $391,035 million in FY2024.")
    msft_chunk = _chunk("MSFT", 2024, 50, "Microsoft total revenue was $245,122 million in FY2024.")

    results: list[ToolFailureCaseResult] = []

    # 1. Partial retriever exception (one sub-query raises RuntimeError, one succeeds)
    async def _ret_partial(sq: SubQuery, _sc: AccessScope) -> Sequence[Chunk]:
        if sq.ticker == "MSFT":
            raise RuntimeError("Simulated DB timeout")
        return [aapl_chunk]

    async def _tok_aapl(_a: int, _q: str, _c: list[Chunk]) -> AsyncIterator[str]:
        yield "Apple FY2024 net sales were $391,035 million [P1]."

    ev1: list[StreamEvent] = [
        ev
        async for ev in run_chat_graph(
            "Compare Apple and Microsoft total revenue in 2024.",
            scope=partner,
            retriever=_ret_partial,
            token_stream_factory=_tok_aapl,
        )
    ]
    nk1 = [ev.kind for ev in ev1 if isinstance(ev, NoticeEvent)]
    dm1 = next((ev.mode for ev in ev1 if isinstance(ev, DoneEvent)), None)
    ok1 = "missing_evidence" in nk1 and any(isinstance(ev, SentenceEvent) for ev in ev1) and dm1 is not None
    results.append(
        ToolFailureCaseResult(
            case_id="T1_retriever_partial_exception",
            description="One sub-query raises RuntimeError while partner succeeds -> emits missing_evidence notice.",
            passed=ok1,
            emitted_event_types=[ev.type for ev in ev1],
            notice_kinds=nk1,
            done_mode=dm1,
            detail="Missing MSFT target surfaced cleanly" if ok1 else "Failed to surface missing_evidence",
        )
    )

    # 2. All retrievers fail -> safe IdkEvent, zero hallucinations
    async def _ret_down(_sq: SubQuery, _sc: AccessScope) -> Sequence[Chunk]:
        raise ConnectionError("Simulated DB unreachable")

    ev2: list[StreamEvent] = [
        ev
        async for ev in run_chat_graph(
            "Compare Apple and Microsoft total revenue in 2024.",
            scope=partner,
            retriever=_ret_down,
            token_stream_factory=_tok_aapl,
        )
    ]
    dm2 = next((ev.mode for ev in ev2 if isinstance(ev, DoneEvent)), None)
    ok2 = any(isinstance(ev, IdkEvent) for ev in ev2) and not any(isinstance(ev, SentenceEvent) for ev in ev2)
    results.append(
        ToolFailureCaseResult(
            case_id="T2_all_retrievers_fail",
            description="All sub-queries raise ConnectionError -> fails closed with IdkEvent.",
            passed=ok2,
            emitted_event_types=[ev.type for ev in ev2],
            notice_kinds=[ev.kind for ev in ev2 if isinstance(ev, NoticeEvent)],
            done_mode=dm2,
            detail="Closed safely with IdkEvent" if ok2 else "Unexpected answer streamed",
        )
    )

    # 3. Reranker outage -> fallback_used=True -> degraded notice + DoneEvent(mode="fallback")
    async def _ret_ok(sq: SubQuery, _sc: AccessScope) -> Sequence[Chunk]:
        return [aapl_chunk] if sq.ticker == "AAPL" else [msft_chunk]

    async def _rerank_down(_q: str, chunks: list[Chunk], _sc: AccessScope) -> RerankOutcome:
        return RerankOutcome(chunks=chunks, fallback_used=True, latency_ms=5.0, metadata={"reason": "503"})

    ev3: list[StreamEvent] = [
        ev
        async for ev in run_chat_graph(
            "Compare Apple and Microsoft total revenue in 2024.",
            scope=partner,
            retriever=_ret_ok,
            token_stream_factory=_tok_aapl,
            reranker=_rerank_down,
        )
    ]
    nk3 = [ev.kind for ev in ev3 if isinstance(ev, NoticeEvent)]
    dm3 = next((ev.mode for ev in ev3 if isinstance(ev, DoneEvent)), None)
    ok3 = "degraded" in nk3 and dm3 == "fallback"
    results.append(
        ToolFailureCaseResult(
            case_id="T3_reranker_down_fallback",
            description="Reranker failure degrades to vector order with degraded NoticeEvent and mode=fallback.",
            passed=ok3,
            emitted_event_types=[ev.type for ev in ev3],
            notice_kinds=nk3,
            done_mode=dm3,
            detail="Degraded cleanly to fallback mode" if ok3 else f"Expected fallback, got {dm3}",
        )
    )

    # 4. Plan trimmed at max_steps -> degraded notice lists dropped targets
    ev4: list[StreamEvent] = [
        ev
        async for ev in run_chat_graph(
            "Track Apple net sales from 2021 to 2025.",
            scope=partner,
            retriever=lambda _sq, _sc: _ret_ok(SubQuery(ticker="AAPL", fiscal_year=2024, query_text=""), partner),
            token_stream_factory=_tok_aapl,
            max_steps=2,
        )
    ]
    nk4 = [ev.kind for ev in ev4 if isinstance(ev, NoticeEvent)]
    dropped_listed = any(isinstance(ev, NoticeEvent) and len(ev.missing) == 3 for ev in ev4)
    dm4 = next((ev.mode for ev in ev4 if isinstance(ev, DoneEvent)), None)
    ok4 = "degraded" in nk4 and dropped_listed
    results.append(
        ToolFailureCaseResult(
            case_id="T4_step_cap_hit",
            description="5-year plan capped at max_steps=2 -> degraded notice reports 3 dropped sub-queries.",
            passed=ok4,
            emitted_event_types=[ev.type for ev in ev4],
            notice_kinds=nk4,
            done_mode=dm4,
            detail="Reported 3 dropped targets" if ok4 else "Dropped targets not reported",
        )
    )

    # 5. Wall-clock time limit forced trip -> incomplete fallback
    ticks = iter([0.0, 0.1, 2.0, 2.5])
    ev5: list[StreamEvent] = [
        ev
        async for ev in run_chat_graph(
            "Compare Apple and Microsoft total revenue in 2024.",
            scope=partner,
            retriever=_ret_ok,
            token_stream_factory=_tok_aapl,
            max_seconds=0.5,
            time_fn=lambda: next(ticks, 3.0),
        )
    ]
    nk5 = [ev.kind for ev in ev5 if isinstance(ev, NoticeEvent)]
    dm5 = next((ev.mode for ev in ev5 if isinstance(ev, DoneEvent)), None)
    ok5 = "degraded" in nk5 and dm5 == "fallback"
    results.append(
        ToolFailureCaseResult(
            case_id="T5_time_limit_hit",
            description="Forced max_seconds trip marks output incomplete (degraded + DoneEvent mode=fallback).",
            passed=ok5,
            emitted_event_types=[ev.type for ev in ev5],
            notice_kinds=nk5,
            done_mode=dm5,
            detail="Aborted incomplete at time limit" if ok5 else f"Unexpected mode={dm5}",
        )
    )

    # 6. Per-question generation token cap forced trip -> withheld notice + fallback
    async def _tok_two(_a: int, _q: str, _c: list[Chunk]) -> AsyncIterator[str]:
        yield "Apple FY2024 net sales were $391,035 million [P1]. "
        yield "Microsoft FY2024 total revenue reached $245,122 million across segments [P2]."

    ev6: list[StreamEvent] = [
        ev
        async for ev in run_chat_graph(
            "Compare Apple and Microsoft total revenue in 2024.",
            scope=partner,
            retriever=_ret_ok,
            token_stream_factory=_tok_two,
            max_generation_tokens=11,
        )
    ]
    nk6 = [ev.kind for ev in ev6 if isinstance(ev, NoticeEvent)]
    dm6 = next((ev.mode for ev in ev6 if isinstance(ev, DoneEvent)), None)
    s_cnt6 = sum(1 for ev in ev6 if isinstance(ev, SentenceEvent))
    ok6 = s_cnt6 == 1 and "withheld" in nk6 and dm6 == "fallback"
    results.append(
        ToolFailureCaseResult(
            case_id="T6_token_cap_hit",
            description="Forced max_generation_tokens trip halts after sentence 1 with withheld + mode=fallback.",
            passed=ok6,
            emitted_event_types=[ev.type for ev in ev6],
            notice_kinds=nk6,
            done_mode=dm6,
            detail=f"Halted cleanly after {s_cnt6} sentence(s)" if ok6 else f"s_cnt={s_cnt6}, mode={dm6}",
        )
    )

    return results


def format_report(
    per_item: list[QuestionTrajectoryResult],
    summaries: dict[str, SplitTrajectorySummary],
    tool_cases: list[ToolFailureCaseResult],
) -> str:
    lines: list[str] = [
        "=== M6 B12 Offline Trajectory Evaluation Report ($0.00 API Spend) ===",
        "",
        "## Split Summaries (with Wilson 95% CIs)",
    ]
    for key in ("dev", "heldout", "all"):
        if key not in summaries:
            continue
        s = summaries[key]
        lines.append(
            f"- {s.split}: n={s.total_questions} (answerable={s.answerable_questions}, abstain={s.abstain_questions}) | "
            f"micro_precision={s.micro_precision:.4f} CI95={s.micro_precision_ci} | "
            f"micro_recall={s.micro_recall:.4f} CI95={s.micro_recall_ci} | "
            f"exact_plan={s.exact_plan_matches}/{s.total_questions} ({s.exact_plan_rate:.4f}) CI95={s.exact_plan_ci} | "
            f"abstain={s.abstain_correct}/{s.abstain_questions} CI95={s.abstain_ci} | "
            f"steps mean={s.mean_steps}, max={s.max_steps}"
        )

    lines.extend(["", "## Per-Question Multi-Filing Trajectory Breakdown"])
    for r in per_item:
        lines.append(
            f"  {r.question_id} [{r.split}] status={r.actual_status} (exp={r.expected_behavior}) "
            f"steps={r.step_count} P={r.precision:.2f} R={r.recall:.2f} exact={r.exact_match} "
            f"| pred={r.predicted_targets} | gold={r.gold_targets}"
        )

    passed_tf = sum(1 for c in tool_cases if c.passed)
    tf_ci = tuple(round(x, 4) for x in wilson_interval(passed_tf, len(tool_cases)))
    lines.extend([
        "",
        f"## Tool-Failure Fault-Injection Cases ({passed_tf}/{len(tool_cases)} passed, CI95={tf_ci})",
    ])
    for tc in tool_cases:
        lines.append(
            f"  {'PASS' if tc.passed else 'FAIL'} {tc.case_id}: done={tc.done_mode} notices={tc.notice_kinds} -> {tc.detail}"
        )
    return "\n".join(lines) + "\n"


def main() -> int:
    parser = argparse.ArgumentParser(description="Run B12 offline trajectory evaluation ($0.00).")
    parser.add_argument("--dataset", default="golden_v1", help="Golden dataset name or path.")
    parser.add_argument(
        "--output",
        type=Path,
        default=DEFAULT_REPORT_PATH,
        help="Path to write human-readable trajectory report.",
    )
    parser.add_argument("--json-out", type=Path, default=None, help="Optional JSON artifact output.")
    args = parser.parse_args()

    per_item, summaries = evaluate_multifiling_trajectories(dataset=args.dataset)
    tool_cases = asyncio.run(run_tool_failure_suite())
    report = format_report(per_item, summaries, tool_cases)

    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(report, encoding="utf-8")
    if args.json_out is not None:
        args.json_out.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "summaries": {k: asdict(v) for k, v in summaries.items()},
            "per_question": [asdict(r) for r in per_item],
            "tool_failure_cases": [asdict(c) for c in tool_cases],
        }
        args.json_out.write_text(json.dumps(payload, indent=2), encoding="utf-8")

    print(report)
    return 0 if all(tc.passed for tc in tool_cases) else 1


if __name__ == "__main__":
    raise SystemExit(main())
