"""Unit tests for Golden Set v0 schema and split validation (M0.8)."""

from pathlib import Path

import yaml


def get_golden_v0_path() -> Path:
    # Resolve relative to test directory
    path = Path(__file__).parent.parent.parent / "evals" / "datasets" / "golden_v0.yaml"
    return path


def test_golden_v0_exists_and_loads() -> None:
    path = get_golden_v0_path()
    assert path.is_file(), f"golden_v0.yaml not found at {path}"
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    assert data["dataset"] == "footnote-golden"
    assert data["version"] in ("v0", "v0.1")
    assert "questions" in data


def test_golden_v0_question_counts_and_splits() -> None:
    path = get_golden_v0_path()
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    questions = data["questions"]

    assert len(questions) == 30, f"Expected 30 questions, found {len(questions)}"

    dev_questions = [q for q in questions if q.get("split") == "dev"]
    heldout_questions = [q for q in questions if q.get("split") == "heldout"]

    assert len(dev_questions) == 20, f"Expected 20 dev questions, found {len(dev_questions)}"
    assert len(heldout_questions) == 10, f"Expected 10 heldout questions, found {len(heldout_questions)}"


def test_golden_v0_row_template_fields() -> None:
    path = get_golden_v0_path()
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    questions = data["questions"]

    allowed_splits = {"dev", "heldout"}
    allowed_risks = {"high", "medium", "n/a"}

    allowed_behaviors = {
        "answer",
        "refusal",
        "absence",
        "dont_know_period",
        "idk",
        "answer_with_fiscal_year_statement",
    }

    for q in questions:
        qid = q.get("id")
        assert qid, "Every question must have an id"
        assert q.get("split") in allowed_splits, f"Question {qid} invalid split: {q.get('split')}"
        assert q.get("type"), f"Question {qid} missing type"
        assert q.get("risk") in allowed_risks, f"Question {qid} invalid risk: {q.get('risk')}"
        assert q.get("scenario"), f"Question {qid} missing scenario"
        assert q.get("question"), f"Question {qid} missing question text"
        assert q.get("expected_behavior") in allowed_behaviors, f"Question {qid} invalid expected_behavior: {q.get('expected_behavior')}"


def test_golden_v0_header_counts_match_actual() -> None:
    path = get_golden_v0_path()
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    counts = data.get("counts", {})
    questions = data["questions"]

    assert counts.get("total") == len(questions)
    assert counts.get("by_split", {}).get("dev") == sum(1 for q in questions if q["split"] == "dev")
    assert counts.get("by_split", {}).get("heldout") == sum(1 for q in questions if q["split"] == "heldout")
