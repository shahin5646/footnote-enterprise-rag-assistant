"""Chunking pipeline for SEC 10-K filings.

Produces table-aware, page-bounded chunks with deterministic IDs, standardized headers,
and comprehensive metadata.
"""

from __future__ import annotations

import hashlib
import uuid
from dataclasses import dataclass, field
from typing import Any

from app.ingestion.parser import ParsedPage

CHUNKER_VERSION = "v1"
TARGET_CHUNK_CHARS = 2400  # ~600 tokens (roughly 4 chars per token)
MAX_CHUNK_CHARS = 3200  # ~800 tokens


@dataclass
class ChunkRecord:
    """A prepared passage chunk ready for embedding and database insertion."""

    id: str
    filing_id: uuid.UUID
    sector: str
    company_ticker: str
    fiscal_year: int
    printed_page: int
    section: str
    kind: str  # 'text' or 'table'
    table_group: str | None
    table_part: int | None
    header: str
    text: str
    metadata: dict[str, Any] = field(default_factory=dict)


def compute_chunk_id(
    accession: str,
    page_index: int,
    chunk_index_in_page: int,
    version: str = CHUNKER_VERSION,
) -> str:
    """Generate a deterministic, unique chunk ID based on accession, page_index, index, and version."""
    raw_key = f"{accession}:p{page_index}:c{chunk_index_in_page}:{version}"
    digest = hashlib.sha256(raw_key.encode("utf-8")).hexdigest()[:24]
    return f"c_{version}_{digest}"


def validate_chunk_metadata(metadata: dict[str, Any]) -> None:
    """Ensure all required metadata fields are present and non-empty.

    Architecture §7a non-negotiable rule:
    'Required metadata; a chunk missing any field is rejected'
    """
    required_keys = [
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
    for key in required_keys:
        if key not in metadata or metadata[key] is None or str(metadata[key]).strip() == "":
            raise ValueError(f"Chunk metadata validation failed: missing or empty required field '{key}'")


def build_chunk_header(
    company_name: str,
    form: str,
    fiscal_year: int,
    period_end_str: str,
    section: str,
) -> str:
    """Standardized breadcrumb header: e.g. 'Apple | 10-K | FY2025 (ended Sep 27, 2025) | Item 7'."""
    return f"{company_name} | {form} | FY{fiscal_year} (ended {period_end_str}) | {section}"


def chunk_text_content(
    text: str,
    target_chars: int = TARGET_CHUNK_CHARS,
    max_chars: int = MAX_CHUNK_CHARS,
) -> list[str]:
    """Split long text blocks on sentence boundaries within the page boundary.

    Guarantees no text chunk exceeds max_chars (~800 tokens). If an unbroken
    sentence or block exceeds max_chars, it falls back to whitespace word splitting.
    """
    if len(text) <= max_chars:
        return [text]

    # Split into sentences or smaller paragraphs
    sentences = [s.strip() for s in text.split(". ") if s.strip()]

    # If any single sentence exceeds max_chars, sub-split it on words
    refined_sentences: list[str] = []
    for s in sentences:
        if len(s) > max_chars:
            words = s.split()
            current_sub: list[str] = []
            current_sub_len = 0
            for w in words:
                if current_sub_len + len(w) + 1 > target_chars and current_sub:
                    refined_sentences.append(" ".join(current_sub))
                    current_sub = [w]
                    current_sub_len = len(w) + 1
                else:
                    current_sub.append(w)
                    current_sub_len += len(w) + 1
            if current_sub:
                refined_sentences.append(" ".join(current_sub))
        else:
            refined_sentences.append(s)

    chunks: list[str] = []
    current_chunk: list[str] = []
    current_len = 0

    for sent in refined_sentences:
        sent_len = len(sent) + 2
        if current_len + sent_len > target_chars and current_chunk:
            chunks.append(". ".join(current_chunk) + ".")
            current_chunk = [sent]
            current_len = sent_len
        else:
            current_chunk.append(sent)
            current_len += sent_len

    if current_chunk:
        chunks.append(". ".join(current_chunk) + ".")

    return chunks


def create_chunks_from_pages(
    pages: list[ParsedPage],
    filing_id: uuid.UUID,
    company_ticker: str,
    company_name: str,
    sector: str,
    fiscal_year: int,
    period_end_str: str,
    filing_date_str: str,
    accession: str,
    content_hash: str,
    source_url: str,
    form: str = "10-K",
) -> list[ChunkRecord]:
    """Transform parsed pages into validated ChunkRecord items."""
    chunks: list[ChunkRecord] = []

    for page in pages:
        chunk_idx_in_page = 0
        header_breadcrumb = build_chunk_header(
            company_name=company_name,
            form=form,
            fiscal_year=fiscal_year,
            period_end_str=period_end_str,
            section=page.section,
        )

        for element in page.elements:
            base_metadata = {
                "source_url": source_url,
                "title": f"{company_name} {form} FY{fiscal_year}",
                "section_path": page.section,
                "printed_page": page.printed_page,
                "accession": accession,
                "content_hash": content_hash,
                "period_end": period_end_str,
                "filing_date": filing_date_str,
                "form": form,
                "language": "en",
                "chunker_version": CHUNKER_VERSION,
            }

            if element.kind == "table":
                # Table chunk: keep caption + table intact if reasonable size, or split by rows
                table_text = element.content
                table_group = f"tbl_{accession}_p{page.page_index}_{chunk_idx_in_page}"
                table_metadata = dict(base_metadata)
                table_metadata["units"] = element.units or "units not stated"

                if len(table_text) <= MAX_CHUNK_CHARS:
                    validate_chunk_metadata(table_metadata)
                    chunk_id = compute_chunk_id(accession, page.page_index, chunk_idx_in_page)
                    chunks.append(
                        ChunkRecord(
                            id=chunk_id,
                            filing_id=filing_id,
                            sector=sector,
                            company_ticker=company_ticker,
                            fiscal_year=fiscal_year,
                            printed_page=page.printed_page,
                            section=page.section,
                            kind="table",
                            table_group=table_group,
                            table_part=1,
                            header=header_breadcrumb,
                            text=table_text,
                            metadata=table_metadata,
                        )
                    )
                    chunk_idx_in_page += 1
                else:
                    # Split large table by rows, repeating header row
                    rows = element.raw_rows
                    if not rows:
                        continue
                    header_row = rows[0]
                    sub_rows: list[list[str]] = []
                    part = 1
                    for row in rows[1:]:
                        sub_rows.append(row)
                        formatted = "\n".join([" | ".join(header_row)] + [" | ".join(r) for r in sub_rows])
                        if len(formatted) > TARGET_CHUNK_CHARS:
                            chunk_id = compute_chunk_id(accession, page.page_index, chunk_idx_in_page)
                            validate_chunk_metadata(table_metadata)
                            chunks.append(
                                ChunkRecord(
                                    id=chunk_id,
                                    filing_id=filing_id,
                                    sector=sector,
                                    company_ticker=company_ticker,
                                    fiscal_year=fiscal_year,
                                    printed_page=page.printed_page,
                                    section=page.section,
                                    kind="table",
                                    table_group=table_group,
                                    table_part=part,
                                    header=header_breadcrumb,
                                    text=formatted,
                                    metadata=table_metadata,
                                )
                            )
                            chunk_idx_in_page += 1
                            part += 1
                            sub_rows = []

                    if sub_rows:
                        formatted = "\n".join([" | ".join(header_row)] + [" | ".join(r) for r in sub_rows])
                        chunk_id = compute_chunk_id(accession, page.page_index, chunk_idx_in_page)
                        validate_chunk_metadata(table_metadata)
                        chunks.append(
                            ChunkRecord(
                                id=chunk_id,
                                filing_id=filing_id,
                                sector=sector,
                                company_ticker=company_ticker,
                                fiscal_year=fiscal_year,
                                printed_page=page.printed_page,
                                section=page.section,
                                kind="table",
                                table_group=table_group,
                                table_part=part,
                                header=header_breadcrumb,
                                text=formatted,
                                metadata=table_metadata,
                            )
                        )
                        chunk_idx_in_page += 1

            else:
                # Text chunk: split into ~500-800 token slices within page boundary
                text_slices = chunk_text_content(
                    element.content,
                    target_chars=TARGET_CHUNK_CHARS,
                    max_chars=MAX_CHUNK_CHARS,
                )
                for slice_text in text_slices:
                    if len(slice_text) < 40:
                        continue
                    chunk_id = compute_chunk_id(accession, page.page_index, chunk_idx_in_page)
                    validate_chunk_metadata(base_metadata)
                    chunks.append(
                        ChunkRecord(
                            id=chunk_id,
                            filing_id=filing_id,
                            sector=sector,
                            company_ticker=company_ticker,
                            fiscal_year=fiscal_year,
                            printed_page=page.printed_page,
                            section=page.section,
                            kind="text",
                            table_group=None,
                            table_part=None,
                            header=header_breadcrumb,
                            text=slice_text,
                            metadata=base_metadata,
                        )
                    )
                    chunk_idx_in_page += 1

    return chunks
