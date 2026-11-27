"""Tier 1 Validator Replay unit tests.

Replays committed answers and passage citations against:
- verify_numbers_grounded
- verify_table_number_units

Chunk passages are loaded directly from ci_chunks.json.gz by chunk_id
(single source of truth).
Includes positive controls and 3 mandatory negative controls.
Runs hermetically with 0 API calls.
"""

import gzip
import json
from pathlib import Path

from app.graph.nodes.generate import format_chunk_passage
from app.grounding.numbers import verify_numbers_grounded, verify_table_number_units

FIXTURES_DIR = Path(__file__).resolve().parent.parent / "fixtures"
REPLAY_PATH = FIXTURES_DIR / "ci_replay_fixture.json"
CHUNKS_GZ_PATH = FIXTURES_DIR / "ci_chunks.json.gz"


def load_chunk_passages() -> dict[str, str]:
    with gzip.open(CHUNKS_GZ_PATH, "rb") as f:
        chunks = json.loads(f.read().decode("utf-8"))
    return {c["id"]: format_chunk_passage(c) for c in chunks}


def load_replay_fixture() -> list[dict]:
    with open(REPLAY_PATH, "r", encoding="utf-8") as f:
        return json.load(f)


def test_validator_replay_positive_controls():
    """Verify that committed golden answers for G01, G03, G04 pass grounding checks."""
    items = load_replay_fixture()
    chunk_passages = load_chunk_passages()
    tested_count = 0
    passed_count = 0

    for item in items:
        if not item.get("expected_verified"):
            continue
        tested_count += 1
        passages = [chunk_passages[cid] for cid in item["chunk_ids"]]
        res = verify_numbers_grounded(item["answer"], passages)
        assert res.is_verified, (
            f"Failed grounding check on {item['id']}: unverified={res.unverified_numbers}"
        )

        unit_res = verify_table_number_units(item["answer"], passages)
        assert unit_res.is_valid, (
            f"Failed unit check on {item['id']}: unscaled={unit_res.unscaled_table_numbers}"
        )
        passed_count += 1

    assert tested_count == 3
    # Faithfulness score on positive controls: 1.0 (3 of 3 answers verified)
    faithfulness = passed_count / tested_count
    assert faithfulness == 1.0


def test_negative_control_1_altered_number():
    """Negative Control 1: Altered number in G01 answer ($209,586 -> $209,999) must FAIL."""
    items = {it["id"]: it for it in load_replay_fixture()}
    chunk_passages = load_chunk_passages()
    g01 = items["G01"]
    passages = [chunk_passages[cid] for cid in g01["chunk_ids"]]

    # Mutate verified number $209,586 to $209,999
    bad_answer = g01["answer"].replace("$209,586", "$209,999")
    res = verify_numbers_grounded(bad_answer, passages)

    assert not res.is_verified, "Altered number $209,999 must fail grounding verification"
    assert "$209,999" in res.unverified_numbers


def test_negative_control_2_unscaled_table_number():
    """Negative Control 2: Bare unscaled number in G01 ($209,586 without scale word) must FAIL."""
    items = {it["id"]: it for it in load_replay_fixture()}
    chunk_passages = load_chunk_passages()
    g01 = items["G01"]
    passages = [chunk_passages[cid] for cid in g01["chunk_ids"]]

    # Omit scale word 'million'
    unscaled_answer = "Apple’s iPhone net sales were $209,586 in fiscal 2025."
    res = verify_table_number_units(unscaled_answer, passages)

    assert not res.is_valid, "Bare unscaled table number must fail unit verification"
    assert "$209,586" in res.unscaled_table_numbers


def test_negative_control_3_g16_cross_chunk_arithmetic():
    """Negative Control 3: G16 cross-chunk arithmetic delta ($17,613 = 209,586 - 191,973) must FAIL.

    # Fails due to same-chunk rule; must be revisited when calculated-numbers rule is implemented (M3).
    The answer claims $17,613, which is the 4-year growth in Apple iPhone net sales
    between FY2021 ($191,973M, p.21) and FY2025 ($209,586M, p.23). Because verify_numbers_grounded
    enforces same-chunk provenance for derived formulas, multi-filing arithmetic cannot be verified
    and must be rejected.
    """
    items = {it["id"]: it for it in load_replay_fixture()}
    chunk_passages = load_chunk_passages()
    g16 = items["G16"]
    passages = [chunk_passages[cid] for cid in g16["chunk_ids"]]

    res = verify_numbers_grounded(g16["answer"], passages)

    assert not res.is_verified, "G16 cross-chunk arithmetic delta must fail grounding verification"
    assert any("17,613" in unv for unv in res.unverified_numbers)

