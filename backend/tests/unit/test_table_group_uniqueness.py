"""Unit tests for table_group uniqueness and front-matter collision prevention (Phase 2 Prep A)."""

from __future__ import annotations

import uuid

from app.ingestion.chunker import create_chunks_from_pages
from app.ingestion.parser import ParsedElement, ParsedPage


def test_table_group_uniqueness_across_filings_and_front_matter():
    """Verify table_group includes accession and page_index, and never collides across filings or front matter."""
    # Create two pages for Apple: page 0 (front matter) and page 44 (financial statements)
    aapl_pages = [
        ParsedPage(
            page_index=0,
            printed_page=0,
            section="Cover",
            elements=[
                ParsedElement(kind="table", header="Header", content="Apple Cover Table Content 1", raw_rows=[["Col1", "Col2"], ["Val1", "Val2"]]),
                ParsedElement(kind="table", header="Header", content="Apple Cover Table Content 2", raw_rows=[["A", "B"], ["1", "2"]]),
            ],
        ),
        ParsedPage(
            page_index=1,
            printed_page=0,
            section="Cover",
            elements=[
                ParsedElement(kind="table", header="Header", content="Apple Front Matter Page 1 Table", raw_rows=[["Col1", "Col2"], ["Val1", "Val2"]]),
            ],
        ),
        ParsedPage(
            page_index=44,
            printed_page=44,
            section="Item 8",
            elements=[
                ParsedElement(kind="table", header="Header", content="Apple Page 44 Table", raw_rows=[["Term Debt", "Maturity"], ["2026", "$1,000"]]),
            ],
        ),
    ]

    # Create matching pages for NVIDIA with identical printed page numbers (0 and 44)
    nvda_pages = [
        ParsedPage(
            page_index=0,
            printed_page=0,
            section="Cover",
            elements=[
                ParsedElement(kind="table", header="Header", content="NVIDIA Cover Table Content", raw_rows=[["Col1", "Col2"], ["Val1", "Val2"]]),
            ],
        ),
        ParsedPage(
            page_index=44,
            printed_page=44,
            section="Item 8",
            elements=[
                ParsedElement(kind="table", header="Header", content="NVIDIA Page 44 Table", raw_rows=[["Term Debt", "Maturity"], ["2026", "$1,000"]]),
            ],
        ),
    ]

    aapl_accession = "0000320193-25-000079"
    nvda_accession = "0001045810-25-000023"

    aapl_chunks = create_chunks_from_pages(
        pages=aapl_pages,
        filing_id=uuid.uuid4(),
        company_ticker="AAPL",
        company_name="Apple Inc.",
        sector="Technology",
        fiscal_year=2025,
        period_end_str="Sep 28, 2025",
        filing_date_str="2025-10-31",
        accession=aapl_accession,
        content_hash="hash_aapl",
        source_url="https://sec.gov",
    )

    nvda_chunks = create_chunks_from_pages(
        pages=nvda_pages,
        filing_id=uuid.uuid4(),
        company_ticker="NVDA",
        company_name="NVIDIA Corporation",
        sector="Technology",
        fiscal_year=2025,
        period_end_str="Jan 26, 2025",
        filing_date_str="2025-02-26",
        accession=nvda_accession,
        content_hash="hash_nvda",
        source_url="https://sec.gov",
    )

    aapl_table_groups = [c.table_group for c in aapl_chunks if c.kind == "table"]
    nvda_table_groups = [c.table_group for c in nvda_chunks if c.kind == "table"]

    # 1. table_group must be non-None and <= 64 chars (database schema constraint)
    for tg in aapl_table_groups + nvda_table_groups:
        assert tg is not None
        assert len(tg) <= 64, f"table_group '{tg}' exceeds 64 chars (len={len(tg)})"

    # 2. Accession and page_index must be embedded in table_group
    for tg in aapl_table_groups:
        assert tg is not None
        assert aapl_accession in tg
        assert "_p" in tg

    for tg in nvda_table_groups:
        assert tg is not None
        assert nvda_accession in tg
        assert "_p" in tg

    # 3. Two different filings must NEVER share a table_group key
    intersection = set(aapl_table_groups).intersection(set(nvda_table_groups))
    assert len(intersection) == 0, f"Colliding table_group keys across filings: {intersection}"

    # 4. Within AAPL, front-matter page 0 tables must have unique group keys
    assert len(aapl_table_groups) == len(set(aapl_table_groups)), "Duplicate table_group keys within AAPL"

    # Specifically verify the two tables on the same physical page 0 have distinct group keys
    p0_tables = [c.table_group for c in aapl_chunks if c.printed_page == 0 and c.table_group is not None and "_p0_" in c.table_group]
    assert len(p0_tables) == 2
    assert p0_tables[0] != p0_tables[1]


def test_multipart_table_shares_single_table_group_and_neighbour_differs():
    """Verify that a synthetic table exceeding MAX_CHUNK_CHARS gives all parts ONE table_group,
    and a neighbouring table on the same page receives a distinct table_group."""
    # Construct a synthetic table exceeding MAX_CHUNK_CHARS (4,000 chars)
    header = ["Metric", "2025", "2024", "2023", "2022", "2021", "Description and Accounting Notes"]
    rows = [header]
    for i in range(80):
        rows.append([
            f"Item {i}",
            f"${i * 10}",
            f"${i * 9}",
            f"${i * 8}",
            f"${i * 7}",
            f"${i * 6}",
            f"Note explaining detailed variance and accounting treatment for line item {i}",
        ])

    table_content = "\n".join([" | ".join(r) for r in rows])
    assert len(table_content) > 4000, f"Table length {len(table_content)} must exceed MAX_CHUNK_CHARS"

    # Neighbouring small table on the same page
    neighbour_rows = [["Segment", "Revenue"], ["Services", "$500"], ["Products", "$1,000"]]
    neighbour_content = "\n".join([" | ".join(r) for r in neighbour_rows])

    page = ParsedPage(
        page_index=15,
        printed_page=15,
        section="Item 8",
        elements=[
            ParsedElement(kind="table", header="Large Financial Table", content=table_content, raw_rows=rows),
            ParsedElement(kind="table", header="Neighbour Small Table", content=neighbour_content, raw_rows=neighbour_rows),
        ],
    )

    accession = "0000320193-25-000079"
    chunks = create_chunks_from_pages(
        pages=[page],
        filing_id=uuid.uuid4(),
        company_ticker="AAPL",
        company_name="Apple Inc.",
        sector="Technology",
        fiscal_year=2025,
        period_end_str="Sep 27, 2025",
        filing_date_str="2025-10-31",
        accession=accession,
        content_hash="hash_multi",
        source_url="https://sec.gov",
    )

    table_chunks = [c for c in chunks if c.kind == "table"]
    # Large table should be split into multiple parts
    large_table_parts = [c for c in table_chunks if "Item " in c.text]
    neighbour_parts = [c for c in table_chunks if "Segment" in c.text]

    assert len(large_table_parts) >= 2, f"Expected large table to split into >= 2 parts, got {len(large_table_parts)}"
    assert len(neighbour_parts) == 1, f"Expected neighbour table to be single part, got {len(neighbour_parts)}"

    # 1. All parts of the large table must share ONE exact table_group
    large_tgs = {c.table_group for c in large_table_parts}
    assert len(large_tgs) == 1, f"Large table parts have multiple table_groups: {large_tgs}"
    large_tg = next(iter(large_tgs))
    assert large_tg is not None

    # 2. Sequential table_parts must increment: 1, 2, ...
    parts_seq = [c.table_part for c in large_table_parts]
    assert parts_seq == list(range(1, len(large_table_parts) + 1))

    # 3. Neighbouring table must have a DIFFERENT table_group
    neighbour_tg = neighbour_parts[0].table_group
    assert neighbour_tg is not None
    assert neighbour_tg != large_tg, f"Neighbour table collided on table_group with large table: {neighbour_tg}"

    # 4. Length <= 64 chars
    assert len(large_tg) <= 64
    assert len(neighbour_tg) <= 64

