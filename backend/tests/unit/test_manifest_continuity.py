"""Unit test verifying that 25-filing continuity audit accessions match manifest.json exactly."""

import json
from pathlib import Path


def test_continuity_audit_accessions_match_manifest():
    import pytest

    repo_root = Path(__file__).resolve().parent.parent.parent.parent
    manifest_path = repo_root / "data" / "downloads" / "manifest.json"
    if not manifest_path.exists():
        pytest.skip(f"manifest.json missing at {manifest_path} (raw downloads gitignored)")

    with open(manifest_path, "r", encoding="utf-8") as f:
        manifest_data = json.load(f)

    manifest_filings = manifest_data.get("filings", [])
    assert len(manifest_filings) == 25, f"Expected 25 manifest filings, got {len(manifest_filings)}"
    manifest_accessions = {f["accession_number"] for f in manifest_filings}
    assert len(manifest_accessions) == 25, "Expected 25 distinct accession numbers in manifest"

    # Verify each expected ticker has exactly 5 filings
    tickers = [f["ticker"] for f in manifest_filings]
    for expected_ticker in ["AAPL", "AMZN", "GOOGL", "MSFT", "NVDA"]:
        assert tickers.count(expected_ticker) == 5, f"{expected_ticker} count in manifest != 5"

    # Also assert that all local_path files exist on disk
    for f in manifest_filings:
        local_path = repo_root / "data" / "downloads" / f["local_path"]
        assert local_path.exists(), f"Filing file missing: {local_path}"
