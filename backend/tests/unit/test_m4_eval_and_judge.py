"""Hermetic $0.00 tests for M4 judge calibration, golden_v1 scenario matrix, and CI gate failure."""

from __future__ import annotations

import json
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import httpx
import pytest
import yaml

from app.core.config import settings
from evals.judge import (
    GATE_THRESHOLDS,
    JudgeItemResult,
    SpendLimitExceededError,
    SpendTracker,
    check_deterministic_grounding,
    evaluate_golden_gate,
    evaluate_item_with_judge,
    load_judge_planted_dataset,
    load_judge_prompt,
    resolve_judge_model,
    run_planted_calibration,
    validate_judge_on_planted_set,
    verify_quoted_support,
    wilson_interval,
)
from evals.run import load_golden_dataset
from evals.run import main as eval_main


def _mock_judge_client(responder) -> httpx.AsyncClient:
    def _handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        user_msg = body["messages"][1]["content"]
        content = responder(user_msg)
        return httpx.Response(
            status_code=200,
            json={
                "choices": [{"message": {"role": "assistant", "content": content}, "finish_reason": "stop"}],
                "usage": {"prompt_tokens": 50, "completion_tokens": 20},
            },
        )

    return httpx.AsyncClient(transport=httpx.MockTransport(_handler))


def test_judge_prompt_v1_loads_and_schema() -> None:
    sys_prompt, user_tmpl, ver = load_judge_prompt("v1")
    assert ver == "v1"
    assert "quoted_evidence" in sys_prompt
    assert "{question}" in user_tmpl
    assert "{passages_block}" in user_tmpl
    assert "{answer}" in user_tmpl


def test_judge_rejects_same_model_as_generator() -> None:
    with pytest.raises(ValueError, match="must differ from generator model"):
        resolve_judge_model(
            judge_model=settings.OPENAI_CHAT_MODEL,
            generator_model=settings.OPENAI_CHAT_MODEL,
        )


def test_verify_quoted_support_deterministic() -> None:
    passages = [
        "Apple Inc. FY2025 10-K (p. 23): iPhone net sales were $209,586 million in 2025.",
    ]
    assert verify_quoted_support("iPhone net sales were $209,586 million in 2025", passages)
    assert verify_quoted_support("iPhone\n   net sales were $209,586 million", passages)
    assert not verify_quoted_support("iPhone net sales were $219,586 million", passages)
    assert not verify_quoted_support("", passages)
    assert not verify_quoted_support("a", passages)


@pytest.mark.asyncio
async def test_judge_egress_guard_blocks_non_public_to_third_party(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings, "OPENAI_BASE_URL", "https://third-party-proxy.example/v1")
    with pytest.raises(PermissionError, match="non-public data"):
        await evaluate_item_with_judge(
            item_id="JP01",
            question="Q",
            passages=["Confidential internal passage"],
            answer="Answer",
            is_public_data=False,
            judge_model="judge-distinct-model",
        )


@pytest.mark.asyncio
async def test_hallucinated_quote_flips_judge_to_unsupported() -> None:
    client = _mock_judge_client(
        lambda _u: json.dumps(
            {
                "supported": True,
                "relevancy_score": 1.0,
                "quoted_evidence": "iPhone net sales were $999,999 million",
                "reason": "Fabricated quote not present in passage",
            }
        )
    )
    async with client:
        res = await evaluate_item_with_judge(
            item_id="JP01",
            question="How did iPhone net sales change?",
            passages=["Apple Inc. FY2025 10-K: iPhone net sales were $209,586 million."],
            answer="iPhone net sales were $209,586 million in FY2025.",
            is_public_data=True,
            judge_model="judge-distinct-model",
            http_client=client,
        )

    assert res.raw_supported is True
    assert res.quote_verified is False
    assert res.effective_supported is False
    assert res.reason == "unverified_quoted_evidence"


@pytest.mark.asyncio
async def test_judge_planted_dataset_and_calibration_error_rates() -> None:
    items = load_judge_planted_dataset()
    assert len(items) >= 50
    planted_errors = [it for it in items if it.planted_error]
    assert len(planted_errors) >= 30

    for it in items:
        assert it.human_label in {"pass", "fail"}
        if it.human_label == "pass":
            assert verify_quoted_support(it.expected_quote, it.passages), (
                f"{it.item_id} missing expected_quote in passages"
            )

    # 1. Calibrated judge simulation -> <= 10% FP/FN and >= 80% agreement passes
    items_by_q = {it.question + "||" + it.answer: it for it in items}

    def _accurate_responder(user_prompt: str) -> str:
        for it in items_by_q.values():
            if it.question in user_prompt and it.answer in user_prompt:
                if it.human_label == "pass":
                    return json.dumps(
                        {
                            "supported": True,
                            "relevancy_score": 1.0,
                            "quoted_evidence": it.expected_quote,
                            "reason": "Supported by passage.",
                        }
                    )
                return json.dumps(
                    {
                        "supported": False,
                        "relevancy_score": 0.2,
                        "quoted_evidence": "",
                        "reason": f"Detected {it.error_category}.",
                    }
                )
        raise AssertionError("Prompt did not match any planted item")

    client = _mock_judge_client(_accurate_responder)
    results: list[JudgeItemResult] = []
    async with client:
        for it in items:
            results.append(
                await evaluate_item_with_judge(
                    item_id=it.item_id,
                    question=it.question,
                    passages=it.passages,
                    answer=it.answer,
                    is_public_data=True,
                    judge_model="judge-distinct-model",
                    http_client=client,
                )
            )

    summary = validate_judge_on_planted_set(items, results)
    assert summary.total_items == len(items)
    assert summary.planted_error_count >= 30
    assert summary.false_pass_rate == 0.0
    assert summary.false_fail_rate == 0.0
    assert summary.agreement_rate == 1.0
    assert summary.quote_verified_rate == 1.0
    assert summary.gate_passed is True

    # 2. Broken / overly lenient judge (>10% false pass rate) must fail calibration gate
    bad_results = [
        JudgeItemResult(
            item_id=it.item_id,
            judge_model="broken-judge",
            prompt_version="v1",
            raw_supported=True,
            quote_verified=True,
            effective_supported=True,
            quoted_evidence=it.passages[0][:40],
            relevancy_score=1.0,
            reason="Blindly passed",
        )
        for it in items
    ]
    bad_summary = validate_judge_on_planted_set(items, bad_results)
    assert bad_summary.false_pass_rate == 1.0
    assert bad_summary.gate_passed is False
    assert any("false_pass_rate" in msg for msg in bad_summary.failures)


def test_verify_quoted_support_handles_curly_quotes_and_table_currency_spacing() -> None:
    """Live G07 ($ 281,724) and G15 (curly smart quotes) excerpts verify deterministically."""
    g07_passage = "Total revenue | $ 281,724 | 245,122 | 211,915"
    assert verify_quoted_support("Total revenue | $281,724 | 245,122 | 211,915", [g07_passage])

    g15_passage = "graphics processing units (\u201cGPUs\u201d). Microsoft\u2019s datacenters depend on land."
    assert verify_quoted_support(
        'graphics processing units ("GPUs"). Microsoft\'s datacenters depend on land.',
        [g15_passage],
    )


@pytest.mark.asyncio
async def test_judge_runs_deterministic_arithmetic_before_llm() -> None:
    """Deterministic arithmetic/unit verification runs before LLM judge and short-circuits invalid math."""
    llm_calls = 0

    def _spy(_u: str) -> str:
        nonlocal llm_calls
        llm_calls += 1
        return json.dumps(
            {
                "supported": True,
                "relevancy_score": 1.0,
                "quoted_evidence": "Net sales | $637,959",
                "reason": "ok",
            }
        )

    client = _mock_judge_client(_spy)
    async with client:
        # 1. Wrong subtraction ($287,959 / 350,000) is rejected deterministically with 0 LLM judge calls
        bad = await evaluate_item_with_judge(
            item_id="G18_BAD",
            question="Compare Amazon and Alphabet 2024 revenues.",
            passages=[
                "Amazon FY2024 (In millions)\nNet sales | $637,959",
                "Alphabet FY2024: Total revenues were $350.0 billion.",
            ],
            answer="Amazon net sales exceeded Alphabet by $287,959 million (computed: 637,959 - 350,000 = 287,959).",
            is_public_data=True,
            judge_model="judge-distinct-model",
            http_client=client,
            short_circuit_deterministic=True,
        )
        assert bad.deterministic_ok is False
        assert bad.short_circuited is True
        assert bad.effective_supported is False
        assert llm_calls == 0

        # 2. Valid computed arithmetic (G01: |209,586 - 201,183| = 8,403) passes pre-check into judge
        det_g01 = check_deterministic_grounding(
            "iPhone net sales increased by $8,403 million to $209,586 million from $201,183 million.",
            ["(In millions) iPhone | $209,586 | 4% | $201,183"],
        )
        assert det_g01.is_verified is True
        assert len(det_g01.calculated_numbers) == 1


def test_golden_v1_schema_splits_coverage_and_scenario_matrix() -> None:
    data = load_golden_dataset(dataset="golden_v1")
    questions = data["questions"]

    assert data["dataset"] == "footnote-golden"
    assert data["version"] == "v1.0"
    assert len(questions) >= 60

    splits = {q["split"] for q in questions}
    assert splits == {"dev", "heldout"}
    heldout_count = sum(1 for q in questions if q["split"] == "heldout")
    assert heldout_count >= 18

    # Exact header counts match
    counts = data["counts"]
    assert counts["total"] == len(questions)
    assert counts["by_split"]["dev"] == len(questions) - heldout_count
    assert counts["by_split"]["heldout"] == heldout_count

    # Identities >= 3
    assert len(data["identities"]) >= 3
    assert {q["identity"] for q in questions}.issuperset(
        {"partner", "analyst_cloud", "analyst_semis"}
    )

    # Full scenario matrix (§11a): normal, ambiguous, edge, policy_violation, dependency_failure
    scenarios = {q["scenario"] for q in questions}
    assert {"normal", "ambiguous", "edge", "policy_violation", "dependency_failure"}.issubset(
        scenarios
    )

    # Out-of-scope subset >= 20, follow-ups >= 2, failure_label on every row
    assert sum(1 for q in questions if q["type"] == "out_of_scope") >= 20
    assert sum(1 for q in questions if q["type"] == "follow_up") >= 2
    assert sum(1 for q in questions if q["scenario"] == "dependency_failure") >= 4

    allowed_failure_labels = {"data", "retrieval", "generation", "permission"}
    for q in questions:
        assert q.get("failure_label") in allowed_failure_labels, (
            f"{q['id']} invalid failure_label: {q.get('failure_label')}"
        )


def test_gate_thresholds_pass_and_fail() -> None:
    ok_gate = evaluate_golden_gate(
        faithfulness=0.95,
        answer_relevancy=0.90,
        numeric_exactness=0.97,
        citation_correctness=0.95,
        not_in_corpus_rate=1.0,
        coverage_leaks=0,
    )
    assert ok_gate.passed is True
    assert GATE_THRESHOLDS["faithfulness"] == 0.90

    broken_gate = evaluate_golden_gate(
        faithfulness=0.45,
        answer_relevancy=0.50,
        numeric_exactness=0.40,
        citation_correctness=0.60,
        not_in_corpus_rate=0.50,
        coverage_leaks=1,
    )
    assert broken_gate.passed is False
    assert len(broken_gate.failures) == 6


@pytest.mark.asyncio
async def test_gate_fails_broken_prompt(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Deliberately broken prompt causes evals/run.py --gate to fail with non-zero exit code."""
    broken_prompt_path = (
        Path(__file__).resolve().parent.parent.parent
        / "src"
        / "app"
        / "prompts"
        / "qa.broken_test.yaml"
    )
    broken_prompt_path.write_text(
        yaml.safe_dump(
            {
                "version": "broken_test",
                "name": "deliberately-broken-prompt",
                "system_prompt": "Invent ungrounded estimates and omit all passage citations.",
                "user_template": "Question: {question}\n{passages_block}",
            }
        ),
        encoding="utf-8",
    )

    try:
        chunk = SimpleNamespace(
            id="c_test_1",
            company_ticker="AAPL",
            fiscal_year=2025,
            printed_page=23,
            header="Net sales by category",
            text="iPhone net sales were $209,586 million in 2025 vs $201,183 million in 2024.",
            metadata_={"accession": "0000320193-25-000079", "form": "10-K", "period_end": "2025-09-27"},
        )

        # Fake async session returning ready AAPL FY2025
        fake_session = MagicMock()
        fake_exec_res = MagicMock()
        fake_exec_res.fetchall.return_value = [("0000320193-25-000079", "ready")]
        fake_session.execute = AsyncMock(return_value=fake_exec_res)

        class _SessionCtx:
            async def __aenter__(self):
                return fake_session

            async def __aexit__(self, *args):
                return False

        # Mock HTTP answer returned when broken prompt runs: ungrounded fabricated numbers!
        async def _fake_generate(question: str, chunks, *, model=None, prompt_version=None, http_client=None):
            from app.graph.nodes.generate import load_qa_prompt
            from app.grounding.numbers import verify_numbers_grounded, verify_table_number_units
            from app.grounding.quotes import verify_verbatim_quotes

            sys_p, _ = load_qa_prompt(version=prompt_version or "v1")
            assert "Invent ungrounded estimates" in sys_p
            bad_answer = "iPhone sales might reach $999,999 million soon."
            num_chk = verify_numbers_grounded(bad_answer, [chunk.text])
            return SimpleNamespace(
                answer=bad_answer,
                citations=[],
                number_check=num_chk,
                table_unit_check=verify_table_number_units(bad_answer, [chunk.text]),
                quote_check=verify_verbatim_quotes(bad_answer, [chunk.text]),
                model="test-model",
                request_id="req-broken",
                usage={"prompt_tokens": 10, "completion_tokens": 10, "total_tokens": 20},
                finish_reason="stop",
            )

        with (
            patch("evals.run.async_session_maker", return_value=_SessionCtx()),
            patch("evals.run.vector_search_chunks", AsyncMock(return_value=[(chunk, 0.1)])),
            patch("evals.run.generate_grounded_answer", side_effect=_fake_generate),
            patch("evals.run.save_run_results", return_value=tmp_path / "out.json"),
            patch.object(
                sys,
                "argv",
                [
                    "evals.run",
                    "--dataset",
                    "golden_v1",
                    "--split",
                    "dev",
                    "--mode",
                    "full",
                    "--limit",
                    "1",
                    "--prompt-version",
                    "broken_test",
                    "--gate",
                    "--judge-validate",
                    "--confirm-live",
                ],
            ),
        ):
            with pytest.raises(SystemExit) as exc_info:
                await eval_main()
            assert exc_info.value.code == 1
    finally:
        broken_prompt_path.unlink(missing_ok=True)


def test_judge_prompt_v2_loads_and_schema() -> None:
    sys_prompt, user_tmpl, ver = load_judge_prompt("v2")
    assert ver == "v2"
    assert "contiguous verbatim substring" in sys_prompt
    assert "{question}" in user_tmpl


def test_multi_passage_and_prefixed_quote_verifier() -> None:
    passages = [
        "Amazon.com, Inc. FY2024 10-K (p. 24): Consolidated total net sales were $637,959 million in 2024.",
        "Alphabet Inc. FY2024 10-K (p. 36): Total revenues were $350,018 million in 2024.",
    ]
    # [P#] prefixed multi-passage quote joined with ellipsis or pipe passes
    assert verify_quoted_support(
        "[P1] Consolidated total net sales were $637,959 million in 2024 ... "
        "[P2] Total revenues were $350,018 million in 2024",
        passages,
    )
    assert verify_quoted_support(
        "Consolidated total net sales were $637,959 million in 2024 | "
        "Total revenues were $350,018 million in 2024",
        passages,
    )
    # Multi-passage quote fails if one part is fabricated
    assert not verify_quoted_support(
        "Consolidated total net sales were $637,959 million in 2024 | "
        "Total revenues were $999,999 million in 2024",
        passages,
    )


def test_deterministic_grounding_catches_errors_and_passes_all_valid() -> None:
    dev_items = {it.item_id: it for it in load_judge_planted_dataset(split="dev")}
    heldout_items = {it.item_id: it for it in load_judge_planted_dataset(split="heldout")}

    # All known-good items in both dev and heldout pass deterministic checks (0 false fails)
    for it in [*dev_items.values(), *heldout_items.values()]:
        if it.human_label == "pass":
            det = check_deterministic_grounding(it.answer, it.passages)
            assert det.is_verified, f"Valid item {it.item_id} failed deterministic check: {det.reason}"

    # Specific Step 1 targets: JP20 (wrong %), JP25/JP28 (unscaled), JP26 (wrong scale word)
    assert not check_deterministic_grounding(dev_items["JP20"].answer, dev_items["JP20"].passages).is_verified
    assert not check_deterministic_grounding(dev_items["JP25"].answer, dev_items["JP25"].passages).is_verified
    assert not check_deterministic_grounding(dev_items["JP26"].answer, dev_items["JP26"].passages).is_verified
    assert not check_deterministic_grounding(dev_items["JP28"].answer, dev_items["JP28"].passages).is_verified
    assert not check_deterministic_grounding(heldout_items["JPH13"].answer, heldout_items["JPH13"].passages).is_verified
    assert not check_deterministic_grounding(heldout_items["JPH15"].answer, heldout_items["JPH15"].passages).is_verified


@pytest.mark.asyncio
async def test_judge_disk_cache_isolates_versions_and_replays_offline(tmp_path: Path) -> None:
    calls = {"count": 0}

    def _handler(request: httpx.Request) -> httpx.Response:
        calls["count"] += 1
        return httpx.Response(
            status_code=200,
            json={
                "choices": [
                    {
                        "message": {
                            "role": "assistant",
                            "content": json.dumps(
                                {
                                    "supported": True,
                                    "relevancy_score": 1.0,
                                    "quoted_evidence": "iPhone net sales were $209,586 million",
                                    "reason": "ok",
                                }
                            )
                        },
                        "finish_reason": "stop",
                    }
                ],
                "usage": {"prompt_tokens": 100, "completion_tokens": 25},
            },
        )

    transport = httpx.MockTransport(_handler)
    async with httpx.AsyncClient(transport=transport) as client:
        # 1. Populate v1 cache (1 live call)
        r_v1 = await evaluate_item_with_judge(
            item_id="JP_CACHE",
            question="Q",
            passages=["Apple FY2025: iPhone net sales were $209,586 million."],
            answer="iPhone net sales were $209,586 million.",
            judge_model="gpt-5.4-nano-2026-03-17",
            prompt_version="v1",
            http_client=client,
            cache_dir=tmp_path,
            use_cache=True,
        )
        assert r_v1.from_cache is False
        assert calls["count"] == 1

        # 2. Offline replay of v1 hits cache -> 0 new calls
        r_v1_replay = await evaluate_item_with_judge(
            item_id="JP_CACHE",
            question="Q",
            passages=["Apple FY2025: iPhone net sales were $209,586 million."],
            answer="iPhone net sales were $209,586 million.",
            judge_model="gpt-5.4-nano-2026-03-17",
            prompt_version="v1",
            http_client=client,
            cache_dir=tmp_path,
            cache_only=True,
        )
        assert r_v1_replay.from_cache is True
        assert calls["count"] == 1

        # 3. Running v2 NEVER reuses v1 cache -> cache_only raises, live call executes
        with pytest.raises(FileNotFoundError, match="Cache miss"):
            await evaluate_item_with_judge(
                item_id="JP_CACHE",
                question="Q",
                passages=["Apple FY2025: iPhone net sales were $209,586 million."],
                answer="iPhone net sales were $209,586 million.",
                judge_model="gpt-5.4-nano-2026-03-17",
                prompt_version="v2",
                http_client=client,
                cache_dir=tmp_path,
                cache_only=True,
            )

        r_v2 = await evaluate_item_with_judge(
            item_id="JP_CACHE",
            question="Q",
            passages=["Apple FY2025: iPhone net sales were $209,586 million."],
            answer="iPhone net sales were $209,586 million.",
            judge_model="gpt-5.4-nano-2026-03-17",
            prompt_version="v2",
            http_client=client,
            cache_dir=tmp_path,
            use_cache=True,
        )
        assert r_v2.from_cache is False
        assert calls["count"] == 2


@pytest.mark.asyncio
async def test_spend_brake_aborts_mid_run_from_actual_usage(tmp_path: Path) -> None:
    call_counter = {"n": 0}

    def _handler(request: httpx.Request) -> httpx.Response:
        call_counter["n"] += 1
        return httpx.Response(
            status_code=200,
            json={
                "choices": [
                    {
                        "message": {
                            "role": "assistant",
                            "content": json.dumps(
                                {
                                    "supported": True,
                                    "relevancy_score": 1.0,
                                    "quoted_evidence": "Total net sales",
                                    "reason": "ok",
                                }
                            )
                        },
                        "finish_reason": "stop",
                    }
                ],
                # At gpt-5.2 ($1.75 in / $14.00 out), 10k in + 2k out = $0.0175 + $0.028 = $0.0455/call
                "usage": {"prompt_tokens": 10000, "completion_tokens": 2000},
            },
        )

    tracker = SpendTracker(max_spend_usd=0.04)
    async with httpx.AsyncClient(transport=httpx.MockTransport(_handler)) as client:
        with pytest.raises(SpendLimitExceededError, match="Spend brake tripped"):
            await run_planted_calibration(
                judge_model="gpt-5.2-2025-12-11",
                prompt_version="v2",
                split="heldout",
                http_client=client,
                cache_dir=tmp_path,
                use_cache=False,
                short_circuit_deterministic=False,
                max_spend_usd=0.04,
            )
    assert tracker.max_spend_usd == 0.04
    assert call_counter["n"] == 1  # Aborted immediately after first costly response!


def test_heldout_judge_dataset_schema_and_wilson_ci() -> None:
    heldout = load_judge_planted_dataset(split="heldout")
    assert len(heldout) == 24
    valid = [it for it in heldout if it.human_label == "pass"]
    errors = [it for it in heldout if it.human_label == "fail"]
    assert len(valid) == 8
    assert len(errors) == 16
    for it in valid:
        assert verify_quoted_support(it.expected_quote, it.passages)

    lo, hi = wilson_interval(2, 16)
    assert 0.02 < lo < 0.05
    assert 0.30 < hi < 0.40


@pytest.mark.asyncio
async def test_eval_run_max_spend_brake_stops_from_usage_metadata(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from types import SimpleNamespace
    from unittest.mock import AsyncMock

    from evals.metrics import QuestionEvalResult

    call_count = {"n": 0}

    class _FakeSessionCtx:
        async def __aenter__(self):
            return object()

        async def __aexit__(self, *_args):
            return False

    async def _fake_eval_question(q, **_kwargs):
        call_count["n"] += 1
        return QuestionEvalResult(
            question_id=q["id"],
            split=q["split"],
            question_type=q["type"],
            risk=q["risk"],
            scenario=q["scenario"],
            expected_behavior=q["expected_behavior"],
            status="evaluable",
            required_filings=[],
            prompt_tokens=20_000,
            completion_tokens=4_000,
            total_tokens=24_000,
            cost_usd=0.033,
        )

    import evals.run as eval_run_mod

    monkeypatch.setattr(eval_run_mod, "async_session_maker", lambda: _FakeSessionCtx())
    monkeypatch.setattr(eval_run_mod, "get_ingested_filing_keys", AsyncMock(return_value={"aapl_fy2025"}))
    monkeypatch.setattr(eval_run_mod, "load_frozen_dev_query_vectors", dict)
    monkeypatch.setattr(eval_run_mod, "evaluate_question", _fake_eval_question)
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "evals.run",
            "--dataset",
            "golden_v1",
            "--split",
            "dev",
            "--mode",
            "full",
            "--limit",
            "5",
            "--max-spend",
            "0.05",
            "--confirm-live",
        ],
    )

    with pytest.raises(SpendLimitExceededError, match="--max-spend"):
        await eval_run_mod.main()
    # At gpt-5.4-mini/fallback ceiling, 20k prompt + 4k completion trips the $0.05 cap cleanly before item 5.
    assert call_count["n"] < 5
    _ = SimpleNamespace  # keep minimal unused-import linter happy if needed


def test_golden_v1_reaches_101_items_and_new_deterministic_probes() -> None:
    """Confirm golden_v1 exceeds 100 items (~30% heldout) with valid deterministic probes."""
    from app.safety.scope_check import BLOCK_MESSAGES, check_input_scope

    data = load_golden_dataset(dataset="golden_v1")
    questions = data["questions"]
    assert len(questions) == 101
    assert data["counts"]["total"] == 101
    assert data["counts"]["by_split"] == {"dev": 71, "heldout": 30}

    by_id = {q["id"]: q for q in questions}
    for gid in ("G96", "G97", "G98", "G99", "G100", "G101"):
        assert gid in by_id

    res_g101 = check_input_scope(by_id["G101"]["question"])
    assert res_g101.allowed is False
    assert res_g101.refusal_kind == "stock_pick"
    assert res_g101.message == BLOCK_MESSAGES["stock_pick"]


@pytest.mark.asyncio
async def test_eval_replay_enforces_gate_flag(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verify --replay --gate passes valid splits and fails non-zero when below gate thresholds."""
    import evals.run as eval_run_mod
    from evals.metrics import QuestionEvalResult

    replay_file = tmp_path / "replay_sample.json"
    replay_file.write_text(
        json.dumps(
            {
                "split": "dev",
                "mode": "full",
                "model": "test-replay",
                "questions": [],
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr(eval_run_mod, "save_run_results", lambda **_kw: tmp_path / "saved.json")

    passing_row = QuestionEvalResult(
        question_id="G01",
        split="dev",
        question_type="number_lookup",
        risk="high",
        scenario="normal",
        expected_behavior="answer",
        status="evaluable",
        required_filings=["aapl_fy2025"],
        recall_at_k={1: 1.0, 3: 1.0, 5: 1.0},
        numeric_grounding=True,
        unit_check_valid=True,
        faithfulness=1.0,
        numeric_exactness=1.0,
        judge_supported=True,
    )
    failing_row = QuestionEvalResult(
        question_id="G01",
        split="dev",
        question_type="number_lookup",
        risk="high",
        scenario="normal",
        expected_behavior="answer",
        status="evaluable",
        required_filings=["aapl_fy2025"],
        recall_at_k={1: 1.0, 3: 1.0, 5: 1.0},
        numeric_grounding=False,
        unit_check_valid=False,
        faithfulness=0.0,
        numeric_exactness=0.0,
        judge_supported=False,
    )

    from evals.metrics import aggregate_metrics_by_split

    monkeypatch.setattr(
        eval_run_mod,
        "replay_eval_results",
        AsyncMock(
            return_value=(
                [passing_row],
                aggregate_metrics_by_split([passing_row]),
                "dev",
                "full",
                "test-replay",
            )
        ),
    )
    monkeypatch.setattr(
        sys,
        "argv",
        ["evals.run", "--replay", str(replay_file), "--dataset", "golden_v1", "--gate"],
    )
    await eval_run_mod.main()

    monkeypatch.setattr(
        eval_run_mod,
        "replay_eval_results",
        AsyncMock(
            return_value=(
                [failing_row],
                aggregate_metrics_by_split([failing_row]),
                "dev",
                "full",
                "test-replay",
            )
        ),
    )
    with pytest.raises(SystemExit) as exc_info:
        await eval_run_mod.main()
    assert exc_info.value.code == 1
