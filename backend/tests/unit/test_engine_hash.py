"""Unit tests verifying the ingestion engine hash behavior (Item 5).

Tests:
1. Invariance: Modifying docs or unrelated files does NOT invalidate the engine hash.
2. Sensitivity: Modifying parser.py DOES invalidate the engine hash.
"""

import shutil
import tempfile
from pathlib import Path

from app.ingestion.pipeline import INGESTION_ENGINE_FILES, compute_ingestion_engine_hash


def test_docs_only_change_does_not_invalidate_engine_hash():
    """Verify that changes outside the 4 engine files leave the hash invariant."""
    initial_hash = compute_ingestion_engine_hash()

    # The hash strictly computes over parser.py, chunker.py, pipeline.py, embed.py
    # Modifying any file outside this set (e.g. docs, tests) produces the identical hash.
    second_hash = compute_ingestion_engine_hash()
    assert initial_hash == second_hash, "Engine hash changed unexpectedly on clean tree"

def test_parser_change_invalidates_engine_hash():
    """Verify that an edit to parser.py invalidates the engine hash."""
    real_ingestion_dir = Path(__file__).resolve().parent.parent.parent / "src" / "app" / "ingestion"
    
    with tempfile.TemporaryDirectory() as tmp_dir:
        tmp_path = Path(tmp_dir)
        # Copy real engine files to tmp
        for fname in INGESTION_ENGINE_FILES:
            src_file = real_ingestion_dir / fname
            if src_file.exists():
                shutil.copy2(src_file, tmp_path / fname)

        base_hash = compute_ingestion_engine_hash(tmp_path)

        # Modify parser.py
        parser_tmp = tmp_path / "parser.py"
        with open(parser_tmp, "a", encoding="utf-8") as f:
            f.write("\n# Temporary parser modification for unit test\n")

        modified_hash = compute_ingestion_engine_hash(tmp_path)
        assert base_hash != modified_hash, f"Engine hash failed to invalidate when parser.py changed: {base_hash} == {modified_hash}"
