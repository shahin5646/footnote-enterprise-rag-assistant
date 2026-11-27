"""Unit tests for metadata citation builder (Condition 4)."""

from app.grounding.citations import (
    format_citation,
    format_citation_from_chunk,
    resolve_citations,
)


def test_format_citation_standard() -> None:
    """Standard chunk on page 23 renders formal metadata citation."""
    cit = format_citation(
        company_ticker="AAPL",
        company_name="Apple Inc.",
        form="10-K",
        fiscal_year=2025,
        printed_page=23,
        section="Item 7",
    )
    assert cit == "Apple Inc., 2025 Form 10-K, page 23 (Item 7)"
    assert "page 0" not in cit


def test_no_citation_contains_page_0() -> None:
    """Cover page (printed_page == 0) must cite 'Cover', NEVER 'page 0' or 'p. 0'."""
    cit = format_citation(
        company_ticker="AAPL",
        company_name="Apple Inc.",
        form="10-K",
        fiscal_year=2025,
        printed_page=0,
        section="Cover",
    )
    assert "Cover" in cit
    assert "page 0" not in cit
    assert "p. 0" not in cit
    assert "p.0" not in cit
    assert cit == "Apple Inc., 2025 Form 10-K, Cover (Cover)"


def test_no_citation_contains_negative_page() -> None:
    """Negative or missing page numbers default safely to 'Cover'."""
    cit = format_citation(
        company_ticker="AAPL",
        form="10-K",
        fiscal_year=2025,
        printed_page=-1,
    )
    assert "Cover" in cit
    assert "page 0" not in cit


def test_format_citation_from_chunk_mock() -> None:
    """Citation built from chunk-like mock object."""
    class MockChunk:
        def __init__(self) -> None:
            self.company_ticker = "AAPL"
            self.fiscal_year = 2025
            self.printed_page = 36
            self.section = "Item 8"
            self.metadata_ = {"form": "10-K", "company_name": "Apple Inc."}

    cit = format_citation_from_chunk(MockChunk())
    assert cit == "Apple Inc., 2025 Form 10-K, page 36 (Item 8)"
    assert "page 0" not in cit


def test_resolve_citations() -> None:
    """Resolve [P1] and [P2] tags into ordered list of unique metadata citations."""
    text = "In fiscal 2025, iPhone sales grew 4% [P1]. Total revenue reached $391,035 million [P2]."
    passage_citations = {
        "P1": "Apple Inc., 2025 Form 10-K, page 23 (Item 7)",
        "P2": "Apple Inc., 2025 Form 10-K, page 36 (Item 8)",
    }
    _, unique_citations = resolve_citations(text, passage_citations)
    assert len(unique_citations) == 2
    assert unique_citations[0] == "Apple Inc., 2025 Form 10-K, page 23 (Item 7)"
    assert unique_citations[1] == "Apple Inc., 2025 Form 10-K, page 36 (Item 8)"
