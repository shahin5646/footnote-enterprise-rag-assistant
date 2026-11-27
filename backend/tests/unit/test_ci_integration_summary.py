"""Unit tests for dynamic Integration Step Summary generation.

Validates that every row's status (PASS/FAIL/SKIPPED) and metrics in
format_integration_summary and format_recall_summary are strictly computed
from test results and cannot emit false passes.
"""

from tests.integration.test_ci_fixture_retrieval import (
    format_integration_summary,
    format_recall_summary,
    get_fixture_chunk_counts,
)


def test_integration_summary_nominal_passes() -> None:
    """When all checks pass, all 5 rows display PASS and correct counts."""
    exp_total, exp_aapl, exp_amzn = get_fixture_chunk_counts()
    md = format_integration_summary(
        total_chunks=exp_total,
        aapl_chunks=exp_aapl,
        amzn_chunks=exp_amzn,
        rank1_hit=True,
        rank1_dist=0.00001,
        aapl_leaks=0,
        amzn_leaks=0,
        msft_results_count=0,
    )

    # Fixture Chunks Loaded
    assert f"| **Fixture Chunks Loaded** | {exp_total} chunks (AAPL: {exp_aapl}, AMZN: {exp_amzn}) | **PASS** |" in md
    assert "Technology & Consumer Cyclical partitions verified" in md

    # Rank-1 Vector Plumbing
    assert "| **Rank-1 Vector Plumbing** | Distance $\\approx$ 0.0000, Rank 1 return | **PASS** |" in md
    assert "Exact stored chunk vector round-trip" in md

    # AAPL Scope Isolation
    assert "| **AAPL Scope Isolation** | 0 AMZN chunks returned | **PASS** |" in md
    assert "Strict ticker filtering in SQL WHERE" in md

    # AMZN Scope Isolation
    assert "| **AMZN Scope Isolation** | 0 AAPL chunks returned | **PASS** |" in md
    assert "Cross-ticker coverage isolation verified" in md

    # MSFT Scope Isolation
    assert "| **MSFT Scope Isolation** | 0 chunks returned | **PASS** |" in md
    assert "Zero-coverage ticker returns empty sequence" in md


def test_integration_summary_chunk_count_mismatch_fails() -> None:
    """When chunk count deviates (e.g. 450 total), status must be FAIL."""
    md = format_integration_summary(
        total_chunks=450,
        aapl_chunks=185,
        amzn_chunks=265,
        rank1_hit=True,
        rank1_dist=0.0,
        aapl_leaks=0,
        amzn_leaks=0,
        msft_results_count=0,
        expected_total=454,
        expected_aapl=188,
        expected_amzn=266,
    )
    assert "| **Fixture Chunks Loaded** | 450 chunks (AAPL: 185, AMZN: 265) | **FAIL** |" in md
    assert (
        "Mismatch: expected 454 chunks (AAPL: 188, AMZN: 266), got 450 (AAPL: 185, AMZN: 265)" in md
    )


def test_integration_summary_plumbing_distance_failure_fails() -> None:
    """When vector distance is excessive or rank1 is missed, status must be FAIL."""
    exp_total, exp_aapl, exp_amzn = get_fixture_chunk_counts()
    # Subcase A: Rank 1 not hit
    md_miss = format_integration_summary(
        total_chunks=exp_total,
        aapl_chunks=exp_aapl,
        amzn_chunks=exp_amzn,
        rank1_hit=False,
        rank1_dist=0.0,
        aapl_leaks=0,
        amzn_leaks=0,
        msft_results_count=0,
    )
    assert "| **Rank-1 Vector Plumbing** | Rank 1 return failed | **FAIL** |" in md_miss
    assert "Stored chunk vector failed exact rank-1 round trip" in md_miss

    # Subcase B: Distance out of tolerance
    md_dist = format_integration_summary(
        total_chunks=exp_total,
        aapl_chunks=exp_aapl,
        amzn_chunks=exp_amzn,
        rank1_hit=True,
        rank1_dist=0.05,
        aapl_leaks=0,
        amzn_leaks=0,
        msft_results_count=0,
    )
    assert (
        "| **Rank-1 Vector Plumbing** | Distance $\\approx$ 0.0500, Rank 1 return | **FAIL** |" in md_dist
    )


def test_integration_summary_scope_leak_fails() -> None:
    """When a ticker leaks into a foreign scope, status must be FAIL."""
    exp_total, exp_aapl, exp_amzn = get_fixture_chunk_counts()
    # Subcase A: Non-AAPL in AAPL scope
    md_aapl = format_integration_summary(
        total_chunks=exp_total,
        aapl_chunks=exp_aapl,
        amzn_chunks=exp_amzn,
        rank1_hit=True,
        rank1_dist=0.0,
        aapl_leaks=1,
        amzn_leaks=0,
        msft_results_count=0,
    )
    assert "| **AAPL Scope Isolation** | 1 non-AAPL chunks leaked | **FAIL** |" in md_aapl
    assert "Scope isolation breached: 1 non-AAPL chunks returned" in md_aapl

    # Subcase B: AAPL in AMZN scope
    md_amzn = format_integration_summary(
        total_chunks=exp_total,
        aapl_chunks=exp_aapl,
        amzn_chunks=exp_amzn,
        rank1_hit=True,
        rank1_dist=0.0,
        aapl_leaks=0,
        amzn_leaks=3,
        msft_results_count=0,
    )
    assert "| **AMZN Scope Isolation** | 3 AAPL chunks leaked | **FAIL** |" in md_amzn
    assert "Cross-scope leak: 3 AAPL chunks returned in AMZN scope" in md_amzn

    # Subcase C: Zero-coverage leak (MSFT)
    md_msft = format_integration_summary(
        total_chunks=exp_total,
        aapl_chunks=exp_aapl,
        amzn_chunks=exp_amzn,
        rank1_hit=True,
        rank1_dist=0.0,
        aapl_leaks=0,
        amzn_leaks=0,
        msft_results_count=2,
    )
    assert "| **MSFT Scope Isolation** | 2 chunks leaked | **FAIL** |" in md_msft
    assert "Zero-coverage leak: 2 chunks returned" in md_msft


def test_recall_summary_dynamic_computation() -> None:
    """format_recall_summary computes status from recall values or records skipped state."""
    # Skipped subcase
    md_skipped = format_recall_summary(skipped=True)
    assert "| **Recall@1 / @3 / @5** | [Pending top-up] | **SKIPPED** |" in md_skipped

    # Nominal passing subcase: R@1 INFO, R@3 PASS (floor 100%), R@5 PASS (floor 100%)
    md_pass = format_recall_summary(recall_1=0.333, recall_3=1.0, recall_5=1.0)
    assert md_pass.startswith("| **Recall@1** | 33.3% | **INFO** | Baseline measurement (n=3) |")
    assert "| **Recall@3** | 100.0% | **PASS** | Floor 100% (3/3); gold chunk in top-3 results |" in md_pass
    assert "| **Recall@5** | 100.0% | **PASS** | Floor 100% (3/3); gold chunk in top-5 results |" in md_pass

    # Regression failure subcase: R@3 and R@5 miss the 100% floor
    md_fail = format_recall_summary(recall_1=0.333, recall_3=0.667, recall_5=0.667)
    assert "| **Recall@1** | 33.3% | **INFO** |" in md_fail
    assert "| **Recall@3** | 66.7% | **FAIL** | Regression: missed top-3 floor |" in md_fail
    assert "| **Recall@5** | 66.7% | **FAIL** | Regression: missed top-5 floor |" in md_fail


def test_backend_summary_emits_info_for_recall_never_pass() -> None:
    """Backend job runs no database and no retrieval, so it must display INFO / 'see Integration job' and never PASS."""
    import sys
    from pathlib import Path

    repo_root = Path(__file__).resolve().parent.parent.parent.parent
    sys.path.insert(0, str(repo_root / "backend"))
    from scripts.ci_tier1_summary import format_tier1_backend_summary

    mock_results = {
        "guard_passed": True,
        "guard_errors": [],
        "ingestion_files_count": 4,
        "pos_count": 3,
        "pos_passed": 3,
        "neg_count": 3,
        "neg_passed": 3,
        "faithfulness_pct": 100.0,
    }
    md = format_tier1_backend_summary(mock_results)

    # Must be INFO with 'see Integration job', never PASS in Backend summary
    assert (
        "| **Recall@1** | [Integration job] | **INFO** | Baseline measurement (n=3); see Integration job |"
        in md
    )
    assert (
        "| **Recall@3** | [Integration job] | **INFO** | Floor 100% (3/3); see Integration job |"
        in md
    )
    assert (
        "| **Recall@5** | [Integration job] | **INFO** | Floor 100% (3/3); see Integration job |"
        in md
    )
    assert "| **Recall@3** | [Integration job] | **PASS** |" not in md
    assert "| **Recall@5** | [Integration job] | **PASS** |" not in md
