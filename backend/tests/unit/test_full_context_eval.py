"""Unit tests for full context baseline evaluation runner (M0.11)."""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from evals.run_full_context import (
    FullContextQuestionResult,
    build_full_context_passage_block,
    format_full_context_report,
    match_facts,
    save_full_context_results,
)


@dataclass
class DummyChunk:
    header: str
    text: str
    printed_page: int
    section: str
    company_ticker: str = "AAPL"
    fiscal_year: int = 2025
    form: str = "10-K"
    kind: str = "text"
    metadata_: dict[str, Any] | None = None
    table_index: int | None = None
    table_part: int | None = None
    filing_id: str = "filing-123"


def test_build_full_context_passage_block() -> None:
    chunks = [
        DummyChunk(
            header="Apple | 10-K | FY2025 | Item 7",
            text="iPhone net sales were $209,586 million.",
            printed_page=23,
            section="Item 7",
            kind="text",
        ),
        DummyChunk(
            header="Apple | 10-K | FY2025 | Item 8",
            text="Total revenue: $391,035 million.",
            printed_page=31,
            section="Item 8",
            kind="table",
            metadata_={"units": "USD millions"},
        ),
    ]

    passages_block, citations, texts = build_full_context_passage_block(chunks)

    assert "[P1]" in passages_block
    assert "[P2]" in passages_block
    assert "[Table Units: USD millions]" in passages_block
    assert "P1" in citations
    assert "P2" in citations
    assert citations["P1"] == "AAPL, 2025 Form 10-K, page 23 (Item 7)"
    assert citations["P2"] == "AAPL, 2025 Form 10-K, page 31 (Item 8)"
    assert len(texts) == 2


def test_match_facts() -> None:
    facts = ["209,586", "201,183", "4%", "(3)%"]
    answer_text = (
        "Apple's iPhone net sales increased to $209,586 million from $201183 million, "
        "a 4% rise, while prior year declined -3%."
    )

    matched, missing = match_facts(facts, answer_text)

    assert "209,586" in matched
    assert "201,183" in matched
    assert "4%" in matched
    assert "(3)%" in matched
    assert len(missing) == 0


def test_match_facts_with_missing() -> None:
    facts = ["107,556", "90,757"]
    answer_text = "AWS net sales in 2024 were $107,556 million."

    matched, missing = match_facts(facts, answer_text)

    assert matched == ["107,556"]
    assert missing == ["90,757"]


def test_format_full_context_report() -> None:
    results = [
        FullContextQuestionResult(
            id="G01",
            type="number_lookup",
            question="iPhone sales?",
            filing="aapl_fy2025",
            accession="0000320193-25-000079",
            answer="iPhone sales were $209,586 million.",
            citations=["AAPL, 2025 Form 10-K, page 23 (Item 7)"],
            finish_reason="stop",
            prompt_tokens=55000,
            completion_tokens=100,
            total_tokens=55100,
            latency_s=2.5,
            cost_usd=0.0417,
            numeric_grounding=True,
            unverified_numbers=[],
            unit_check=True,
            unscaled_numbers=[],
            faithfulness=1.0,
            required_facts=["209,586"],
            matched_required=["209,586"],
            missing_required=[],
            optional_facts=[],
            matched_optional=[],
            missing_optional=[],
        )
    ]

    report = format_full_context_report(results)

    assert "# M0.11 Full-Context Baseline Report" in report
    assert "**G01**" in report
    assert "55,000 / 100" in report
    assert "1/1" in report
    assert "Totals (1 questions):" in report


def test_save_full_context_results(tmp_path: Path) -> None:
    results = [
        FullContextQuestionResult(
            id="G01",
            type="number_lookup",
            question="iPhone sales?",
            filing="aapl_fy2025",
            accession="0000320193-25-000079",
            answer="iPhone sales were $209,586 million.",
            citations=["AAPL, 2025 Form 10-K, page 23 (Item 7)"],
            finish_reason="stop",
            prompt_tokens=55000,
            completion_tokens=100,
            total_tokens=55100,
            latency_s=2.5,
            cost_usd=0.0417,
            numeric_grounding=True,
            unverified_numbers=[],
            unit_check=True,
            unscaled_numbers=[],
            faithfulness=1.0,
        )
    ]

    saved_file = save_full_context_results(results, results_dir=tmp_path)

    assert saved_file.exists()
    assert saved_file.name.endswith(".json")
    assert "_full_context" in saved_file.name

    data = json.loads(saved_file.read_text(encoding="utf-8"))
    assert data["pricing"]["prompt_per_1m"] == 0.75
    assert data["pricing"]["completion_per_1m"] == 4.50
    assert len(data["questions"]) == 1
    assert data["questions"][0]["id"] == "G01"
