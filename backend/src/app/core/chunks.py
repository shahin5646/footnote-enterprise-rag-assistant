"""Shared read-only chunk property and metadata accessors.

Handles ORM Chunk objects (without triggering async lazy loads on unloaded relationships),
dictionaries (replay JSON), and test stubs uniformly.
"""

from __future__ import annotations

from typing import Any


def chunk_prop(chunk: Any, key: str, default: Any = "") -> Any:
    """Read `key` from a chunk dict or object without assuming container type."""
    if isinstance(chunk, dict):
        return chunk.get(key, default)
    return getattr(chunk, key, default)


def chunk_metadata(chunk: Any) -> dict[str, Any]:
    """Return a chunk's metadata dictionary from dict['metadata'], metadata_, or metadata."""
    if isinstance(chunk, dict):
        meta = chunk.get("metadata")
        if isinstance(meta, dict):
            return meta
        meta_alt = chunk.get("metadata_")
        return meta_alt if isinstance(meta_alt, dict) else {}
    meta_attr = getattr(chunk, "metadata_", None)
    if isinstance(meta_attr, dict):
        return meta_attr
    meta_alt = getattr(chunk, "metadata", None)
    return meta_alt if isinstance(meta_alt, dict) else {}


def chunk_loaded_filing(chunk: Any) -> Any:
    """Return already-loaded ORM `filing` relationship without triggering lazy IO."""
    chunk_dict = getattr(chunk, "__dict__", None)
    if isinstance(chunk_dict, dict) and "_sa_instance_state" in chunk_dict:
        return chunk_dict.get("filing")
    return getattr(chunk, "filing", None)


def chunk_accession(chunk: Any) -> str | None:
    """Extract filing accession from chunk ORM model, dict, or metadata."""
    direct = chunk.get("accession") if isinstance(chunk, dict) else getattr(chunk, "accession", None)
    if direct:
        return str(direct)
    filing_obj = None if isinstance(chunk, dict) else chunk_loaded_filing(chunk)
    if filing_obj is not None and hasattr(filing_obj, "accession"):
        return str(filing_obj.accession)
    acc = chunk_metadata(chunk).get("accession")
    return str(acc) if acc else None


def chunk_passage_text(chunk: Any) -> str:
    """Return `header\\ntext` when header is present, else `text`."""
    header = chunk_prop(chunk, "header", None) or ""
    text = chunk_prop(chunk, "text", None) or ""
    return f"{header}\n{text}" if header else text
