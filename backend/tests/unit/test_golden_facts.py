"""Unit tests for reference facts verification against golden_v0.yaml."""

from app.grounding.numbers import verify_golden_g01_facts


def test_golden_g01_complete_answer_passes() -> None:
    """An answer containing both years, sales figures, and change percentage passes."""
    answer = (
        "iPhone net sales were $209,586 million in fiscal 2025, up 4% from $201,183 million in fiscal 2024. "
        "The increase was driven by higher net sales of Pro models."
    )
    res = verify_golden_g01_facts(answer)
    assert res.is_valid is True
    assert len(res.missing_facts) == 0


def test_golden_g01_missing_year_fails() -> None:
    """An answer omitting fiscal 2024 is flagged."""
    answer = "iPhone net sales reached $209,586 million in fiscal 2025."
    res = verify_golden_g01_facts(answer)
    assert res.is_valid is False
    assert any("201,183" in f for f in res.missing_facts)


def test_golden_g01_missing_change_fails() -> None:
    """An answer omitting the change metric is flagged."""
    answer = "iPhone net sales were $209,586 million in fiscal 2025 and $201,183 million in fiscal 2024."
    res = verify_golden_g01_facts(answer)
    assert res.is_valid is False
    assert any("4%" in f for f in res.missing_facts)
