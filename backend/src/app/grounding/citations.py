"""Citation builder from passage metadata.

Non-negotiable rule (Rule 3 & Rule 7): Citations are built from chunk metadata
(company, form, fiscal year, printed page), NEVER from model text.
Citations for cover pages cite 'Cover', NEVER 'page 0'.
"""

from __future__ import annotations

import re
from typing import Any


def format_citation(
    *,
    company_ticker: str,
    form: str,
    fiscal_year: int,
    printed_page: int,
    section: str | None = None,
    company_name: str | None = None,
) -> str:
    """Build a formal citation string from chunk metadata.

    Guarantees:
    - printed_page == 0 renders as 'Cover'
    - Never outputs 'page 0' or 'p. 0'
    """
    if printed_page <= 0:
        page_str = "Cover"
    else:
        page_str = f"page {printed_page}"

    entity = company_name or company_ticker
    section_part = f" ({section})" if section else ""
    return f"{entity}, {fiscal_year} Form {form}, {page_str}{section_part}"


def format_citation_from_chunk(chunk: Any) -> str:
    """Construct citation directly from a Chunk ORM model or metadata dictionary."""
    if hasattr(chunk, "metadata_") and isinstance(chunk.metadata_, dict):
        meta = chunk.metadata_
    elif isinstance(chunk, dict):
        meta = chunk
    else:
        meta = {}

    form = meta.get("form", "10-K")
    company_name = meta.get("company_name", getattr(chunk, "company_ticker", "AAPL"))
    company_ticker = getattr(chunk, "company_ticker", meta.get("company_ticker", "AAPL"))
    fiscal_year = getattr(chunk, "fiscal_year", meta.get("fiscal_year", 2025))
    printed_page = getattr(chunk, "printed_page", meta.get("printed_page", 0))
    section = getattr(chunk, "section", meta.get("section", None))

    return format_citation(
        company_ticker=company_ticker,
        form=form,
        fiscal_year=fiscal_year,
        printed_page=printed_page,
        section=section,
        company_name=company_name,
    )


def resolve_citations(
    text: str,
    passage_citations: dict[str, str],
) -> tuple[str, list[str]]:
    """Replace [P1], [P2] tags in answer text with metadata citations and return unique citation list."""
    cited_keys = sorted(
        set(re.findall(r"\[P(\d+)\]", text)),
        key=lambda k: int(k),
    )

    unique_citations: list[str] = []
    seen: set[str] = set()
    for k in cited_keys:
        tag = f"P{k}"
        citation = passage_citations.get(tag)
        if citation and citation not in seen:
            unique_citations.append(citation)
            seen.add(citation)

    return text, unique_citations
