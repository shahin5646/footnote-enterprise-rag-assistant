"""Unit tests for M6 B12 trajectory evaluation (precision, recall, CIs, tool-failure cases)."""

from __future__ import annotations

import pytest

from evals.trajectory import evaluate_multifiling_trajectories, run_tool_failure_suite


def test_b12_multifiling_trajectories_cover_20_plus_and_splits() -> None:
    per_item, summaries = evaluate_multifiling_trajectories(dataset="golden_v1")
    assert len(per_item) >= 20
    assert "dev" in summaries
    assert "heldout" in summaries
    assert "all" in summaries
    assert summaries["dev"].micro_recall >= 0.90
    assert summaries["all"].micro_recall >= 0.90
    # Verify Wilson confidence intervals are well-formed [0, 1] intervals.
    for summary in summaries.values():
        assert 0.0 <= summary.micro_precision_ci[0] <= summary.micro_precision <= summary.micro_precision_ci[1] <= 1.0
        assert 0.0 <= summary.micro_recall_ci[0] <= summary.micro_recall <= summary.micro_recall_ci[1] <= 1.0
        assert 0.0 <= summary.exact_plan_ci[0] <= summary.exact_plan_rate <= summary.exact_plan_ci[1] <= 1.0


@pytest.mark.asyncio
async def test_b12_tool_failure_fault_injection_suite_all_pass() -> None:
    cases = await run_tool_failure_suite()
    assert len(cases) == 6
    assert all(c.passed for c in cases), [c for c in cases if not c.passed]
