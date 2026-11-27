"""Unit tests for Tier 1 Ingestion Guard.

Monitors SHA-256 hashes of the 4 ingestion source files:
- backend/src/app/ingestion/parser.py
- backend/src/app/ingestion/chunker.py
- backend/src/app/ingestion/pipeline.py
- backend/src/app/ingestion/embed.py

Works in shallow CI clones without git history.
"""

import hashlib
import json
from pathlib import Path


# Paths relative to repo root or backend root
def get_paths():
    cur = Path(__file__).resolve()
    # cur is in backend/tests/unit/
    backend_dir = cur.parent.parent.parent
    repo_root = backend_dir.parent
    metadata_path = backend_dir / "tests" / "fixtures" / "ci_fixture_metadata.json"
    return repo_root, backend_dir, metadata_path


def compute_sha256(path: Path) -> str:
    with open(path, "rb") as f:
        # Normalize CRLF to LF so hashes are invariant across Windows and Linux CI checkouts
        content = f.read().replace(b"\r\n", b"\n")
        return hashlib.sha256(content).hexdigest()


def verify_ingestion_files(
    repo_root: Path, metadata_path: Path, override_hashes: dict[str, str] | None = None
) -> tuple[bool, str]:
    if not metadata_path.exists():
        return False, f"Fixture metadata file missing: {metadata_path}"

    with open(metadata_path, "r", encoding="utf-8") as f:
        meta = json.load(f)

    expected_hashes = override_hashes or meta.get("ingestion_file_hashes", {})
    if not expected_hashes:
        return False, "No ingestion_file_hashes found in metadata"

    # Pass 1: Missing path check - must NEVER pass on missing paths
    for rel_path in expected_hashes:
        file_path = repo_root / rel_path
        if not file_path.exists():
            return False, f"Monitored ingestion file does not exist: {rel_path}"

    # Pass 2: Content hash check
    for rel_path, expected_hash in expected_hashes.items():
        file_path = repo_root / rel_path
        actual_hash = compute_sha256(file_path)
        if actual_hash != expected_hash:
            return False, (
                f"Ingestion file content modified: {rel_path} "
                f"(expected {expected_hash[:8]}, got {actual_hash[:8]}). "
                "Run `uv run python scripts/export_ci_fixtures.py` and commit updated fixtures."
            )

    return True, f"Ingestion guard passed: all {len(expected_hashes)} files match fixture hashes."


def test_guard_passes_on_clean_current_files():
    repo_root, _, metadata_path = get_paths()
    ok, msg = verify_ingestion_files(repo_root, metadata_path)
    assert ok, f"Clean files check failed: {msg}"


def test_guard_fails_on_missing_monitored_file():
    repo_root, _, metadata_path = get_paths()
    with open(metadata_path, "r", encoding="utf-8") as f:
        meta = json.load(f)
    bad_hashes = dict(meta["ingestion_file_hashes"])
    bad_hashes["backend/src/app/ingestion/nonexistent_file.py"] = (
        "0000000000000000000000000000000000000000000000000000000000000000"
    )

    ok, msg = verify_ingestion_files(repo_root, metadata_path, override_hashes=bad_hashes)
    assert not ok, "Guard must fail on missing monitored paths"
    assert "Monitored ingestion file does not exist" in msg


def test_guard_fails_when_content_hash_mismatches():
    repo_root, _, metadata_path = get_paths()
    with open(metadata_path, "r", encoding="utf-8") as f:
        meta = json.load(f)
    bad_hashes = dict(meta["ingestion_file_hashes"])
    # Modify expected hash for parser.py
    bad_hashes["backend/src/app/ingestion/parser.py"] = (
        "badhash1234567890abcdef1234567890abcdef1234567890abcdef12345678"
    )

    ok, msg = verify_ingestion_files(repo_root, metadata_path, override_hashes=bad_hashes)
    assert not ok, "Guard must fail when file content hash mismatches"
    assert "Ingestion file content modified" in msg


def test_guard_detects_uncommitted_file_edit():
    repo_root, _, metadata_path = get_paths()
    # Simulate an edit to chunker.py by providing a bogus expected hash
    with open(metadata_path, "r", encoding="utf-8") as f:
        meta = json.load(f)
    bad_hashes = dict(meta["ingestion_file_hashes"])
    bad_hashes["backend/src/app/ingestion/chunker.py"] = (
        "fedcba9876543210fedcba9876543210fedcba9876543210fedcba9876543210"
    )

    ok, msg = verify_ingestion_files(repo_root, metadata_path, override_hashes=bad_hashes)
    assert not ok, "Guard must fail when local edits change the hash"
    assert "chunker.py" in msg
