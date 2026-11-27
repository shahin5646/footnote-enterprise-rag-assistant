"""Unit test for excluding hidden inline-XBRL header from ingested text.

Verifies requirement in M1 and Architecture §8b attack sets.
"""

from app.ingestion.parser import clean_html_text, parse_10k_html


def test_hidden_xbrl_header_not_ingested() -> None:
    """Ensure <ix:header> and <ix:hidden> blocks are excluded."""
    raw_html = """
    <html>
      <head><title>Test 10-K</title></head>
      <body>
        <ix:header>
          <div>
            http://fasb.org/us-gaap/2025#SecretXBRLFact hidden_fact_value false 2025 FY
          </div>
        </ix:header>
        <ix:hidden>
          <div>Another hidden piece of text from ix:hidden</div>
        </ix:hidden>
        <div>
          Apple Inc. Form 10-K for the fiscal year ended September 27, 2025.
        </div>
        <hr style="page-break-after:always">
        <div>
          Apple Inc. | 2025 Form 10-K | 1
        </div>
        <div>
          Item 1. Business. Apple designs, manufactures and markets smartphones.
        </div>
      </body>
    </html>
    """
    # Test clean_html_text
    cleaned = clean_html_text(raw_html)
    assert "SecretXBRLFact" not in cleaned
    assert "hidden_fact_value" not in cleaned
    assert "Another hidden piece" not in cleaned
    assert "Apple designs, manufactures" in cleaned

    # Test parse_10k_html
    pages = parse_10k_html(raw_html)
    for p in pages:
        for elem in p.elements:
            assert "SecretXBRLFact" not in elem.content
            assert "hidden_fact_value" not in elem.content
            assert "Another hidden piece" not in elem.content
