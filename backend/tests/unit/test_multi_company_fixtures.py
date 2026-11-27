"""Unit tests across all five company fixtures (AAPL, AMZN, GOOGL, MSFT, NVDA).

Verifies:
1. test_chunk_missing_metadata_rejected (Architecture §7a non-negotiable rule)
2. test_vector_version_isolation (deterministic v1 vs v2 namespace isolation)
3. test_hidden_xbrl_header_not_ingested (inline-XBRL header / hidden tag exclusion)
"""

from pathlib import Path

import pytest

from app.ingestion.chunker import (
    compute_chunk_id,
    validate_chunk_metadata,
)
from app.ingestion.parser import clean_html_text, parse_10k_html

FIXTURES_DIR = Path(__file__).resolve().parent.parent / "fixtures"

COMPANY_FIXTURES = [
    {
        "ticker": "AAPL",
        "accession": "0000320193-25-000079",
        "company_name": "Apple Inc.",
        "fiscal_year": 2025,
        "fixture_file": "apple_10k_page42_fixture.html",
    },
    {
        "ticker": "AMZN",
        "accession": "0001018724-25-000004",
        "company_name": "Amazon.com, Inc.",
        "fiscal_year": 2024,
        "fixture_file": "amzn_10k_page25_fixture.html",
    },
    {
        "ticker": "GOOGL",
        "accession": "0001652044-24-000022",
        "company_name": "Alphabet Inc.",
        "fiscal_year": 2023,
        "fixture_file": "googl_10k_page35_fixture.html",
    },
    {
        "ticker": "MSFT",
        "accession": "0000950170-22-000796",
        "company_name": "Microsoft Corporation",
        "fiscal_year": 2022,
        "fixture_file": "msft_10k_fy2022_page2_fixture.html",
    },
    {
        "ticker": "NVDA",
        "accession": "0001045810-25-000023",
        "company_name": "NVIDIA Corporation",
        "fiscal_year": 2025,
        "fixture_file": "nvda_10k_page80_fixture.html",
    },
]

REQUIRED_METADATA_KEYS = [
    "source_url",
    "title",
    "section_path",
    "printed_page",
    "accession",
    "content_hash",
    "period_end",
    "filing_date",
    "form",
    "language",
]


@pytest.mark.parametrize("company", COMPANY_FIXTURES, ids=[c["ticker"] for c in COMPANY_FIXTURES])
def test_chunk_missing_metadata_rejected(company: dict) -> None:
    """Ensure any chunk missing a required metadata field is rejected with ValueError.

    Architecture §7a non-negotiable rule:
    'Required metadata; a chunk missing any field is rejected'
    """
    valid_metadata = {
        "source_url": f"https://www.sec.gov/Archives/edgar/data/0/{company['accession']}.htm",
        "title": f"{company['company_name']} Form 10-K FY{company['fiscal_year']}",
        "section_path": "Item 7",
        "printed_page": 25,
        "accession": company["accession"],
        "content_hash": "a" * 64,
        "period_end": f"Dec 31, {company['fiscal_year']}",
        "filing_date": f"{company['fiscal_year'] + 1}-02-15",
        "form": "10-K",
        "language": "en",
    }

    # Baseline valid metadata must pass
    validate_chunk_metadata(valid_metadata)

    # Test each required field missing
    for key in REQUIRED_METADATA_KEYS:
        # 1. Key omitted entirely
        missing_dict = {k: v for k, v in valid_metadata.items() if k != key}
        with pytest.raises(ValueError, match=f"missing or empty required field '{key}'"):
            validate_chunk_metadata(missing_dict)

        # 2. Key set to None
        none_dict = dict(valid_metadata)
        none_dict[key] = None
        with pytest.raises(ValueError, match=f"missing or empty required field '{key}'"):
            validate_chunk_metadata(none_dict)

        # 3. Key set to empty string
        empty_dict = dict(valid_metadata)
        empty_dict[key] = "   "
        with pytest.raises(ValueError, match=f"missing or empty required field '{key}'"):
            validate_chunk_metadata(empty_dict)


def test_vector_version_isolation() -> None:
    """Ensure v1 and v2 chunk IDs and vector hashes are deterministically isolated.

    Prevents collision between chunking versions (e.g. Phase 2 v1 vs Phase 3 v2) across all 5 companies.
    """
    all_v1_ids = set()
    all_v2_ids = set()

    for company in COMPANY_FIXTURES:
        acc = company["accession"]
        for page_idx in [1, 25]:
            for chunk_idx in [0, 1]:
                id_v1 = compute_chunk_id(
                    acc, page_index=page_idx, chunk_index_in_page=chunk_idx, version="v1"
                )
                id_v2 = compute_chunk_id(
                    acc, page_index=page_idx, chunk_index_in_page=chunk_idx, version="v2"
                )

                assert id_v1.startswith("c_v1_"), f"Expected c_v1_ prefix: {id_v1}"
                assert id_v2.startswith("c_v2_"), f"Expected c_v2_ prefix: {id_v2}"
                assert id_v1 != id_v2, f"Collision between v1 and v2 IDs: {id_v1} == {id_v2}"

                # Inner hash digests must differ due to version in raw_key
                digest_v1 = id_v1.split("_")[2]
                digest_v2 = id_v2.split("_")[2]
                assert digest_v1 != digest_v2, f"Digest collision: {digest_v1} == {digest_v2}"

                all_v1_ids.add(id_v1)
                all_v2_ids.add(id_v2)

    # Across all companies, pages, and chunks, v1 and v2 namespaces must be completely disjoint
    assert len(all_v1_ids) == len(COMPANY_FIXTURES) * 4
    assert len(all_v2_ids) == len(COMPANY_FIXTURES) * 4
    assert all_v1_ids.isdisjoint(all_v2_ids)


@pytest.mark.parametrize("company", COMPANY_FIXTURES, ids=[c["ticker"] for c in COMPANY_FIXTURES])
def test_hidden_xbrl_header_not_ingested(company: dict) -> None:
    """Ensure inline-XBRL <ix:header> and <ix:hidden> tags are completely excluded from ingestion.

    Tested against all five company HTML fixtures.
    """
    ticker = company["ticker"]
    fixture_path = FIXTURES_DIR / company["fixture_file"]
    assert fixture_path.is_file(), f"Fixture file not found: {fixture_path}"

    fixture_content = fixture_path.read_text(encoding="utf-8")

    # Inject hidden XBRL block into the fixture HTML
    secret_fact_name = f"http://fasb.org/us-gaap/2025#SecretXBRLFact_{ticker}"
    secret_fact_val = f"secret_value_{ticker}_xyz987"
    hidden_text = f"HiddenUnusedData_{ticker}_456"

    injected_html = f"""
    <html>
      <head><title>{company["company_name"]} Test</title></head>
      <body>
        <ix:header>
          <div style="display:none">
            {secret_fact_name} {secret_fact_val}
          </div>
        </ix:header>
        <ix:hidden>
          <div>{hidden_text}</div>
        </ix:hidden>
        {fixture_content}
      </body>
    </html>
    """

    # 1. Clean HTML text check
    cleaned = clean_html_text(injected_html)
    assert secret_fact_name not in cleaned
    assert secret_fact_val not in cleaned
    assert hidden_text not in cleaned
    assert "<ix:header" not in cleaned
    assert "<ix:hidden" not in cleaned

    # 2. Parsed pages and elements check
    pages = parse_10k_html(injected_html)
    assert len(pages) > 0, f"Expected parsed pages for {ticker}"

    for page in pages:
        for elem in page.elements:
            assert secret_fact_name not in elem.content
            assert secret_fact_val not in elem.content
            assert hidden_text not in elem.content
            if elem.raw_rows:
                for row in elem.raw_rows:
                    for cell in row:
                        assert secret_fact_name not in cell
                        assert secret_fact_val not in cell
                        assert hidden_text not in cell
