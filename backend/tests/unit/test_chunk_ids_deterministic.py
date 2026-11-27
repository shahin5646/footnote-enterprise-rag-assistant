import uuid

import pytest

from app.ingestion.chunker import (
    CHUNKER_VERSION,
    compute_chunk_id,
    create_chunks_from_pages,
    validate_chunk_metadata,
)
from app.ingestion.parser import ParsedElement, ParsedPage


def test_chunk_ids_deterministic() -> None:
    """Verify that chunk IDs are strictly deterministic given identical inputs."""
    accession = "0000320193-25-000079"
    page = 23
    idx = 1

    id1 = compute_chunk_id(accession, page, idx, CHUNKER_VERSION)
    id2 = compute_chunk_id(accession, page, idx, CHUNKER_VERSION)

    assert id1 == id2
    assert id1.startswith(f"c_{CHUNKER_VERSION}_")

    # Different page or index yields different IDs
    id3 = compute_chunk_id(accession, page + 1, idx, CHUNKER_VERSION)
    assert id1 != id3


def test_full_page_chunking_deterministic() -> None:
    """Verify that create_chunks_from_pages produces identical chunk IDs and counts on two runs."""
    filing_id = uuid.uuid4()
    pages = [
        ParsedPage(
            page_index=1,
            printed_page=1,
            section="Item 1",
            elements=[
                ParsedElement(
                    kind="text",
                    header="Item 1 Text",
                    content="Apple designs, manufactures and markets smartphones, personal computers, tablets.",
                ),
                ParsedElement(
                    kind="table",
                    header="Item 1 Table",
                    content="Product | Sales\niPhone | $200,000",
                    raw_rows=[["Product", "Sales"], ["iPhone", "$200,000"]],
                ),
            ],
        )
    ]

    run1 = create_chunks_from_pages(
        pages, filing_id, "AAPL", "Apple Inc.", "Technology", 2025, "Sep 27, 2025", "2025-10-31",
        "0000320193-25-000079", "hash123", "https://sec.gov"
    )
    run2 = create_chunks_from_pages(
        pages, filing_id, "AAPL", "Apple Inc.", "Technology", 2025, "Sep 27, 2025", "2025-10-31",
        "0000320193-25-000079", "hash123", "https://sec.gov"
    )

    assert len(run1) == len(run2)
    assert [c.id for c in run1] == [c.id for c in run2]
    assert [c.text for c in run1] == [c.text for c in run2]


def test_chunk_missing_metadata_rejected() -> None:
    """Non-negotiable rule §7a: missing any required metadata field raises ValueError."""
    valid_meta = {
        "source_url": "https://sec.gov",
        "title": "Apple 10-K",
        "section_path": "Item 1",
        "printed_page": 1,
        "accession": "0000320193-25-000079",
        "content_hash": "abc",
        "period_end": "2025-09-27",
        "filing_date": "2025-10-31",
        "form": "10-K",
        "language": "en",
    }

    # Valid passes
    validate_chunk_metadata(valid_meta)

    # Missing source_url raises ValueError
    invalid = valid_meta.copy()
    del invalid["source_url"]
    with pytest.raises(ValueError, match="source_url"):
        validate_chunk_metadata(invalid)

    # Empty string raises ValueError
    invalid_empty = valid_meta.copy()
    invalid_empty["section_path"] = "  "
    with pytest.raises(ValueError, match="section_path"):
        validate_chunk_metadata(invalid_empty)
