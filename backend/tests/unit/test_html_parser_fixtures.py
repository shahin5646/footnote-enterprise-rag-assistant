"""Fixture tests for HTML parsing: hidden elements, self-closing tags, and lease tables."""

import uuid
from pathlib import Path

from app.ingestion.chunker import create_chunks_from_pages
from app.ingestion.parser import clean_html_text, parse_10k_html


def test_self_closing_display_none_spacer_does_not_swallow_neighbours() -> None:
    """Self-closing <td style="display:none"/> must never swallow following table rows or siblings."""
    html_snippet = """
    <table>
      <tr>
        <td colspan="3" style="display:none"/>
        <td colspan="3" style="display:none"/>
      </tr>
      <tr>
        <td colspan="3">Lease-Related Assets and Liabilities</td>
        <td>$11,205</td>
      </tr>
    </table>
    """
    cleaned = clean_html_text(html_snippet)
    assert "Lease-Related Assets and Liabilities" in cleaned
    assert "$11,205" in cleaned


def test_hidden_element_with_text_excluded() -> None:
    """Hidden elements (<div style='display:none'>, <span style='display: none'>, <ix:header>) are excluded."""
    html_snippet = """
    <div>
      Visible introductory statement.
      <div style="display:none">
        Hidden secret text that must be dropped
      </div>
      <span style="display: none; font-size: 8pt">
        Hidden span text that must be dropped
      </span>
      <div style="visibility:hidden">
        Hidden visibility text that must be dropped
      </div>
      <ix:header>
        <ix:hidden>http://fasb.org/us-gaap/2025#SecretFact</ix:hidden>
      </ix:header>
      Visible concluding statement.
    </div>
    """
    cleaned = clean_html_text(html_snippet)
    assert "Visible introductory statement." in cleaned
    assert "Visible concluding statement." in cleaned
    assert "Hidden secret text" not in cleaned
    assert "Hidden span text" not in cleaned
    assert "Hidden visibility text" not in cleaned
    assert "SecretFact" not in cleaned
    assert "fasb.org" not in cleaned


def test_hidden_div_containing_br() -> None:
    """Hidden div containing <br> tags must be excluded without leaking following content."""
    html_snippet = """
    <div>
      Visible before.
      <div style="display:none">
        Hidden line 1<br>Hidden line 2<br/>Hidden line 3
      </div>
      Visible after.
    </div>
    """
    cleaned = clean_html_text(html_snippet)
    assert "Visible before." in cleaned
    assert "Visible after." in cleaned
    assert "Hidden line 1" not in cleaned
    assert "Hidden line 2" not in cleaned
    assert "Hidden line 3" not in cleaned


def test_nested_hidden_elements() -> None:
    """Nested hidden elements must not prematurely close the outer hidden stack."""
    html_snippet = """
    <div>
      Visible before.
      <div style="display:none">
        Outer hidden start
        <span style="display:none">Inner hidden</span>
        Outer hidden end
      </div>
      Visible after.
    </div>
    """
    cleaned = clean_html_text(html_snippet)
    assert "Visible before." in cleaned
    assert "Visible after." in cleaned
    assert "Outer hidden start" not in cleaned
    assert "Inner hidden" not in cleaned
    assert "Outer hidden end" not in cleaned


def test_unclosed_elements_in_hidden_block() -> None:
    """Unclosed <p> or <td> inside a hidden block must not corrupt following visible elements."""
    html_snippet = """
    <div>
      Visible before.
      <div style="display:none">
        <p>Unclosed paragraph
        <td>Unclosed table cell
      </div>
      Visible after.
    </div>
    """
    cleaned = clean_html_text(html_snippet)
    assert "Visible before." in cleaned
    assert "Visible after." in cleaned
    assert "Unclosed paragraph" not in cleaned
    assert "Unclosed table cell" not in cleaned


def test_lease_table_chunk_present_in_filing() -> None:
    """Note 7 (Leases) table chunk 'Lease-Related Assets and Liabilities' must be present on page 42."""
    fixture_path = Path(__file__).parent.parent / "fixtures" / "apple_10k_page42_fixture.html"
    assert fixture_path.exists(), f"Committed fixture missing: {fixture_path}"

    with open(fixture_path, "r", encoding="utf-8") as f:
        html = f.read()

    pages = parse_10k_html(html, default_section="Item 8")
    chunks = create_chunks_from_pages(
        pages=pages,
        filing_id=uuid.uuid4(),
        company_ticker="AAPL",
        company_name="Apple Inc.",
        sector="Technology",
        fiscal_year=2025,
        period_end_str="Sep 27, 2025",
        filing_date_str="Oct 31, 2025",
        accession="0000320193-25-000079",
        content_hash="test",
        source_url="https://sec.gov",
    )

    table_chunks = [c for c in chunks if c.kind == "table"]
    lease_chunks = [c for c in table_chunks if "Lease-Related Assets and Liabilities" in c.text]

    assert len(lease_chunks) == 1, "Lease-Related table chunk missing from Apple 10-K!"
    lease_chunk = lease_chunks[0]
    assert lease_chunk.printed_page == 42
    assert lease_chunk.section == "Item 8"
    assert "Operating leases" in lease_chunk.text
    assert "$11,205" in lease_chunk.text or "11,205" in lease_chunk.text


def test_apple_10k_mda_section_tagging_pages_23_24_25() -> None:
    """Gross margin (p. 24) and income-tax (p. 25) must be tagged Item 7 (MD&A), ignoring body cross-references."""
    fixture_path = Path(__file__).parent.parent / "fixtures" / "apple_10k_mda_pages21_25_fixture.html"
    assert fixture_path.exists(), f"Committed fixture missing: {fixture_path}"

    with open(fixture_path, "r", encoding="utf-8") as f:
        html = f.read()

    pages = parse_10k_html(html)
    pages_by_num = {p.printed_page: p for p in pages if p.printed_page > 0}

    assert 23 in pages_by_num, "Page 23 missing from MDA fixture"
    assert 24 in pages_by_num, "Page 24 missing from MDA fixture"
    assert 25 in pages_by_num, "Page 25 missing from MDA fixture"

    assert pages_by_num[23].section == "Item 7", f"Page 23 wrong section: {pages_by_num[23].section}"
    assert pages_by_num[24].section == "Item 7", f"Page 24 wrong section: {pages_by_num[24].section} (expected Item 7, not Item 1A)"
    assert pages_by_num[25].section == "Item 7", f"Page 25 wrong section: {pages_by_num[25].section} (expected Item 7, not Item 8)"


def test_net_sales_table_units_metadata_captured_from_preceding_text() -> None:
    """Net sales table on page 23 captures '(dollars in millions)' from preceding text into metadata['units']."""
    fixture_path = Path(__file__).parent.parent / "fixtures" / "apple_10k_mda_pages21_25_fixture.html"
    with open(fixture_path, "r", encoding="utf-8") as f:
        html = f.read()

    pages = parse_10k_html(html, default_section="Item 8")
    chunks = create_chunks_from_pages(
        pages=pages,
        filing_id=uuid.uuid4(),
        company_ticker="AAPL",
        company_name="Apple Inc.",
        sector="Technology",
        fiscal_year=2025,
        period_end_str="Sep 27, 2025",
        filing_date_str="Oct 31, 2025",
        accession="0000320193-25-000079",
        content_hash="test",
        source_url="https://sec.gov",
    )

    table_chunks = [c for c in chunks if c.kind == "table" and "iPhone" in c.text]
    assert len(table_chunks) == 1, "Net sales table chunk missing"
    table_chunk = table_chunks[0]

    assert table_chunk.printed_page == 23
    assert table_chunk.section == "Item 7"
    assert table_chunk.metadata.get("units") == "(dollars in millions)"
    assert "$209,586" in table_chunk.text
    assert "$201,183" in table_chunk.text


def test_negative_number_parentheses_normalization() -> None:
    """Spaced parenthesized negative numbers e.g. '( 76,845 )' are normalized to '(76,845)' in table text."""
    html = """
    <table>
      <tr>
        <td>RSUs vested</td>
        <td>( 76,845 )</td>
        <td>( 15,413 )</td>
      </tr>
    </table>
    """
    from app.ingestion.parser import parse_table_html
    table_text, _rows = parse_table_html(html)
    assert "(76,845)" in table_text
    assert "( 76,845 )" not in table_text
    assert "(15,413)" in table_text
    assert "( 15,413 )" not in table_text


def test_table_of_contents_entries_do_not_set_section_for_later_pages() -> None:
    """Table of Contents containing multiple Item references must not hijack section state."""
    toc_html = """
    <div>
      <h1>Table of Contents</h1>
      <table>
        <tr><td>Item 1. Business</td><td>1</td></tr>
        <tr><td>Item 1A. Risk Factors</td><td>5</td></tr>
        <tr><td>Item 7. Management's Discussion and Analysis</td><td>21</td></tr>
        <tr><td>Item 8. Financial Statements and Supplementary Data</td><td>31</td></tr>
      </table>
    </div>
    <hr style="page-break-after:always"/>
    <div>
      <p>Introductory narrative before any section heading begins.</p>
      <div>Apple Inc. | 2025 Form 10-K | 1</div>
    </div>
    <hr style="page-break-after:always"/>
    <div>
      <h2>Item 1. Business</h2>
      <p>Company operations and segment details.</p>
      <div>Apple Inc. | 2025 Form 10-K | 2</div>
    </div>
    """
    pages = parse_10k_html(toc_html, default_section="Cover")
    assert len(pages) == 3

    # Page 0 (TOC): must remain Cover
    assert pages[0].section == "Cover", f"TOC page hijacked section to {pages[0].section}"

    # Page 1 (Intro before Item 1): must remain Cover
    assert pages[1].section == "Cover", f"Intro page hijacked section to {pages[1].section}"

    # Page 2 (Substantive Item 1 body): transitions to Item 1
    assert pages[2].section == "Item 1", f"Item 1 page failed to set section: {pages[2].section}"


def test_table_of_contents_on_numbered_page_rejected_by_multi_item_filter() -> None:
    """Even if a Table of Contents appears on a page with a printed page number, multi-item match rejects it."""
    toc_numbered_html = """
    <div>
      <h1>Table of Contents</h1>
      <table>
        <tr><td>Item 1. Business</td><td>1</td></tr>
        <tr><td>Item 1A. Risk Factors</td><td>5</td></tr>
        <tr><td>Item 7. Management's Discussion and Analysis</td><td>21</td></tr>
        <tr><td>Item 8. Financial Statements and Supplementary Data</td><td>31</td></tr>
      </table>
      <div>Apple Inc. | 2025 Form 10-K | 1</div>
    </div>
    """
    pages = parse_10k_html(toc_numbered_html, default_section="Cover")
    assert len(pages) == 1
    assert pages[0].section == "Cover", "Numbered TOC page should remain Cover"


def test_consecutive_headings_on_single_page_advance_section() -> None:
    """Substantive page sharing multiple consecutive Item headings (e.g. Items 1B, 1C, 2, 3, 4) must advance section."""
    page_html = """
    <div>
      <h2>Item 1B. Unresolved Staff Comments</h2>
      <p>None.</p>
      <h2>Item 1C. Cybersecurity</h2>
      <p>Risk management, strategy and governance disclosures.</p>
      <h2>Item 2. Properties</h2>
      <p>The Company’s principal corporate offices are located in Cupertino, California.</p>
      <h2>Item 3. Legal Proceedings</h2>
      <p>Digital Markets Act investigations details.</p>
      <h2>Item 4. Mine Safety Disclosures</h2>
      <p>Not applicable.</p>
      <div>Apple Inc. | 2025 Form 10-K | 20</div>
    </div>
    """
    pages = parse_10k_html(page_html, default_section="Item 1A")
    assert len(pages) == 1
    # Page must advance through the consecutive headings to Item 4, not remain stuck at Item 1A
    assert pages[0].section == "Item 4", f"Expected section 'Item 4', got '{pages[0].section}'"


def test_cross_reference_in_body_text_does_not_hijack_section() -> None:
    """Body-text mentions like 'refer to Note in Item 8 as well as Item 7A' must not switch section."""
    from app.ingestion.parser import detect_item_section

    # Case 1: 'as well as Item 7A' in MD&A narrative
    body_text = (
        "Operating expenses increased. Refer to Note 12 in Item 8 as well as "
        "Item 7A Quantitative and Qualitative Disclosures About Market Risk for additional context."
    )
    assert detect_item_section(body_text, "Item 7", printed_page=35) == "Item 7"

    # Case 2: 'in conjunction with “Item 1A. Risk Factors”' in MD&A narrative
    body_text_quotes = (
        "The following discussion should be read in conjunction with “Item 1A. Risk Factors” "
        "and our consolidated financial statements."
    )
    assert detect_item_section(body_text_quotes, "Item 7", printed_page=34) == "Item 7"


def test_kerning_spaces_in_item_headings_match_correctly() -> None:
    """Item headings with kerning/inline font spaces (e.g. MSFT HTML) must still be detected."""
    from app.ingestion.parser import detect_item_section

    # Microsoft Item 1: 'ITEM 1. B USINESS GENERAL'
    assert detect_item_section("PART I ITEM 1. B USINESS GENERAL", "Cover", printed_page=3) == "Item 1"

    # Microsoft Item 1A: 'ITEM 1A. RIS K FACTORS'
    assert detect_item_section("PART I Item 1A ITEM 1A. RIS K FACTORS", "Item 1", printed_page=16) == "Item 1A"

    # Microsoft Item 8: 'ITEM 8. FINANCIAL STATE MENTS AND SUPPLEMENTARY DATA'
    assert (
        detect_item_section(
            "PART II Item 8 ITEM 8. FINANCIAL STATE MENTS AND SUPPLEMENTARY DATA",
            "Item 7",
            printed_page=50,
        )
        == "Item 8"
    )


def test_extract_table_units_with_preceding_large_markup() -> None:
    """Table unit declarations inside table cells must be detected even with verbose HTML styles."""
    from app.ingestion.parser import extract_table_units

    # Table with lots of style tags before (In millions) cell
    table_html = """
    <table style="border-collapse:collapse;width:100%">
      <tr><td style="width:1%"/><td style="width:99%"/></tr>
      <tr><td colspan="2"><span style="font-size:9pt;font-weight:700">Year Ended</span></td></tr>
      <tr><td>Revenue by End Market:</td><td>(In millions)</td></tr>
      <tr><td>Data Center</td><td>$115,186</td></tr>
    </table>
    """
    units = extract_table_units(table_html)
    assert units == "(In millions)"


def test_layout_tables_not_emitted_and_running_toc_stripped() -> None:
    """Navigation/checkbox tables are omitted from table chunks, and running TOC is stripped."""
    from app.ingestion.parser import is_layout_table, parse_table_html

    # Case 1: Running header table
    header_html = "<table><tr><td>Table of Contents</td><td>Alphabet Inc.</td></tr></table>"
    text, rows = parse_table_html(header_html)
    assert is_layout_table(rows, text, printed_page=5) is True

    # Case 2: Checkbox table with no numbers
    cb_html = "<table><tr><td>Large accelerated filer</td><td>☒</td><td>Accelerated filer</td><td>☐</td></tr></table>"
    text_cb, rows_cb = parse_table_html(cb_html)
    assert is_layout_table(rows_cb, text_cb, printed_page=0) is True

    # Case 3: Genuine numeric data table
    data_html = "<table><tr><td>AWS</td><td>$39,834</td><td>$24,631</td></tr></table>"
    text_data, rows_data = parse_table_html(data_html)
    assert is_layout_table(rows_data, text_data, printed_page=27) is False


def test_is_exhibit_index_table_positives() -> None:
    """Positive test cases: structural exhibit tables in Item 15/16 without explicit keyword header."""
    from app.ingestion.parser import is_exhibit_index_table, is_layout_table

    # Positive 1: NVDA FY24 p.83 (continuation page with 10.x+ and 31/32 exhibits)
    nvda_fy24_p83_rows = [
        ["10.7+", "Amended and Restated 2007 Equity Incentive Plan – Global Restricted Stock Unit Grant Notice"],
        ["10.8+", "Form of Performance Stock Unit Agreement under the 2007 Equity Incentive Plan"],
        ["10.9+", "2012 Executive Incentive Barometer Plan and Form of Agreement"],
        ["31.1", "Certification of Principal Executive Officer Pursuant to Rule 13a-14(a)"],
        ["31.2", "Certification of Principal Financial Officer Pursuant to Rule 13a-14(a)"],
        ["32.1", "Certification of Chief Executive Officer Pursuant to 18 U.S.C. Section 1350"],
    ]
    assert is_exhibit_index_table(nvda_fy24_p83_rows, section="Item 15") is True
    assert is_layout_table(nvda_fy24_p83_rows, "table text", printed_page=83, section="Item 15") is True

    # Positive 2: NVDA FY25 p.84 (continuation page with 10.7+ and 101/104 exhibits)
    nvda_fy25_p84_rows = [
        ["10.7+", "Amended and Restated 2007 Equity Incentive Plan – Global Restricted Stock Unit Grant Notice and Global Restricted Stock Unit Agreement (2021)"],
        ["97.1", "Policy on Recoupment of Incentive Compensation for Executive Officers"],
        ["101.INS", "Inline XBRL Instance Document – the instance document does not appear in the Interactive Data File"],
        ["104", "The cover page from the Company’s Annual Report on Form 10-K for the year ended January 26, 2025"],
    ]
    assert is_exhibit_index_table(nvda_fy25_p84_rows, section="Item 15") is True
    assert is_layout_table(nvda_fy25_p84_rows, "table text", printed_page=84, section="Item 15") is True

    # Positive 3: AMZN FY24 p.75 (Item 15 continuation page with 4.x notes and 10.x† daggered executive plans)
    amzn_fy24_p75_rows = [
        ["4.6", "Officers’ Certificate of Amazon.com, Inc., dated as of June 3, 2020, containing Form of 0.400% Note due 2023"],
        ["4.7", "Officers’ Certificate of Amazon.com, Inc., dated as of May 12, 2021, containing Form of 0.250% Note due 2023"],
        ["4.8", "Officers’ Certificate of Amazon.com, Inc., dated as of December 1, 2022, containing Form of 4.700% Note due 2024"],
        ["4.9", "Description of Securities (incorporated by reference to Form 10-K for Year ended December 31, 2019)"],
        ["10.1†", "1997 Stock Incentive Plan (amended and restated) (incorporated by reference to Form 10-Q for Quarter ended June 30, 2022)"],
        ["10.2†", "1999 Nonofficer Employee Stock Option Plan (amended and restated) (incorporated by reference to Form 10-Q)"],
        ["10.3†", "Form of Indemnification Agreement between Amazon.com, Inc. and each of its Directors"],
        ["10.4†", "Form of Restricted Stock Unit Agreement for Officers and Employees"],
        ["10.5†", "Form of Restricted Stock Unit Agreement for Directors"],
        ["10.6†", "Form of Restricted Stock Agreement (incorporated by reference to Form 10-K)"],
        ["10.7†", "Form of Global Restricted Stock Unit Award Agreement for Executive Officers"],
        ["10.8", "Five-Year Revolving Credit Agreement, dated as of November 1, 2023, among Amazon.com, Inc., Citibank N.A."],
        ["10.9", "364-Day Revolving Credit Agreement, dated as of October 30, 2024, among Amazon.com, Inc., Citibank N.A."],
        ["19.1", "Amazon.com, Inc. Insider Trading Policy."],
        ["21.1", "List of Significant Subsidiaries."],
        ["23.1", "Consent of Independent Registered Public Accounting Firm."],
        ["31.1", "Certification of Andrew R. Jassy pursuant to Rule 13a-14(a)."],
        ["31.2", "Certification of Brian T. Olsavsky pursuant to Rule 13a-14(a)."],
        ["32.1", "Certification of Andrew R. Jassy pursuant to 18 U.S.C. Section 1350."],
    ]
    assert is_exhibit_index_table(amzn_fy24_p75_rows, section="Item 15") is True
    assert is_layout_table(amzn_fy24_p75_rows, "table text", printed_page=75, section="Item 15") is True

    # Positive 4: AMZN FY21 p.72 (Item 15 continuation page with 4.x notes and 10.x† daggered plans)
    amzn_fy21_p72_rows = [
        ["4.6", "Officers’ Certificate of Amazon.com, Inc., dated as of May 12, 2021, containing Form of 0.250% Note due 2023"],
        ["4.7", "Description of Securities (incorporated by reference to Form 10-K for Year ended December 31, 2019)"],
        ["10.1†", "1997 Stock Incentive Plan (amended and restated)"],
        ["10.2†", "1999 Nonofficer Employee Stock Option Plan (amended and restated)"],
        ["10.3†", "Form of Indemnification Agreement between the Company and each of its Directors"],
        ["10.7†", "Form of Global Restricted Stock Unit Award Agreement for Executive Officers"],
        ["10.8", "Amended and Restated Credit Agreement, dated as of June 23, 2020"],
        ["21.1", "List of Significant Subsidiaries."],
        ["23.1", "Consent of Independent Registered Public Accounting Firm."],
        ["31.1", "Certification of Andrew R. Jassy pursuant to Rule 13a-14(a)."],
        ["32.1", "Certification of Andrew R. Jassy pursuant to 18 U.S.C. Section 1350."],
    ]
    assert is_exhibit_index_table(amzn_fy21_p72_rows, section="Item 15") is True
    assert is_layout_table(amzn_fy21_p72_rows, "table text", printed_page=72, section="Item 15") is True

    # Positive 5: AMZN FY22 p.73 (Item 15 continuation page)
    amzn_fy22_p73_rows = [
        ["4.6", "Officers’ Certificate of Amazon.com, Inc., dated as of June 3, 2020"],
        ["4.7", "Officers’ Certificate of Amazon.com, Inc., dated as of May 12, 2021"],
        ["4.8", "Officers’ Certificate of Amazon.com, Inc., dated as of December 1, 2022"],
        ["10.1†", "1997 Stock Incentive Plan (amended and restated)"],
        ["10.5†", "Form of Restricted Stock Unit Agreement for Directors"],
        ["21.1", "List of Significant Subsidiaries."],
        ["31.1", "Rule 13a-14(a) Certification"],
    ]
    assert is_exhibit_index_table(amzn_fy22_p73_rows, section="Item 15") is True
    assert is_layout_table(amzn_fy22_p73_rows, "table text", printed_page=73, section="Item 15") is True

    # Positive 6: AMZN FY23 p.76 & FY25 p.77 (Item 15 continuation pages)
    amzn_fy23_p76_rows = [
        ["4.6", "Officers’ Certificate of Amazon.com, Inc., dated as of June 3, 2020"],
        ["10.1†", "1997 Stock Incentive Plan (amended and restated)"],
        ["10.4†", "Form of Restricted Stock Unit Agreement for Officers and Employees"],
        ["19.1", "Amazon.com, Inc. Insider Trading Policy."],
        ["31.1", "Certification of Andrew R. Jassy pursuant to Rule 13a-14(a)."],
        ["32.1", "Certification of Andrew R. Jassy pursuant to 18 U.S.C. Section 1350."],
    ]
    assert is_exhibit_index_table(amzn_fy23_p76_rows, section="Item 15") is True
    assert is_layout_table(amzn_fy23_p76_rows, "table text", printed_page=76, section="Item 15") is True


def test_is_exhibit_index_table_negatives() -> None:
    """Negative test cases: financial statements in Item 15, Schedule II tables, and Item 8 note tables."""
    from app.ingestion.parser import is_exhibit_index_table, is_layout_table

    # Negative 1: Schedule II Valuation and Qualifying Accounts (Google / NVDA Item 15)
    schedule_ii_rows = [
        ["Description", "Balance at Beginning of Period", "Additions Charged to Costs", "Deductions", "Balance at End of Period"],
        ["Allowance for credit losses", "$1,048", "$210", "$(150)", "$1,108"],
        ["Deferred tax asset valuation allowance", "$2,100", "$450", "$(300)", "$2,250"],
    ]
    assert is_exhibit_index_table(schedule_ii_rows, section="Item 15") is False
    assert is_layout_table(schedule_ii_rows, "Schedule II Valuation Table", printed_page=82, section="Item 15") is False

    # Negative 2: NVDA Financial Statements located under Item 15 (e.g. Consolidated Statements of Income)
    nvda_income_statement_rows = [
        ["Revenue", "$60,922", "$26,974", "$16,475"],
        ["Cost of revenue", "$16,621", "$11,618", "$6,171"],
        ["Gross profit", "$44,301", "$15,356", "$10,304"],
        ["Operating income", "$32,972", "$4,224", "$4,532"],
    ]
    assert is_exhibit_index_table(nvda_income_statement_rows, section="Item 15") is False
    assert is_layout_table(nvda_income_statement_rows, "NVIDIA Statements of Income", printed_page=52, section="Item 15") is False

    # Negative 3: Numbered tables in Item 8 financial statement notes
    item8_note_rows = [
        ["Operating lease cost", "$3,240", "$2,980"],
        ["Finance lease cost - Amortization of assets", "$850", "$720"],
        ["Total lease cost", "$4,090", "$3,700"],
    ]
    assert is_exhibit_index_table(item8_note_rows, section="Item 8") is False
    assert is_layout_table(item8_note_rows, "Note 6 Leases", printed_page=44, section="Item 8") is False

    # Negative 4: Non-Item-15/16 section with exhibit-like numbers (must fail section check)
    assert is_exhibit_index_table(
        [["10.1", "Some description that is long enough", "more data"] for _ in range(5)],
        section="Item 7",
    ) is False


def test_company_fixture_printed_pages() -> None:
    """Verify printed page extraction across company fixtures (MSFT plain <p>, AMZN, NVDA, GOOGL)."""
    from app.ingestion.parser import extract_printed_page

    fixtures_dir = Path(__file__).resolve().parent.parent / "fixtures"

    # 1. MSFT FY2022 page 2 (plain <p> text-align:center with direct number, no <span>)
    msft_html = (fixtures_dir / "msft_10k_fy2022_page2_fixture.html").read_text(encoding="utf-8")
    assert extract_printed_page(msft_html) == 2

    # 2. AMZN FY2024 page 25 (centered <span>25</span>)
    amzn_html = (fixtures_dir / "amzn_10k_page25_fixture.html").read_text(encoding="utf-8")
    assert extract_printed_page(amzn_html) == 25

    # 3. NVDA FY2025 page 80 (centered <span>80</span>)
    nvda_html = (fixtures_dir / "nvda_10k_page80_fixture.html").read_text(encoding="utf-8")
    assert extract_printed_page(nvda_html) == 80

    # 4. GOOGL FY2023 page 35 (centered <span>35</span>)
    googl_html = (fixtures_dir / "googl_10k_page35_fixture.html").read_text(encoding="utf-8")
    assert extract_printed_page(googl_html) == 35



