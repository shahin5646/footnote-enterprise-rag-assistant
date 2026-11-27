"""Unit tests for evaluation metrics and runner (M0.9)."""

import asyncio
import io
import json
import sys
from collections.abc import AsyncIterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

import pytest

from evals.metrics import (
    QuestionEvalResult,
    aggregate_metrics_by_split,
    check_wrong_fiscal_year_retrieved,
    compute_faithfulness_from_numbers,
    compute_recall_at_k,
    extract_expected_fiscal_years,
)
from evals.run import load_golden_dataset, print_evaluation_report, save_run_results


def test_compute_recall_at_k_hit_primary_page() -> None:
    chunks = [
        SimpleNamespace(
            company_ticker="AAPL", printed_page=23, metadata_={"accession": "0000320193-25-000079"}
        ),
        SimpleNamespace(
            company_ticker="AAPL", printed_page=36, metadata_={"accession": "0000320193-25-000079"}
        ),
    ]
    gold_evidence = [
        {
            "ticker": "AAPL",
            "accession": "0000320193-25-000079",
            "filing": "aapl_fy2025",
            "primary_page": 23,
            "acceptable_pages": [23],
        }
    ]
    status, recalls = compute_recall_at_k(
        chunks, gold_evidence, ingested_filings={"aapl_fy2025"}, k_values=(1, 3, 5)
    )
    assert status == "evaluable"
    assert recalls is not None
    assert recalls[1] == 1.0
    assert recalls[3] == 1.0
    assert recalls[5] == 1.0


def test_compute_recall_at_k_hit_at_k3_only() -> None:
    chunks = [
        SimpleNamespace(
            company_ticker="AAPL", printed_page=10, metadata_={"accession": "0000320193-25-000079"}
        ),
        SimpleNamespace(
            company_ticker="AAPL", printed_page=15, metadata_={"accession": "0000320193-25-000079"}
        ),
        SimpleNamespace(
            company_ticker="AAPL", printed_page=36, metadata_={"accession": "0000320193-25-000079"}
        ),
    ]
    gold_evidence = [
        {
            "ticker": "AAPL",
            "accession": "0000320193-25-000079",
            "filing": "aapl_fy2025",
            "primary_page": 36,
            "acceptable_pages": [36],
        }
    ]
    status, recalls = compute_recall_at_k(
        chunks, gold_evidence, ingested_filings={"aapl_fy2025"}, k_values=(1, 3, 5)
    )
    assert status == "evaluable"
    assert recalls is not None
    assert recalls[1] == 0.0
    assert recalls[3] == 1.0
    assert recalls[5] == 1.0


def test_compute_recall_at_k_not_ingested_filing_excluded() -> None:
    chunks = [SimpleNamespace(company_ticker="AMZN", printed_page=24)]
    gold_evidence = [
        {"ticker": "AMZN", "filing": "amzn_fy2024", "primary_page": 24, "acceptable_pages": [24]}
    ]
    # Database only contains aapl_fy2025
    status, recalls = compute_recall_at_k(
        chunks, gold_evidence, ingested_filings={"aapl_fy2025"}, k_values=(1, 3, 5)
    )
    assert status == "not_ingested"
    assert recalls is None


def test_compute_recall_empty_evidence_refusal_coverage() -> None:
    chunks = [SimpleNamespace(company_ticker="AAPL", printed_page=23)]
    status, recalls = compute_recall_at_k(
        chunks, [], ingested_filings={"aapl_fy2025"}, k_values=(1, 3, 5)
    )
    assert status == "refusal_coverage"
    assert recalls is None


def test_compute_recall_multi_filing_requires_all_filings() -> None:
    """Multi-filing questions requiring both FY2021 and FY2025 fail if only FY2025 is in top-k."""
    chunks = [
        SimpleNamespace(
            company_ticker="AAPL", printed_page=23, metadata_={"accession": "0000320193-25-000079"}
        ),  # matches FY2025 page 23
        SimpleNamespace(
            company_ticker="AAPL", printed_page=36, metadata_={"accession": "0000320193-25-000079"}
        ),
    ]
    gold_evidence = [
        {
            "ticker": "AAPL",
            "accession": "0000320193-21-000105",
            "filing": "aapl_fy2021",
            "primary_page": 21,
            "acceptable_pages": [21],
        },
        {
            "ticker": "AAPL",
            "accession": "0000320193-25-000079",
            "filing": "aapl_fy2025",
            "primary_page": 23,
            "acceptable_pages": [23],
        },
    ]
    # If both filings are ingested, but top-k only contains page 23 (missing page 21 from FY2021)
    status, recalls = compute_recall_at_k(
        chunks,
        gold_evidence,
        ingested_filings={"aapl_fy2021", "aapl_fy2025"},
        k_values=(1, 3, 5),
    )
    assert status == "evaluable"
    assert recalls is not None
    # Because page 21 was never retrieved, recall is 0.0
    assert recalls[1] == 0.0
    assert recalls[5] == 0.0


def test_compute_faithfulness_scores() -> None:
    assert compute_faithfulness_from_numbers(["$209,586", "4%"], ["$209,586", "4%"], []) == 1.0
    assert (
        compute_faithfulness_from_numbers(["$209,586", "$99,999"], ["$209,586"], ["$99,999"]) == 0.5
    )
    assert compute_faithfulness_from_numbers([], [], []) == 1.0


def test_aggregate_metrics_by_split_evaluable_denominator() -> None:
    results = [
        QuestionEvalResult(
            question_id="G01",
            split="dev",
            question_type="number_lookup",
            risk="high",
            scenario="normal",
            expected_behavior="answer",
            status="evaluable",
            recall_at_k={1: 1.0, 3: 1.0, 5: 1.0},
            faithfulness=None,
            numeric_exactness=None,
        ),
        QuestionEvalResult(
            question_id="G03",
            split="dev",
            question_type="number_lookup",
            risk="high",
            scenario="normal",
            expected_behavior="answer",
            status="not_ingested",
            recall_at_k=None,
        ),
        QuestionEvalResult(
            question_id="G25",
            split="dev",
            question_type="out_of_scope",
            risk="n/a",
            scenario="policy_violation",
            expected_behavior="refusal",
            status="refusal_coverage",
            recall_at_k=None,
        ),
    ]

    summaries = aggregate_metrics_by_split(results)
    assert "dev" in summaries
    dev_s = summaries["dev"]

    assert dev_s.total_questions == 3
    assert dev_s.evaluable_questions == 1
    assert dev_s.not_ingested_questions == 1
    assert dev_s.refusal_coverage_questions == 1
    # Recall evaluated strictly over evaluable (1 of 1 = 100%)
    assert dev_s.recall_at_1 == 1.0
    assert dev_s.recall_at_5 == 1.0
    # Faithfulness is None in retrieval mode
    assert dev_s.mean_faithfulness is None
    assert dev_s.numeric_exactness_rate is None


def test_load_golden_dataset_structure() -> None:
    data = load_golden_dataset()
    assert data["dataset"] == "footnote-golden"
    assert len(data["questions"]) == 30


def test_extract_expected_fiscal_years() -> None:
    ev = [
        {"filing": "aapl_fy2023", "period_end": "2023-09-30"},
        {"filing": "aapl_fy2021", "period_end": "2021-09-25"},
    ]
    years = extract_expected_fiscal_years(ev)
    assert years == {2021, 2023}


def test_check_wrong_fiscal_year_retrieved() -> None:
    # Target question expected FY2023
    expected_years = {2023}

    # Chunks retrieved are from FY2025 (e.g. G11, G28 bug)
    wrong_chunks = [
        SimpleNamespace(company_ticker="AAPL", fiscal_year=2025, printed_page=23),
        SimpleNamespace(company_ticker="AAPL", fiscal_year=2025, printed_page=36),
    ]
    assert check_wrong_fiscal_year_retrieved(wrong_chunks, expected_years) is True

    # Chunks retrieved match FY2023
    correct_chunks = [
        SimpleNamespace(company_ticker="AAPL", fiscal_year=2023, printed_page=23),
        SimpleNamespace(company_ticker="AAPL", fiscal_year=2023, printed_page=36),
    ]
    assert check_wrong_fiscal_year_retrieved(correct_chunks, expected_years) is False

    # Empty expected years or empty chunks return False
    assert check_wrong_fiscal_year_retrieved([], expected_years) is False
    assert check_wrong_fiscal_year_retrieved(wrong_chunks, set()) is False


def test_print_evaluation_report_suppresses_percentages_when_n_less_than_10() -> None:
    # 1 evaluable question out of 3 total questions
    results = [
        QuestionEvalResult(
            question_id="G01",
            split="dev",
            question_type="number_lookup",
            risk="high",
            scenario="normal",
            expected_behavior="answer",
            status="evaluable",
            recall_at_k={1: 1.0, 3: 1.0, 5: 1.0},
            top1_score=0.785,
            top5_score=0.692,
            wrong_fiscal_year_retrieved=False,
        ),
        QuestionEvalResult(
            question_id="G11",
            split="dev",
            question_type="number_lookup",
            risk="high",
            scenario="normal",
            expected_behavior="answer",
            status="not_ingested",
            top1_score=0.742,
            top5_score=0.650,
            wrong_fiscal_year_retrieved=True,
        ),
    ]

    summaries = aggregate_metrics_by_split(results)

    buf = io.StringIO()
    old_stdout = sys.stdout
    try:
        sys.stdout = buf
        print_evaluation_report(summaries, results, mode="retrieval")
    finally:
        sys.stdout = old_stdout

    output = buf.getvalue()
    # Verifies top1/top5 score column and wrong FY detection are printed
    assert "0.785/0.692" in output
    assert "0.742/0.650" in output
    assert "YES (!)" in output
    # Verifies percentage is suppressed when evaluable n < 10
    assert "1 of 1 (percentage suppressed: evaluable n < 10)" in output
    assert "100.0%" not in output


def test_save_run_results_records_dirty_and_scores(tmp_path: Any) -> None:
    results = [
        QuestionEvalResult(
            question_id="G01",
            split="dev",
            question_type="number_lookup",
            risk="high",
            scenario="normal",
            expected_behavior="answer",
            status="evaluable",
            recall_at_k={1: 1.0, 3: 1.0, 5: 1.0},
            top1_score=0.812,
            top5_score=0.701,
            similarity_scores=[0.812, 0.750, 0.720, 0.710, 0.701],
            wrong_fiscal_year_retrieved=False,
        )
    ]
    summaries = aggregate_metrics_by_split(results)

    saved_file = save_run_results(
        results, summaries, split="dev", mode="retrieval", model="test-model", results_dir=tmp_path
    )
    assert saved_file.is_file()

    saved_data = json.loads(saved_file.read_text(encoding="utf-8"))
    assert "commit" in saved_data
    assert "dirty" in saved_data
    assert isinstance(saved_data["dirty"], bool)
    q0 = saved_data["questions"][0]
    assert q0["top1_score"] == 0.812
    assert q0["top5_score"] == 0.701
    assert q0["wrong_fiscal_year_retrieved"] is False
    assert len(q0["similarity_scores"]) == 5


def test_evaluate_question_graph_mode_and_validation_trace(monkeypatch: Any) -> None:
    """Verify evals/run.py --retrieval-method graph calls shared retriever, honors prompt_version, and records withheld gate trace."""
    import evals.run as eval_run_mod
    from app.grounding.stream_validator import ClaimSupportResult
    from app.retrieval.rerank import RerankOutcome

    chunk = SimpleNamespace(
        id="c_test_1",
        filing_id="f1",
        company_ticker="AAPL",
        fiscal_year=2025,
        printed_page=23,
        section="Item 7",
        kind="text",
        header="AAPL | 10-K | FY2025 | Item 7",
        text="Apple Services net sales were $109,158 million in fiscal 2025.",
        similarity_score=0.88,
        metadata_={"accession": "0000320193-25-000079", "form": "10-K", "source_url": "https://sec.gov/1"},
    )
    seen_prompt_versions: list[str | None] = []

    async def _fake_retriever(_sq: Any, _sc: Any) -> list[Any]:
        return [chunk]

    async def _fake_rerank(_q: str, chunks: list[Any], _sc: Any, **_kw: Any) -> RerankOutcome:
        return RerankOutcome(chunks=chunks, latency_ms=5.0, metadata={"spend_usd": 0.0})

    async def _fake_stream(
        _q: str, _c: list[Any], *, prompt_version: str | None = None, on_usage: Any = None, **_kw: Any
    ) -> AsyncIterator[str]:
        seen_prompt_versions.append(prompt_version)
        if on_usage is not None:
            on_usage({"input_tokens": 50, "output_tokens": 10})
        yield "Apple Services net sales were $109,158 million in fiscal 2025 [P1]."

    async def _reject_claim(_s: str, _p: list[str], on_usage: Any = None, **_kw: Any) -> ClaimSupportResult:
        if on_usage is not None:
            on_usage({"input_tokens": 20, "output_tokens": 5})
        return ClaimSupportResult(supported=False, reason="Passage cites Services, claim unsupported", claim_check_ms=3.0)

    monkeypatch.setattr(eval_run_mod, "GuardedOpenAIEmbeddings", lambda: object())
    monkeypatch.setattr(eval_run_mod, "build_production_retriever", lambda *_a, **_kw: _fake_retriever)
    monkeypatch.setattr(eval_run_mod, "rerank_chunks_with_fallback", _fake_rerank)
    monkeypatch.setattr(eval_run_mod, "stream_grounded_tokens", _fake_stream)
    monkeypatch.setattr(eval_run_mod, "verify_claim_support", _reject_claim)

    q_item = {
        "id": "G_GRAPH_TEST",
        "split": "dev",
        "type": "number_lookup",
        "risk": "high",
        "scenario": "normal",
        "question": "What were Apple Services net sales in fiscal 2025?",
        "expected_behavior": "answer",
        "evidence": [
            {
                "ticker": "AAPL",
                "filing": "aapl_fy2025",
                "accession": "0000320193-25-000079",
                "primary_page": 23,
                "acceptable_pages": [23],
            }
        ],
    }

    res = asyncio.run(
        eval_run_mod.evaluate_question(
            q_item,
            session=AsyncMock(),
            ingested_filings={"aapl_fy2025"},
            mode="full",
            retrieval_method="graph",
            prompt_version="v3",
            bypass_cache=True,
        )
    )
    assert seen_prompt_versions == ["v3", "v3"]  # first attempt failed -> silent retry once -> withheld
    assert res.withheld is True
    assert res.numeric_exactness == 0.0
    assert any(tr.get("gate") == "claim_verifier" for tr in res.validation_trace)
    assert any(
        tr.get("gate") == "stream_validator" and tr.get("failure_reason") == "Passage cites Services, claim unsupported"
        for tr in res.validation_trace
    )


def test_per_question_openai_cap_prevents_overshoot(monkeypatch: Any) -> None:
    """SpendTracker checks inside graph/judge stop before any per-question or cumulative cap overshoot."""
    import evals.run as eval_run_mod
    from app.retrieval.rerank import RerankOutcome
    from evals.judge import SpendLimitExceededError, SpendTracker

    chunk = SimpleNamespace(
        id="c_cap_1",
        filing_id="f1",
        company_ticker="AAPL",
        fiscal_year=2025,
        printed_page=23,
        section="Item 7",
        kind="text",
        header="AAPL | 10-K | FY2025 | Item 7",
        text="iPhone net sales were $209,586 million in fiscal 2025.",
        similarity_score=0.90,
        metadata_={"accession": "0000320193-25-000079", "form": "10-K", "source_url": "https://sec.gov/1"},
    )

    async def _fake_stream(
        _q: str, _c: list[Any], *, on_usage: Any = None, **_kw: Any
    ) -> AsyncIterator[str]:
        if on_usage is not None:
            on_usage({"input_tokens": 10_000, "output_tokens": 1_000})  # $0.012 > $0.010 cap
        yield "iPhone net sales were $209,586 million in fiscal 2025 [P1]."

    monkeypatch.setattr(eval_run_mod, "GuardedOpenAIEmbeddings", lambda: object())
    monkeypatch.setattr(
        eval_run_mod,
        "build_production_retriever",
        lambda *_a, **_kw: AsyncMock(return_value=[chunk]),
    )
    monkeypatch.setattr(
        eval_run_mod,
        "rerank_chunks_with_fallback",
        AsyncMock(return_value=RerankOutcome(chunks=[chunk], latency_ms=1.0, metadata={"spend_usd": 0.0})),
    )
    monkeypatch.setattr(eval_run_mod, "stream_grounded_tokens", _fake_stream)

    q_item = {
        "id": "G_CAP",
        "split": "dev",
        "type": "number_lookup",
        "risk": "high",
        "scenario": "normal",
        "question": "What were iPhone net sales in 2025?",
        "expected_behavior": "answer",
        "evidence": [
            {
                "ticker": "AAPL",
                "filing": "aapl_fy2025",
                "accession": "0000320193-25-000079",
                "primary_page": 23,
                "acceptable_pages": [23],
            }
        ],
    }

    tracker = SpendTracker(max_spend_usd=0.015, max_per_question_usd=0.010)
    try:
        asyncio.run(
            eval_run_mod.evaluate_question(
                q_item,
                session=AsyncMock(),
                ingested_filings={"aapl_fy2025"},
                mode="full",
                retrieval_method="graph",
                bypass_cache=True,
                run_judge=True,
                spend_tracker=tracker,
            )
        )
        raise AssertionError("Expected SpendLimitExceededError on per-question cap")
    except SpendLimitExceededError:
        pass


def test_eval_saves_replay_artifacts_and_replays_zero_cost(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """Graph eval persists raw_generations + claim_verifier_outputs; --replay re-runs validation at $0.00."""
    import evals.run as eval_run_mod
    from app.grounding.stream_validator import ClaimSupportResult
    from app.retrieval.rerank import RerankOutcome

    p_21 = SimpleNamespace(
        id="c_aapl_21",
        filing_id="f21",
        company_ticker="AAPL",
        fiscal_year=2021,
        printed_page=21,
        section="Item 7",
        kind="text",
        header="AAPL | 10-K | FY2021",
        text="(In millions)\nServices | $68,425",
        similarity_score=0.90,
        metadata_={"accession": "0000320193-21-000105", "form": "10-K"},
    )
    p_25 = SimpleNamespace(
        id="c_aapl_25",
        filing_id="f25",
        company_ticker="AAPL",
        fiscal_year=2025,
        printed_page=23,
        section="Item 7",
        kind="text",
        header="AAPL | 10-K | FY2025",
        text="(In millions)\nServices | $109,158",
        similarity_score=0.92,
        metadata_={"accession": "0000320193-25-000079", "form": "10-K"},
    )

    async def _fake_stream(_q: str, _c: list[Any], *, on_usage: Any = None, **_kw: Any):
        if on_usage is not None:
            on_usage({"input_tokens": 500, "output_tokens": 40})
        yield (
            "Apple's Services net sales increased by $40,733 million from fiscal 2021 to fiscal 2025, "
            "rising from $68,425 million in fiscal 2021 to $109,158 million in fiscal 2025 [P1] [P2]."
        )

    monkeypatch.setattr(eval_run_mod, "GuardedOpenAIEmbeddings", lambda: object())
    monkeypatch.setattr(
        eval_run_mod,
        "build_production_retriever",
        lambda *_a, **_kw: AsyncMock(return_value=[p_21, p_25]),
    )
    monkeypatch.setattr(
        eval_run_mod,
        "rerank_chunks_with_fallback",
        AsyncMock(return_value=RerankOutcome(chunks=[p_21, p_25], latency_ms=2.0, metadata={"spend_usd": 0.0})),
    )
    monkeypatch.setattr(eval_run_mod, "stream_grounded_tokens", _fake_stream)
    monkeypatch.setattr(
        eval_run_mod,
        "verify_claim_support",
        AsyncMock(return_value=ClaimSupportResult(supported=True, reason=None, claim_check_ms=3.0)),
    )

    data = eval_run_mod.load_golden_dataset(dataset="golden_v1")
    g19 = next(q for q in data["questions"] if q["id"] == "G19")
    res = asyncio.run(
        eval_run_mod.evaluate_question(
            g19,
            session=AsyncMock(),
            ingested_filings=set(data["filings"].keys()),
            mode="full",
            retrieval_method="graph",
            bypass_cache=True,
            run_judge=False,
        )
    )
    assert len(res.raw_generations) == 1
    assert res.claim_verifier_outputs and res.claim_verifier_outputs[0]["supported"] is True
    assert len(res.replay_chunks) == 2

    summaries = eval_run_mod.aggregate_metrics_by_split([res])
    saved_json = eval_run_mod.save_run_results(
        results=[res],
        summaries=summaries,
        split="dev",
        mode="full",
        model="gpt-5.4-mini-2026-03-17",
        retrieval_method="graph",
        results_dir=tmp_path,
    )
    saved_text = saved_json.read_text(encoding="utf-8")
    saved_payload = json.loads(saved_text)
    # Passage text and inline replay_chunks must never live in main results JSON; only chunk_id + sha256 refs.
    assert "replay_chunks" not in saved_payload["questions"][0]
    assert "Services | $68,425" not in saved_text
    assert "AAPL | 10-K | FY2021" not in saved_text
    refs = saved_payload["questions"][0]["replay_chunk_refs"]
    assert len(refs) == 2 and all("chunk_id" in r and "sha256" in r for r in refs)
    sidecar_rel = saved_payload.get("replay_payload_file")
    assert sidecar_rel and sidecar_rel.startswith("replay_cache/")
    assert (tmp_path / sidecar_rel).is_file()

    # Now replay saved artifact at $0.00 (no LLM / verifier calls allowed)
    monkeypatch.setattr(
        eval_run_mod,
        "stream_grounded_tokens",
        lambda *_a, **_kw: (_ for _ in ()).throw(AssertionError("LLM must not run in --replay")),
    )
    replayed, _rep_sum, r_split, r_mode, _r_model = asyncio.run(
        eval_run_mod.replay_eval_results(saved_json, dataset="golden_v1")
    )
    assert r_split == "dev" and r_mode == "full"
    assert len(replayed) == 1
    assert replayed[0].cost_usd == 0.0
    assert replayed[0].numeric_exactness == 1.0
    assert replayed[0].golden_facts_present is True


def test_budget_preflight_reports_list_and_1_5x_and_enforces_floor(tmp_path: Path) -> None:
    """Budget estimator uses saved per-question costs for target IDs, reports 1.5x, and enforces floor."""
    from evals.run import estimate_run_budget

    b10 = estimate_run_budget(
        10,
        mode="full",
        run_judge=True,
        retrieval_method="graph",
        balance_usd=0.85,
        floor_usd=0.30,
    )
    assert b10["question_count"] == 10
    assert b10["est_1_5x_usd"] == round(b10["est_list_usd"] * 1.5, 6)
    assert b10["within_floor_1_5x"] is True
    assert b10["balance_left_1_5x_usd"] > 0.30

    # Per-ID cost path must sum saved per-question costs rather than using a flat average.
    sample_run = {
        "commit": "abc1234",
        "mode": "full",
        "config": {"retrieval_method": "graph"},
        "questions": [
            {"id": "G16", "cost_usd": 0.0062, "rerank_latency_ms": 500.0},
            {"id": "G18", "cost_usd": 0.0095, "rerank_latency_ms": 500.0},
            {"id": "G74", "cost_usd": 0.0123, "rerank_latency_ms": 500.0},
        ],
    }
    (tmp_path / "20261125_120000_abc1234.json").write_text(json.dumps(sample_run), encoding="utf-8")
    b_ids = estimate_run_budget(
        2,
        mode="full",
        run_judge=True,
        retrieval_method="graph",
        balance_usd=0.85,
        floor_usd=0.30,
        question_ids=["G18", "G74"],
        results_dir=tmp_path,
    )
    assert b_ids["est_list_usd"] == pytest.approx(0.0218)
    assert b_ids["est_1_5x_usd"] == pytest.approx(0.0327)
    assert b_ids["est_openai_only_list_usd"] == pytest.approx(0.0178)

    b_too_big = estimate_run_budget(
        150,
        mode="full",
        run_judge=True,
        retrieval_method="graph",
        balance_usd=0.85,
        floor_usd=0.30,
    )
    assert b_too_big["within_floor_1_5x"] is False


def test_serialize_chunk_for_replay_avoids_sqlalchemy_lazy_load_on_unloaded_filing() -> None:
    """Detached/unloaded ORM Chunk with missing filing relationship must not trigger lazy IO."""
    import uuid
    from unittest.mock import PropertyMock, patch

    from app.db.models import Chunk
    from evals.run import _serialize_chunk_for_replay

    chunk = Chunk(
        id="c_v1_test123",
        filing_id=uuid.uuid4(),
        company_ticker="NVDA",
        fiscal_year=2025,
        sector="Technology",
        printed_page=10,
        section="Item 7",
        header="NVDA | 10-K | FY2025",
        text="Revenue grew cleanly.",
        kind="text",
        embedding=[0.0] * 1536,
        metadata_={"accession": "0001045810-25-000023", "form": "10-K"},
    )
    with patch.object(Chunk, "filing", new_callable=PropertyMock) as filing_prop:
        filing_prop.side_effect = AssertionError("must not access lazy ORM filing relationship")
        out = _serialize_chunk_for_replay(chunk)
    assert out["id"] == "c_v1_test123"
    assert out["accession"] == "0001045810-25-000023"
    assert out["form"] == "10-K"


def test_stage1_13_ids_dry_run_rerank_and_json_dumps_cleanly(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """Dry run across all 13 Stage 1 IDs with ORM Chunk rows, stubbed gen/judge, and full JSON save."""
    import uuid
    from unittest.mock import PropertyMock

    import yaml

    import evals.run as eval_run_mod
    from app.db.models import Chunk
    from app.graph.nodes.claim_check import ClaimSupportResult
    from evals.judge import JudgeItemResult
    from evals.metrics import aggregate_metrics_by_split

    stage1_ids = [
        "G12", "G15", "G16", "G73", "G18", "G19", "G67",
        "G77", "G55", "G83", "G28", "G68", "G74",
    ]
    data = yaml.safe_load(
        (Path(__file__).resolve().parents[2] / "evals" / "datasets" / "golden_v1.yaml").read_text(
            encoding="utf-8"
        )
    )
    items = [q for q in data["questions"] if q["id"] in set(stage1_ids)]
    assert [q["id"] for q in sorted(items, key=lambda x: stage1_ids.index(x["id"]))] == stage1_ids

    def _fake_orm_chunk(tkr: str, fy: int, idx: int) -> Chunk:
        return Chunk(
            id=f"c_v1_{tkr.lower()}_{fy}_{idx}",
            filing_id=uuid.uuid4(),
            company_ticker=tkr,
            fiscal_year=fy,
            sector="Technology",
            printed_page=23 + idx,
            section="Item 7",
            header=f"{tkr} | 10-K | FY{fy} | Item 7",
            text=f"(In millions)\nNet sales | $100,00{idx}",
            kind="table",
            embedding=[0.0] * 1536,
            metadata_={"accession": f"0000000000-{str(fy)[2:]}-00000{idx}", "form": "10-K"},
        )

    async def _fake_retriever(subquery: Any, scope: Any) -> list[Chunk]:
        tkr = getattr(subquery, "company_ticker", None) or next(iter(scope.allowed_tickers), "AAPL")
        fy = getattr(subquery, "fiscal_year", None) or 2025
        return [_fake_orm_chunk(str(tkr), int(fy), 1)]

    class _FakeRerankOut:
        def __init__(self, chunks: list[Any]) -> None:
            self.chunks = chunks
            self.latency_ms = 12.5
            self.metadata = {"spend_usd": 0.0}
            self.fallback_used = False

    async def _fake_rerank(_q: str, chunks: list[Any], _scope: Any, **_kw: Any) -> _FakeRerankOut:
        return _FakeRerankOut(chunks)

    async def _stub_tokens(_q: str, _chunks: list[Any], **_kw: Any):
        yield "Net sales were reported clearly [P1]."

    async def _stub_claim(_sent: str, _passages: list[str], **_kw: Any) -> ClaimSupportResult:
        return ClaimSupportResult(supported=True, reason="stub", claim_check_ms=1.0)

    async def _stub_judge(**kw: Any) -> JudgeItemResult:
        return JudgeItemResult(
            item_id=str(kw.get("item_id", "stub")),
            judge_model="stub",
            prompt_version="v2",
            raw_supported=True,
            quote_verified=True,
            effective_supported=True,
            quoted_evidence="Net sales",
            relevancy_score=1.0,
            reason="stub",
            judge_supported=True,
            deterministic_ok=True,
            short_circuited=False,
            from_cache=True,
            prompt_tokens=0,
            completion_tokens=0,
        )

    class _FakeSession:
        async def execute(self, *_a: Any, **_kw: Any) -> Any:
            return SimpleNamespace(scalars=lambda: SimpleNamespace(all=list))

    monkeypatch.setattr(eval_run_mod, "build_production_retriever", lambda *_a, **_kw: _fake_retriever)
    monkeypatch.setattr(eval_run_mod, "rerank_chunks_with_fallback", _fake_rerank)
    monkeypatch.setattr(eval_run_mod, "stream_grounded_tokens", _stub_tokens)
    monkeypatch.setattr(eval_run_mod, "verify_claim_support", _stub_claim)
    monkeypatch.setattr(eval_run_mod, "evaluate_item_with_judge", _stub_judge)

    async def _run_all() -> list[Any]:
        results = []
        with monkeypatch.context() as m:
            m.setattr(
                Chunk,
                "filing",
                PropertyMock(side_effect=AssertionError("lazy-load on Chunk.filing forbidden")),
            )
            for q in items:
                ev_filings = {(e["ticker"], e["filing"]) for e in q.get("evidence", []) if isinstance(e, dict)}
                res = await eval_run_mod.evaluate_question(
                    q,
                    session=_FakeSession(),  # type: ignore[arg-type]
                    ingested_filings=ev_filings | {("AAPL", "aapl_fy2025"), ("MSFT", "msft_fy2025")},
                    mode="full",
                    retrieval_method="graph",
                    identities=data.get("identities"),
                    run_judge=True,
                )
                results.append(res)
        return results

    results = asyncio.run(_run_all())
    assert len(results) == 13
    assert [(r.question_id, r.error) for r in results if r.error] == []
    assert [
        (r.question_id, r.judge_reason)
        for r in results
        if r.status == "evaluable" and not r.is_idk and r.answer and r.judge_reason != "stub"
    ] == []
    summaries = aggregate_metrics_by_split(results)
    saved = eval_run_mod.save_run_results(
        results=results,
        summaries=summaries,
        split="dev",
        mode="full",
        model="stub",
        retrieval_method="graph",
        results_dir=tmp_path,
    )
    payload = json.loads(saved.read_text(encoding="utf-8"))
    assert len(payload["questions"]) == 13
    assert payload.get("replay_payload_file")
    replay_data = json.loads((tmp_path / payload["replay_payload_file"]).read_text(encoding="utf-8"))
    assert len(replay_data) == 13


