"""HTML filing parser for SEC 10-K filings.

Splits filings at page-break markers, extracts printed page numbers from footers,
tracks Item sections, and converts HTML tables into clean labeled rows.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from html import unescape
from html.parser import HTMLParser


@dataclass
class ParsedElement:
    """A structural block on a filing page (paragraph or table)."""

    kind: str  # 'text' or 'table'
    header: str
    content: str
    raw_rows: list[list[str]] = field(default_factory=list)
    units: str | None = None


@dataclass
class ParsedPage:
    """A single page of a 10-K filing."""

    page_index: int
    printed_page: int
    section: str
    elements: list[ParsedElement]


def merge_stray_cells(cells: list[str]) -> list[str]:
    """Merge orphan currency ($), percentage (%), and parenthesis cells into their adjacent data."""
    merged: list[str] = []
    i = 0
    while i < len(cells):
        cell = cells[i].strip()
        if not cell:
            i += 1
            continue
        # Merge leading currency symbol (e.g. '$' followed by '209,586')
        if cell == "$" and i + 1 < len(cells):
            next_c = cells[i + 1].strip()
            merged.append(f"${next_c}")
            i += 2
            continue
        # Merge trailing percentage symbol (e.g. '4' followed by '%')
        if cell == "%" and merged:
            merged[-1] = f"{merged[-1]}%"
            i += 1
            continue
        # Merge closing parenthesis if previous ended with '('
        if cell == ")" and merged and merged[-1].endswith("("):
            merged[-1] = merged[-1] + ")"
            i += 1
            continue
        merged.append(cell)
        i += 1
    return merged


class CleanHTMLTextParser(HTMLParser):
    """HTML parser that extracts visible text while stripping hidden elements and tags.

    Correctly ignores content inside:
    - <ix:header>, <ix:hidden>
    - <script>, <style>
    - Any tag with inline style containing 'display:none' or 'visibility:hidden'
    Crucially, self-closing tags like '<td style="display:none"/>' are handled
    via handle_startendtag, preventing them from swallowing subsequent sibling elements.
    """

    def __init__(self) -> None:
        super().__init__()
        self.text_parts: list[str] = []
        self.hidden_stack: list[str] = []

    def is_hidden_tag(self, tag: str, attrs: list[tuple[str, str | None]]) -> bool:
        tag_lower = tag.lower()
        if tag_lower in ("ix:header", "ix:hidden", "script", "style"):
            return True
        for attr, val in attrs:
            if attr.lower() == "style" and val:
                if re.search(r"\bdisplay\s*:\s*none\b", val, re.IGNORECASE):
                    return True
                if re.search(r"\bvisibility\s*:\s*hidden\b", val, re.IGNORECASE):
                    return True
        return False

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        tag_lower = tag.lower()
        if self.is_hidden_tag(tag, attrs) or self.hidden_stack:
            self.hidden_stack.append(tag_lower)

    def handle_endtag(self, tag: str) -> None:
        tag_lower = tag.lower()
        if self.hidden_stack:
            if self.hidden_stack[-1] == tag_lower:
                self.hidden_stack.pop()
            elif tag_lower in self.hidden_stack:
                while self.hidden_stack and self.hidden_stack[-1] != tag_lower:
                    self.hidden_stack.pop()
                if self.hidden_stack:
                    self.hidden_stack.pop()

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        # Self-closing tag (e.g. <td style="display:none"/> or <br/>):
        # Has no children and closes immediately; never affects hidden_stack for subsequent content.
        pass

    def handle_data(self, data: str) -> None:
        if not self.hidden_stack:
            self.text_parts.append(data)


def clean_html_text(raw_html: str) -> str:
    """Parse HTML and extract visible text, properly excluding hidden elements and normalizing whitespace."""
    if not raw_html:
        return ""
    parser = CleanHTMLTextParser()
    parser.feed(raw_html)
    text = " ".join(parser.text_parts)
    text = unescape(text)
    text = text.replace("\xa0", " ").replace("&#160;", " ")
    text = re.sub(r"\s+", " ", text).strip()
    # Normalize spaced negative numbers like ( 76,845 ) -> (76,845)
    text = re.sub(r"\(\s*(\$?\d+(?:,\d{3})*(?:\.\d+)?%?)\s*\)", r"(\1)", text)
    return text


def parse_table_html(table_html: str) -> tuple[str, list[list[str]]]:
    """Parse an HTML table into a text representation and structured rows."""
    row_htmls = re.findall(r"<tr[^>]*>.*?</tr>", table_html, re.IGNORECASE | re.DOTALL)
    rows: list[list[str]] = []
    for r_html in row_htmls:
        cell_htmls = re.findall(r"<t[dh][^>]*>(.*?)</t[dh]>", r_html, re.IGNORECASE | re.DOTALL)
        raw_cells = [clean_html_text(c) for c in cell_htmls]
        merged = merge_stray_cells(raw_cells)
        if merged:
            rows.append(merged)

    # Format table text as markdown-style pipe delimited rows
    lines = [" | ".join(row) for row in rows]
    table_text = "\n".join(lines)
    # Normalize spaced negative numbers like ( 76,845 ) -> (76,845)
    table_text = re.sub(r"\(\s*(\$?\d+(?:,\d{3})*(?:\.\d+)?%?)\s*\)", r"(\1)", table_text)
    return table_text, rows


def extract_table_units(table_html: str, preceding_text: str = "") -> str | None:
    """Extract explicit scale/unit declaration from table or its immediately preceding text.

    Detects SEC filing unit declarations such as:
    - '(In millions)'
    - '(in millions, except per share amounts)'
    - '($ in millions)'
    - '(in thousands)'
    - '(dollars in millions)'
    - '(in thousands, except share and per share data)'
    - '(net income in millions and shares in thousands)'
    - '(shares in thousands)'
    """
    pattern = (
        r"\((?:in\s+(?:millions|thousands|billions)|dollars\s+in\s+millions|shares\s+in\s+thousands|"
        r"net\s+income\s+in\s+millions|[^\)]*(?:million|thousand|per-share|shares\s+in\s+thousands)[^\)]*)\)"
    )
    relaxed_pattern = (
        r"(?:\([^\)]*(?:million|thousand|billion|per\s+share)[^\)]*\)|"
        r"(?:\$?\s*in\s+(?:millions|thousands|billions)(?:[,\s]+except[^\n\r\.\;]+)?)|"
        r"(?:amounts\s+in\s+(?:millions|thousands|billions)))"
    )

    # Check within visible text of table (clean visible text first to bypass raw styling tags)
    table_sample = clean_html_text(table_html)[:2500]
    match = re.search(pattern, table_sample, re.IGNORECASE)
    if match:
        return match.group(0).strip()

    m_relaxed = re.search(relaxed_pattern, table_sample, re.IGNORECASE)
    if m_relaxed:
        return m_relaxed.group(0).strip()

    # Check immediately preceding text block if available (up to 600 chars)
    if preceding_text:
        tail = preceding_text[-600:]
        m_prec = re.search(pattern, tail, re.IGNORECASE)
        if m_prec:
            return m_prec.group(0).strip()
        m_prec_relaxed = re.search(relaxed_pattern, tail, re.IGNORECASE)
        if m_prec_relaxed:
            return m_prec_relaxed.group(0).strip()

    return None


def extract_printed_page(page_html: str) -> int:
    """Extract printed page number from SEC 10-K footer.

    Supports:
    - Apple: 'Apple Inc. | 2025 Form 10-K | 23'
    - Centered bottom page number containers (Amazon, Google, Microsoft, NVIDIA):
      e.g. <span ...>6</span> or <span ...>5. </span> inside text-align:center containers
    """
    # 1. Apple style: 'Apple Inc. | 2025 Form 10-K | 23'
    match = re.search(
        r"Apple\s+Inc\.\s*\|\s*\d{4}\s+Form\s+10-K\s*\|\s*(\d+)",
        page_html,
        re.IGNORECASE,
    )
    if match:
        return int(match.group(1))

    # 2. Centered footer container at bottom of page (within last 800 chars)
    tail = page_html[-800:]
    m_centered = re.search(
        r"text-align\s*:\s*center[^>]*>.*?<span[^>]*>\s*(\d+)\.?\s*</span>",
        tail,
        re.IGNORECASE | re.DOTALL,
    )
    if m_centered:
        return int(m_centered.group(1))

    m_p = re.search(
        r"<p[^>]*text-align\s*:\s*center[^>]*>.*?<span[^>]*>\s*(\d+)\.?\s*</span>",
        tail,
        re.IGNORECASE | re.DOTALL,
    )
    if m_p:
        return int(m_p.group(1))

    # 3. Plain centered <p> with direct number (no <span>, e.g. MSFT FY2021/FY2022)
    m_p_direct = re.search(
        r"<p[^>]*text-align\s*:\s*center[^>]*>\s*(\d+)\.?\s*</p>",
        tail,
        re.IGNORECASE | re.DOTALL,
    )
    if m_p_direct:
        return int(m_p_direct.group(1))

    return 0


def extract_fiscal_year_from_html(html_content: str) -> tuple[int, str]:
    """Extract fiscal year from SEC 10-K header data / inline XBRL.

    Returns:
        tuple[fiscal_year, derivation_method]
    """
    header_sample = html_content[:500000]

    # 1. XBRL dei:DocumentFiscalYearFocus
    m_xbrl = re.search(
        r'name=["\'](?:dei:)?DocumentFiscalYearFocus["\'][^>]*>([^<]+)<',
        header_sample,
        re.IGNORECASE,
    )
    if m_xbrl and m_xbrl.group(1).strip().isdigit() and len(m_xbrl.group(1).strip()) == 4:
        return int(m_xbrl.group(1).strip()), "XBRL dei:DocumentFiscalYearFocus"

    # 2. Cover page declaration: "For the fiscal year ended [Month Day, Year]"
    m_cover = re.search(
        r"For\s+the\s+fiscal\s+year\s+ended[^,\n\r]+,\s*([12][0-9]{3})",
        header_sample,
        re.IGNORECASE,
    )
    if m_cover:
        return int(m_cover.group(1)), "Cover page: For the fiscal year ended"

    raise ValueError("Could not derive fiscal year from filing header or XBRL dei:DocumentFiscalYearFocus")


ITEM_PATTERNS: list[tuple[str, str]] = [
    ("Item 1A", r"\bItem\s+1A\b[\.\:\s\xa0]+Ris\s*k\s+Factors"),
    ("Item 1B", r"\bItem\s+1B\b[\.\:\s\xa0]+Unresolved\s+Staff"),
    ("Item 1C", r"\bItem\s+1C\b[\.\:\s\xa0]+Cybersecurity"),
    ("Item 1", r"\bItem\s+1\b[\.\:\s\xa0]+B\s*usiness"),
    ("Item 2", r"\bItem\s+2\b[\.\:\s\xa0]+Properties"),
    ("Item 3", r"\bItem\s+3\b[\.\:\s\xa0]+Legal\s+Proceedings"),
    ("Item 4", r"\bItem\s+4\b[\.\:\s\xa0]+Mine\s+Safety"),
    ("Item 5", r"\bItem\s+5\b[\.\:\s\xa0]+Market"),
    ("Item 6", r"\bItem\s+6\b[\.\:\s\xa0]+(?:\[Reserved\]|Reserved)"),
    ("Item 7A", r"\bItem\s+7A\b[\.\:\s\xa0]+Quantitative\s+and\s+Qualitative"),
    ("Item 7", r"\bItem\s+7\b[\.\:\s\xa0]+Management(?:'|’|&#8217;)?s\s+Discussion"),
    ("Item 8", r"\bItem\s+8\b[\.\:\s\xa0]+Financial\s+State\s*ments"),
    ("Item 9A", r"\bItem\s+9A\b[\.\:\s\xa0]+Controls\s+and\s+Procedures"),
    ("Item 9B", r"\bItem\s+9B\b[\.\:\s\xa0]+Other\s+Information"),
    ("Item 9C", r"\bItem\s+9C\b[\.\:\s\xa0]+Disclosure\s+Regarding"),
    ("Item 9", r"\bItem\s+9\b[\.\:\s\xa0]+Changes\s+in\s+and\s+Disagreements"),
    ("Item 10", r"\bItem\s+10\b[\.\:\s\xa0]+Directors"),
    ("Item 11", r"\bItem\s+11\b[\.\:\s\xa0]+Executive\s+Compensation"),
    ("Item 12", r"\bItem\s+12\b[\.\:\s\xa0]+Security\s+Ownership"),
    ("Item 13", r"\bItem\s+13\b[\.\:\s\xa0]+Certain\s+Relationships"),
    ("Item 14", r"\bItem\s+14\b[\.\:\s\xa0]+Principal\s+(?:Accountant|Accounting)"),
    ("Item 15", r"\bItem\s+15\b[\.\:\s\xa0]+Exhibits?"),
    ("Item 16", r"\bItem\s+16\b[\.\:\s\xa0]+Form\s+10-K\s+Summary"),
]


def detect_item_section(text: str, current_section: str, printed_page: int = 1) -> str:
    """Detect changes in 10-K Item sections, rejecting body-text cross references and Table of Contents."""
    if printed_page <= 0:
        return current_section

    # Identify all distinct authentic Item patterns present in the block
    matching_items: list[str] = []
    for item_name, regex in ITEM_PATTERNS:
        for m in re.finditer(regex, text, re.IGNORECASE):
            start = m.start()
            end = m.end()
            preceding = text[max(0, start - 40) : start]
            # Cross-reference prepositions, conjunctions, and phrases
            if re.search(
                r"\b(?:in|see|under|with|and|as\s+well\s+as|refer\s+to|Part\s+[I|V|X]+,)\s*[“\"']?$",
                preceding,
                re.IGNORECASE,
            ):
                continue
            # Opening quote immediately before Item
            if preceding.rstrip().endswith(("“", '"', "'")):
                continue
            following = text[end : min(len(text), end + 40)]
            # Trailing quote or 'of this Form 10-K'
            if re.search(r"^[”\"']", following) or re.search(r"^\s*of\s+this\s+Form\s+10-K", following, re.IGNORECASE):
                continue
            matching_items.append(item_name)
            break

    # If the block explicitly introduces a Table of Contents or Index on preliminary pages (printed_page <= 3), ignore it
    if printed_page <= 3 and len(matching_items) >= 2:
        is_explicit_toc = bool(re.search(r"\b(?:table\s+of\s+contents|index)\b", text[:1000], re.IGNORECASE))
        if is_explicit_toc:
            return current_section

    # For substantive filing pages with consecutive real headings, advance to the latest section heading
    if matching_items:
        return matching_items[-1]

    return current_section


EXHIBIT_NUMBER_PATTERN = re.compile(
    r"^(?:(?:[1-9]\d?|10\d|97)(?:\.[0-9A-Za-z\+\#\*\u2020\u2021†‡]+)+|(?:101|104)(?:\.[A-Za-z0-9]+)?|[1-9]\d?[\*\+\#\u2020\u2021†‡]*)$"
)


def is_exhibit_index_table(rows: list[list[str]], section: str = "") -> bool:
    """Structure-based detection of SEC exhibit index tables within Item 15/16.

    Does NOT require the words 'exhibit' or 'reference'.
    Requires:
    1. Within Item 15 or Item 16 only.
    2. At least 3 candidate data rows with >= 2 columns.
    3. First column matches an SEC exhibit number in >= 80% of rows.
    4. Long description in column 2 (or column 3 if column 2 is a footnote marker).
    """
    if not section.startswith(("Item 15", "Item 16")):
        return False

    candidate_rows = [r for r in rows if len(r) >= 2 and any(c.strip() for c in r)]
    if len(candidate_rows) < 3:
        return False

    # Filter out header label rows (e.g. ['Exhibit Number', 'Description'] or ['Form', 'Date'])
    data_rows = [
        r for r in candidate_rows
        if not re.search(r"^(?:exhibit|form|schedule|item)\b", r[0].strip(), re.IGNORECASE)
    ]
    if len(data_rows) < 3:
        return False

    matching_rows = 0
    for r in data_rows:
        col1 = r[0].strip()
        desc = r[1].strip()
        if len(desc) < 15 and len(r) >= 3 and len(r[2].strip()) >= 15:
            desc = r[2].strip()
        is_ex_num = bool(EXHIBIT_NUMBER_PATTERN.match(col1))
        is_desc = len(desc) >= 15 and not desc.startswith("$")
        if is_ex_num and is_desc:
            matching_rows += 1

    return (matching_rows / len(data_rows)) >= 0.8


def is_layout_table(rows: list[list[str]], table_text: str, printed_page: int = 1, section: str = "") -> bool:
    """Identify HTML layout, cover metadata, and navigation tables that should not be emitted as table chunks."""
    if not rows or not table_text.strip():
        return True

    flat = " ".join(" ".join(r) for r in rows).strip().lower()

    # 1. Known layout pattern: Running header navigation tables
    if flat in ("table of contents | alphabet inc.", "table of contents", "index"):
        return True
    if re.fullmatch(r"table of contents\s*\|\s*[a-z0-9\.\s\,]+", flat):
        return True

    # 2. Rule: no numeric cells
    has_digit = any(re.search(r"\d", c) for r in rows for c in r)
    if not has_digit:
        return True

    # 3. Known layout patterns:
    # Auditor / Executive signature blocks
    if flat.startswith("/s/") or "signature | title" in flat:
        return True
    # Exhibit index tables (both explicit header pattern and structural)
    if ("exhibit number" in flat or "exhibit no" in flat) and (
        "description" in flat or "incorporated by reference" in flat or "filed herewith" in flat
    ):
        return True
    if is_exhibit_index_table(rows, section=section):
        return True
    # Financial statements index
    if "reports of independent registered public accounting firm" in flat and "financial statements:" in flat:
        return True
    # Cover page registration forms
    if printed_page == 0:
        if "exact name of registrant" in flat or "state or other jurisdiction" in flat:
            return True
        if "annual report pursuant" in flat or "transition report pursuant" in flat:
            return True
        if "securities registered pursuant" in flat or "large accelerated filer" in flat:
            return True

    return False


def parse_10k_html(html_content: str, default_section: str = "Cover") -> list[ParsedPage]:
    """Parse entire 10-K HTML filing into pages with printed page numbers and sections."""
    # Exclude hidden inline-XBRL header blocks (M1 requirement & Architecture §8b attack sets)
    cleaned_html = re.sub(r"<ix:header.*?</ix:header>", "", html_content, flags=re.DOTALL | re.IGNORECASE)
    cleaned_html = re.sub(r"<ix:hidden.*?</ix:hidden>", "", cleaned_html, flags=re.DOTALL | re.IGNORECASE)

    # Split by standard SEC HTML page-break hr tags
    page_htmls = re.split(
        r"<hr[^>]*page-break-after:\s*always[^>]*>",
        cleaned_html,
        flags=re.IGNORECASE,
    )

    parsed_pages: list[ParsedPage] = []
    current_section = default_section
    printed_numbers: list[int] = []

    for page_idx, page_html in enumerate(page_htmls):
        printed_page = extract_printed_page(page_html)
        if printed_page > 0:
            printed_numbers.append(printed_page)

        # Detect any Item section changes in this page
        page_text = clean_html_text(page_html)
        current_section = detect_item_section(page_text, current_section, printed_page=printed_page)

        # Extract elements: split page content between tables and non-table blocks
        elements: list[ParsedElement] = []
        table_matches = list(re.finditer(r"<table[^>]*>.*?</table>", page_html, re.IGNORECASE | re.DOTALL))

        last_pos = 0
        for t_match in table_matches:
            # Preceding text block
            text_block = page_html[last_pos : t_match.start()]
            cleaned_text = clean_html_text(text_block)
            if printed_page > 0 and cleaned_text:
                cleaned_text = re.sub(r"^Table\s+of\s+Contents\b\s*", "", cleaned_text, flags=re.IGNORECASE).strip()
            if cleaned_text and len(cleaned_text) > 30:
                elements.append(
                    ParsedElement(
                        kind="text",
                        header=f"{current_section} Text",
                        content=cleaned_text,
                    )
                )

            # Table block
            t_html = t_match.group()
            table_text, rows = parse_table_html(t_html)
            table_units = extract_table_units(t_html, preceding_text=cleaned_text) or "units not stated"
            if table_text and not is_layout_table(rows, table_text, printed_page=printed_page, section=current_section):
                elements.append(
                    ParsedElement(
                        kind="table",
                        header=f"{current_section} Table",
                        content=table_text,
                        raw_rows=rows,
                        units=table_units,
                    )
                )
            last_pos = t_match.end()

        # Remaining text block after last table
        remaining_text = page_html[last_pos:]
        cleaned_remaining = clean_html_text(remaining_remaining if (remaining_remaining := remaining_text) else "")
        if printed_page > 0 and cleaned_remaining:
            cleaned_remaining = re.sub(r"^Table\s+of\s+Contents\b\s*", "", cleaned_remaining, flags=re.IGNORECASE).strip()
        if cleaned_remaining and len(cleaned_remaining) > 30:
            elements.append(
                ParsedElement(
                    kind="text",
                    header=f"{current_section} Text",
                    content=cleaned_remaining,
                )
            )

        parsed_pages.append(
            ParsedPage(
                page_index=page_idx,
                printed_page=printed_page,
                section=current_section,
                elements=elements,
            )
        )

    # Validate condition 2 from architecture.md:
    # "Printed numbers must rise by one on at least 95% of pages, or the filing is flagged and not published."
    if len(printed_numbers) > 1:
        consecutive_rise = sum(
            1 for i in range(len(printed_numbers) - 1) if printed_numbers[i + 1] == printed_numbers[i] + 1
        )
        rise_pct = consecutive_rise / (len(printed_numbers) - 1)
        if rise_pct < 0.95:
            raise ValueError(
                f"Page numbers failed monotonicity check: only {rise_pct:.1%} rose by 1 (target >= 95%)"
            )

    return parsed_pages
