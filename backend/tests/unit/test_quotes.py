"""Unit tests for verbatim quote grounding check."""

from app.grounding.quotes import verify_verbatim_quotes


def test_no_quotes_passes() -> None:
    """Answers without quotes pass verification vacuously."""
    answer = "iPhone net sales rose 4% to $209,586 million in fiscal 2025."
    passage = "iPhone net sales: $209,586 in 2025, up 4%."
    res = verify_verbatim_quotes(answer, [passage])
    assert res.is_valid is True
    assert len(res.quotes_found) == 0


def test_verbatim_quote_passes() -> None:
    """An exact verbatim quote from a passage passes."""
    answer = 'The filing explains that sales grew due to "higher net sales of Pro models" in 2025.'
    passage = "iPhone net sales increased during 2025 compared to 2024 due to higher net sales of Pro models."
    res = verify_verbatim_quotes(answer, [passage])
    assert res.is_valid is True
    assert res.quotes_found == ["higher net sales of Pro models"]
    assert len(res.unverified_quotes) == 0


def test_hallucinated_quote_flagged() -> None:
    """A fabricated quote not present verbatim in any passage is flagged."""
    answer = 'The company stated that "demand for iPhones reached record unheralded heights" in 2025.'
    passage = "iPhone net sales increased during 2025 compared to 2024 due to higher net sales of Pro models."
    res = verify_verbatim_quotes(answer, [passage])
    assert res.is_valid is False
    assert "demand for iPhones reached record unheralded heights" in res.unverified_quotes
