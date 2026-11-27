"""Tier 1 CI Summary Generator.

Executes:
1. Ingestion Guard verification (SHA-256 hashes of 4 ingestion files).
2. Validator Replay on committed golden answers (G01, G03, G04) and 3 negative controls.
3. Formats Markdown summary to stdout and $GITHUB_STEP_SUMMARY with:
   - Faithfulness number labelled 'validator replay on N answers' (M0.13 'Done when').
   - Recall@1, Recall@3, Recall@5 status.
"""

import gzip
import hashlib
import json
import os
import sys
from pathlib import Path

# Add backend/src to path
repo_root = Path(__file__).resolve().parent.parent.parent
sys.path.insert(0, str(repo_root / "backend" / "src"))

from app.graph.nodes.generate import format_chunk_passage
from app.grounding.numbers import verify_numbers_grounded, verify_table_number_units

INGESTION_FILES = [
    "backend/src/app/ingestion/parser.py",
    "backend/src/app/ingestion/chunker.py",
    "backend/src/app/ingestion/pipeline.py",
    "backend/src/app/ingestion/embed.py",
]


def compute_sha256(path: Path) -> str:
    with open(path, "rb") as f:
        # Normalize CRLF to LF so hashes are invariant across Windows and Linux CI checkouts
        content = f.read().replace(b"\r\n", b"\n")
        return hashlib.sha256(content).hexdigest()


def run_tier1_checks() -> dict:
    fixtures_dir = repo_root / "backend" / "tests" / "fixtures"
    metadata_path = fixtures_dir / "ci_fixture_metadata.json"
    replay_path = fixtures_dir / "ci_replay_fixture.json"

    # 1. Ingestion Guard
    guard_passed = True
    guard_errors = []
    with open(metadata_path, encoding="utf-8") as f:
        meta = json.load(f)
    expected_hashes = meta.get("ingestion_file_hashes", {})

    for rel_path, exp_hash in expected_hashes.items():
        fp = repo_root / rel_path
        if not fp.exists():
            guard_passed = False
            guard_errors.append(f"Missing file: {rel_path}")
            continue
        act_hash = compute_sha256(fp)
        if act_hash != exp_hash:
            guard_passed = False
            guard_errors.append(
                f"Hash mismatch: {rel_path} (exp {exp_hash[:8]}, got {act_hash[:8]})"
            )

    # Validator Replay
    with open(replay_path, encoding="utf-8") as f:
        replay_items = json.load(f)

    chunks_gz_path = fixtures_dir / "ci_chunks.json.gz"
    with gzip.open(chunks_gz_path, "rb") as f:
        raw_chunks = json.loads(f.read().decode("utf-8"))
    chunk_passages = {c["id"]: format_chunk_passage(c) for c in raw_chunks}

    pos_items = [it for it in replay_items if it.get("expected_verified")]
    neg_items = [it for it in replay_items if not it.get("expected_verified")]

    pos_passed = 0
    for it in pos_items:
        passages = [chunk_passages[cid] for cid in it["chunk_ids"]]
        res = verify_numbers_grounded(it["answer"], passages)
        unit_res = verify_table_number_units(it["answer"], passages)
        if res.is_verified and unit_res.is_valid:
            pos_passed += 1

    # Negative controls
    neg_passed = 0
    # Negative 1: Altered number in G01
    g01 = next(it for it in pos_items if it["id"] == "G01")
    g01_passages = [chunk_passages[cid] for cid in g01["chunk_ids"]]
    bad_num_ans = g01["answer"].replace("$209,586", "$209,999")
    if not verify_numbers_grounded(bad_num_ans, g01_passages).is_verified:
        neg_passed += 1

    # Negative 2: Bare unscaled number in G01
    unscaled_ans = "Apple’s iPhone net sales were $209,586 in fiscal 2025."
    if not verify_table_number_units(unscaled_ans, g01_passages).is_valid:
        neg_passed += 1

    # Negative 3: G16 cross-chunk arithmetic ($17,613)
    g16 = next(it for it in neg_items if it["id"] == "G16")
    g16_passages = [chunk_passages[cid] for cid in g16["chunk_ids"]]
    if not verify_numbers_grounded(g16["answer"], g16_passages).is_verified:
        neg_passed += 1

    faithfulness_pct = (pos_passed / len(pos_items)) * 100.0 if pos_items else 0.0

    return {
        "guard_passed": guard_passed,
        "guard_errors": guard_errors,
        "ingestion_files_count": len(expected_hashes),
        "pos_count": len(pos_items),
        "pos_passed": pos_passed,
        "neg_count": 3,
        "neg_passed": neg_passed,
        "faithfulness_pct": faithfulness_pct,
        "query_vectors_ready": False,  # Waiting on gateway top-up
    }


def format_tier1_backend_summary(results: dict) -> str:
    guard_status = (
        "PASS" if results["guard_passed"] else f"FAIL ({'; '.join(results['guard_errors'])})"
    )
    faith_str = f"{results['faithfulness_pct']:.1f}% ({results['pos_passed']}/{results['pos_count']} verified)"
    label_str = f"validator replay on {results['pos_count']} answers"
    replay_status = (
        "PASS"
        if results["pos_passed"] == results["pos_count"]
        else f"FAIL ({results['pos_count'] - results['pos_passed']} unverified)"
    )
    neg_status = (
        "PASS"
        if results["neg_passed"] == results["neg_count"]
        else f"FAIL ({results['neg_count'] - results['neg_passed']} missed)"
    )

    if results["pos_passed"] == results["pos_count"]:
        replay_note = f"**{label_str}**; all positive groundings confirmed"
    else:
        replay_note = f"**{label_str}**; {results['pos_count'] - results['pos_passed']} answer(s) unverified"

    if results["neg_passed"] == results["neg_count"]:
        neg_note = "Altered number, unscaled table figure, G16 cross-chunk arithmetic"
    else:
        neg_note = f"Failed to reject {results['neg_count'] - results['neg_passed']} negative control(s)"

    recall_1 = "[Integration job]"
    recall_3 = "[Integration job]"
    recall_5 = "[Integration job]"

    return f"""## Tier 1 CI Verification Summary

| Gate Check | Metric / Target | Status | Note |
| :--- | :---: | :---: | :--- |
| **Ingestion Guard** | SHA-256 of 4 ingestion files | **{guard_status}** | Shallow CI compatible; zero git history required |
| **Validator Replay** | Faithfulness: **{faith_str}** | **{replay_status}** | {replay_note} |
| **Negative Controls** | 3 of 3 rejected | **{neg_status}** | {neg_note} |
| **Recall@1** | {recall_1} | **INFO** | Baseline measurement (n=3); see Integration job |
| **Recall@3** | {recall_3} | **INFO** | Floor 100% (3/3); see Integration job |
| **Recall@5** | {recall_5} | **INFO** | Floor 100% (3/3); see Integration job |

*Committed Fixture Excerpts:* 455 chunks + embeddings + query vectors (1.54 MB) cataloged in `docs/sec-excerpts-manifest.md` under 3.0 MB limit.
"""


def main():
    results = run_tier1_checks()
    summary_md = format_tier1_backend_summary(results)
    print(summary_md)

    # Write to $GITHUB_STEP_SUMMARY if available
    summary_path = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary_path:
        with open(summary_path, "a", encoding="utf-8") as f:
            f.write(summary_md + "\n")

    if (
        not results["guard_passed"]
        or results["pos_passed"] < results["pos_count"]
        or results["neg_passed"] < 3
    ):
        sys.exit(1)

    print("Tier 1 checks completed successfully.")


if __name__ == "__main__":
    main()
