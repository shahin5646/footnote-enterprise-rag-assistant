"""Unit test verifying absence of v2 chunks in production (M1 Item 3).

Verifies that:
1. Committed CI fixtures (ci_chunks.json.gz) contain strictly 0 v2 chunks (all are c_v1_).
2. Production chunker configuration in chunker.py is locked to v1 (TARGET=2400, MAX=3200).
3. Chunk ID computation in chunker.py strictly produces c_v1_ prefixed IDs.
"""

from __future__ import annotations

import gzip
import json
from pathlib import Path

from app.ingestion.chunker import (
    CHUNKER_VERSION,
    MAX_CHUNK_CHARS,
    TARGET_CHUNK_CHARS,
    compute_chunk_id,
)

FIXTURES_DIR = Path(__file__).resolve().parent.parent / "fixtures"
CHUNKS_GZ_PATH = FIXTURES_DIR / "ci_chunks.json.gz"


def test_ci_fixture_contains_zero_v2_chunks() -> None:
    """Committed fixture chunks must all be c_v1_ and contain zero c_v2_ chunks."""
    assert CHUNKS_GZ_PATH.exists(), f"Missing fixture file: {CHUNKS_GZ_PATH}"
    with gzip.open(CHUNKS_GZ_PATH, "rb") as fp:
        chunks = json.loads(fp.read().decode("utf-8"))

    assert len(chunks) > 0, "Fixture chunks must not be empty"
    v2_chunks = [c for c in chunks if c.get("id", "").startswith("c_v2_")]
    assert len(v2_chunks) == 0, f"Found {len(v2_chunks)} v2 chunks in fixture; expected 0"

    v1_chunks = [c for c in chunks if c.get("id", "").startswith("c_v1_")]
    assert len(v1_chunks) == len(chunks), "All fixture chunks must have c_v1_ prefix"


def test_chunker_version_and_caps_are_v1() -> None:
    """Production chunker constants must be locked to v1 with 500-800 token character caps."""
    assert CHUNKER_VERSION == "v1"
    assert TARGET_CHUNK_CHARS == 2400  # ~600 tokens
    assert MAX_CHUNK_CHARS == 3200  # ~800 tokens


def test_chunk_id_generation_is_strictly_v1() -> None:
    """compute_chunk_id must produce deterministic IDs with the c_v1_ prefix."""
    cid = compute_chunk_id("0000320193-25-000079", page_index=1, chunk_index_in_page=0)
    assert cid.startswith("c_v1_"), f"Generated chunk ID must start with 'c_v1_', got {cid}"
    assert len(cid) == 29  # "c_v1_" (5) + 24 hex chars = 29 chars
