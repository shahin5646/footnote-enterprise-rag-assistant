"""Unit test verifying that compute_recall_at_k enforces accession matching."""

import pytest

from evals.metrics import compute_recall_at_k


class MockChunk:
    def __init__(self, ticker: str, page: int, accession: str):
        self.company_ticker = ticker
        self.printed_page = page
        self.metadata_ = {"accession": accession}


def test_same_ticker_and_page_different_accession_is_miss():
    """Verify that a retrieved chunk with matching ticker and page but wrong accession is a MISS."""
    gold_evidence = [
        {
            "filing": "aapl_fy2025",
            "ticker": "AAPL",
            "accession": "0000320193-25-000079",
            "primary_page": 23,
            "acceptable_pages": [23],
        }
    ]
    ingested_filings = {"aapl_fy2025"}

    # Chunk with same ticker ("AAPL") and same printed_page (23), but from AAPL FY2021 accession
    wrong_accession_chunk = MockChunk(
        ticker="AAPL",
        page=23,
        accession="0000320193-21-000105",
    )

    status, recalls = compute_recall_at_k(
        retrieved_chunks=[wrong_accession_chunk],
        gold_evidence=gold_evidence,
        ingested_filings=ingested_filings,
        k_values=(1, 3, 5),
    )

    assert status == "evaluable"
    assert recalls[1] == 0.0, f"Expected Recall@1 to be 0.0 (miss), got {recalls[1]}"
    assert recalls[3] == 0.0
    assert recalls[5] == 0.0


def test_same_ticker_and_page_matching_accession_is_hit():
    """Verify that a retrieved chunk with matching ticker, page, AND accession is a HIT."""
    gold_evidence = [
        {
            "filing": "aapl_fy2025",
            "ticker": "AAPL",
            "accession": "0000320193-25-000079",
            "primary_page": 23,
            "acceptable_pages": [23],
        }
    ]
    ingested_filings = {"aapl_fy2025"}

    matching_chunk = MockChunk(
        ticker="AAPL",
        page=23,
        accession="0000320193-25-000079",
    )

    status, recalls = compute_recall_at_k(
        retrieved_chunks=[matching_chunk],
        gold_evidence=gold_evidence,
        ingested_filings=ingested_filings,
        k_values=(1, 3, 5),
    )

    assert status == "evaluable"
    assert recalls[1] == 1.0, f"Expected Recall@1 to be 1.0 (hit), got {recalls[1]}"
    assert recalls[3] == 1.0
    assert recalls[5] == 1.0


def test_compute_recall_at_k_raises_on_missing_accession():
    """Verify compute_recall_at_k raises ValueError when evaluable evidence lacks accession."""
    gold_evidence = [
        {
            "filing": "aapl_fy2025",
            "ticker": "AAPL",
            "primary_page": 23,
            "acceptable_pages": [23],
        }
    ]
    matching_chunk = MockChunk(
        ticker="AAPL",
        page=23,
        accession="0000320193-25-000079",
    )
    with pytest.raises(ValueError, match="missing required accession"):
        compute_recall_at_k(
            retrieved_chunks=[matching_chunk],
            gold_evidence=gold_evidence,
            ingested_filings={"aapl_fy2025"},
            k_values=(1, 3, 5),
        )


def test_fy23_page23_must_not_match_fy24_page23_only_targets():
    """Verify that AAPL FY23 page 23 does NOT match targets specifying FY24 page 23 only.

    Accession and page must be evaluated as strict pairs, not separate sets.
    """
    gold_evidence = [
        {
            "filing": "aapl_fy2024",
            "ticker": "AAPL",
            "accession": "0000320193-24-000123",
            "primary_page": 23,
            "acceptable_pages": [23],
        }
    ]
    # Retrieved chunk is from FY23 with page 23 (accession mismatch)
    fy23_p23_chunk = MockChunk(
        ticker="AAPL",
        page=23,
        accession="0000320193-23-000106",
    )
    status, recalls = compute_recall_at_k(
        retrieved_chunks=[fy23_p23_chunk],
        gold_evidence=gold_evidence,
        ingested_filings={"aapl_fy2024"},
        k_values=(1, 3, 5),
    )
    assert status == "evaluable"
    assert recalls[1] == 0.0, "FY23 page 23 must NOT match FY24 page 23-only target"
    assert recalls[3] == 0.0
    assert recalls[5] == 0.0


def test_g11_also_acceptable_aapl_fy24_page23_counts_as_hit():
    """Verify G11 evidence matcher:

    - AAPL FY24 page 23 (also_acceptable) COUNTS AS A HIT.
    - AAPL FY23 page 22 (primary) COUNTS AS A HIT.
    - AAPL FY23 page 23 (wrong page in FY23) is a MISS.
    """
    g11_evidence = [
        {
            "ticker": "AAPL",
            "filing": "aapl_fy2023",
            "accession": "0000320193-23-000106",
            "primary_page": 22,
            "acceptable_pages": [22],
            "also_acceptable": [
                {
                    "filing": "aapl_fy2024",
                    "accession": "0000320193-24-000123",
                    "acceptable_pages": [23],
                }
            ],
        }
    ]
    ingested = {"aapl_fy2023", "aapl_fy2024"}

    # 1. AAPL FY24 p.23 -> Hit
    chunk_fy24_p23 = MockChunk("AAPL", 23, "0000320193-24-000123")
    _, rec_fy24_p23 = compute_recall_at_k([chunk_fy24_p23], g11_evidence, ingested, (1,))
    assert rec_fy24_p23[1] == 1.0, "G11: AAPL FY24 p.23 must count as a hit"

    # 2. AAPL FY23 p.22 -> Hit
    chunk_fy23_p22 = MockChunk("AAPL", 22, "0000320193-23-000106")
    _, rec_fy23_p22 = compute_recall_at_k([chunk_fy23_p22], g11_evidence, ingested, (1,))
    assert rec_fy23_p22[1] == 1.0, "G11: AAPL FY23 p.22 must count as a hit"

    # 3. AAPL FY23 p.23 -> Miss (p.23 is only acceptable in FY24, not FY23)
    chunk_fy23_p23 = MockChunk("AAPL", 23, "0000320193-23-000106")
    _, rec_fy23_p23 = compute_recall_at_k([chunk_fy23_p23], g11_evidence, ingested, (1,))
    assert rec_fy23_p23[1] == 0.0, "G11: AAPL FY23 p.23 must be a miss"


def test_multi_evidence_requires_all_filings():
    """Multi-evidence rule: every evidence item must be satisfied for a hit."""
    g16_evidence = [
        {
            "ticker": "AAPL",
            "filing": "aapl_fy2021",
            "accession": "0000320193-21-000105",
            "primary_page": 21,
            "acceptable_pages": [21, 37],
        },
        {
            "ticker": "AAPL",
            "filing": "aapl_fy2025",
            "accession": "0000320193-25-000079",
            "primary_page": 23,
            "acceptable_pages": [23, 36],
        },
    ]
    ingested = {"aapl_fy2021", "aapl_fy2025"}

    # Retrieving only FY25 p.23 (partial) must be a MISS at all k
    chunk_fy25 = MockChunk("AAPL", 23, "0000320193-25-000079")
    _, rec_partial = compute_recall_at_k([chunk_fy25], g16_evidence, ingested, (1, 3, 5))
    assert rec_partial[1] == 0.0
    assert rec_partial[3] == 0.0
    assert rec_partial[5] == 0.0

    # Retrieving both FY25 p.23 and FY21 p.21 satisfies all evidence items
    chunk_fy21 = MockChunk("AAPL", 21, "0000320193-21-000105")
    _, rec_full = compute_recall_at_k([chunk_fy25, chunk_fy21], g16_evidence, ingested, (1, 3))
    assert rec_full[1] == 0.0  # only 1 chunk in top 1, cannot satisfy 2 filings
    assert rec_full[3] == 1.0  # both filings satisfied in top 2
