"""Unit test to ensure question IDs in docs/todo.md and docs/m1-predictions.md
accurately match the verbatim question keywords in golden_v0.yaml.
Prevents hallucinated or corrupted question descriptions.
"""

import re
from pathlib import Path

import yaml


def test_todo_and_predictions_question_keywords():
    root = Path(__file__).resolve().parents[3]
    golden_path = root / "backend" / "evals" / "datasets" / "golden_v0.yaml"
    todo_path = root / "docs" / "todo.md"
    pred_path = root / "docs" / "m1-predictions.md"

    assert golden_path.exists(), f"Missing golden dataset: {golden_path}"
    assert todo_path.exists(), f"Missing todo.md: {todo_path}"
    assert pred_path.exists(), f"Missing m1-predictions.md: {pred_path}"

    with open(golden_path, encoding="utf-8") as f:
        golden = yaml.safe_load(f)
    golden_map = {q["id"]: q for q in golden["questions"]}

    todo_text = todo_path.read_text(encoding="utf-8")
    pred_text = pred_path.read_text(encoding="utf-8")

    # Distinctive mandatory keyword requirements for questions referenced in reports/predictions
    expected_keywords = {
        "G01": ["iphone", "net sales"],
        "G03": ["aws", "operating income"],
        "G04": ["aws", "net sales"],
        "G06": ["search", "revenue"],
        "G07": ["total revenue"],
        "G09": ["data center"],
        "G11": ["services", "net sales"],
        "G12": ["direct customers"],
        "G14": ["export controls"],
        "G15": ["datacenter capacity", "suppliers"],
        "G16": ["iphone net sales"],
        "G18": ["amazon", "alphabet"],
        "G19": ["services net sales"],
        "G28": ["apple"],
        "G30": ["msft revnue"],
    }

    # Slice out the M2.1 prediction table section
    m21_section_match = re.search(r"### Pre-Registered 15-Question Prediction Table(.*?)(###|\Z)", pred_text, re.DOTALL)
    assert m21_section_match is not None, "M2.1 Prediction Table missing in m1-predictions.md"
    table_text = m21_section_match.group(1)

    # Verify that in m1-predictions.md prediction table, each G-id row contains its mandatory keywords
    for qid, keywords in expected_keywords.items():
        assert qid in golden_map, f"{qid} must exist in golden_v0.yaml"
        pattern = rf"\|\s*\*\*{qid}\*\*\s*\|([^|\n]+)\|"
        match = re.search(pattern, table_text)
        assert match is not None, f"Question {qid} must have a row in m1-predictions.md table"
        row_content = match.group(1).lower()
        for kw in keywords:
            assert kw.lower() in row_content, (
                f"Prediction table row for {qid} is missing keyword '{kw}'. Row: {row_content}"
            )

    # Verify that todo.md line 65 failure labels match the 4 misses accurately
    todo_failures = re.search(r"Failure causes for the 4 misses.*", todo_text)
    assert todo_failures is not None, "Failure causes line missing in todo.md"
    failures_line = todo_failures.group(0).lower()

    assert "g14" in failures_line and "export controls" in failures_line
    assert "g16" in failures_line and "iphone net sales" in failures_line
    assert "g18" in failures_line and "amazon" in failures_line and "alphabet" in failures_line
    assert "g19" in failures_line and "services net sales" in failures_line

    # Verify that previously hallucinated inaccurate labels DO NOT exist anywhere in todo.md or m1-predictions.md
    forbidden_corruptions = [
        "shipping costs",  # previously hallucinated for G04
        "productivity and business processes",  # previously hallucinated for G07
        "compute & networking",  # previously hallucinated for G09
        "alphabet total revenues",  # previously hallucinated for G11
        "msft fy25 vs googl fy24 cloud",  # previously hallucinated for G18
        "aapl ipad revenue",  # previously hallucinated for G19
    ]
    for bad in forbidden_corruptions:
        assert bad not in todo_text.lower(), f"Forbidden hallucinated phrase '{bad}' found in todo.md"
        assert bad not in pred_text.lower(), f"Forbidden hallucinated phrase '{bad}' found in m1-predictions.md"

    # Verify that in both M2.1 and M2.2 prediction tables, question text matches golden_v0.yaml VERBATIM
    tables_to_check = [
        ("M2.1", r"### Pre-Registered 15-Question Prediction Table(.*?)(###|\Z)"),
        ("M2.2", r"### Pre-Registered Per-Question Prediction Table \(15 Evaluable Dev Questions\)(.*?)(###|\Z)"),
    ]
    for label, sec_regex in tables_to_check:
        sec_match = re.search(sec_regex, pred_text, re.DOTALL)
        assert sec_match is not None, f"Missing section '{label}' in m1-predictions.md"
        sub_text = sec_match.group(1)
        for qid in expected_keywords:
            gold_q = golden_map[qid]["question"].strip()
            pattern = rf"\|\s*\*\*{qid}\*\*\s*\|\s*\*([^*]+)\*\s*\|"
            m = re.search(pattern, sub_text)
            assert m is not None, f"Could not find question text cell for {qid} in {label} table"
            extracted_text = m.group(1).strip()
            assert extracted_text == gold_q, (
                f"Question {qid} in {label} prediction table does not match golden_v0.yaml verbatim.\n"
                f"Extracted: {extracted_text!r}\n"
                f"Expected:  {gold_q!r}"
            )
