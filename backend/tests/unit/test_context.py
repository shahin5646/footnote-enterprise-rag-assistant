"""Unit tests for context building, deduplication, token budgeting, and ordering stability (Milestone 2).

Architecture reference: docs/architecture.md section 8a.
"""

from __future__ import annotations

import random
import uuid

import pytest

from app.auth.scope import AccessScope
from app.db.models import Chunk
from app.graph.nodes.generate import generate_grounded_answer
from app.retrieval.context import (
    assemble_context,
    build_stable_context_order,
    dedupe_chunks,
    fit_chunks_to_context_budget,
)


def make_chunk(
    chunk_id: str,
    ticker: str = "AAPL",
    fy: int = 2024,
    page: int = 10,
    section: str = "Item 7",
    text: str = "Sample chunk text",
    header: str = "AAPL | 10-K | FY2024 | Item 7",
    relevance_score: float | None = None,
    distance: float | None = None,
    accession: str | None = None,
) -> Chunk:
    meta: dict[str, str] = {
        "form": "10-K",
        "company_name": "Apple Inc.",
        "source_url": "https://www.sec.gov/Archives/edgar/data/320193/test-10k.htm",
    }
    if accession is not None:
        meta["accession"] = accession
    c = Chunk(
        id=chunk_id,
        sector="Technology",
        company_ticker=ticker,
        fiscal_year=fy,
        printed_page=page,
        section=section,
        kind="text",
        header=header,
        text=text,
        metadata_=meta,
    )
    if relevance_score is not None:
        c.relevance_score = relevance_score
    if distance is not None:
        c.distance = distance
    return c


def test_dedupe() -> None:
    """Test dedupe_chunks deduplicates by (accession, page, normalized text hash), never text alone.

    Requirements:
    1. Two identical-text chunks from NVDA FY24 and FY25 both survive.
    2. Same-accession duplicates (same accession, page, text) collapse.
    3. Duplicate chunk IDs collapse.
    4. Rank order of first occurrences is preserved.
    """
    nvda_risk_text = "The U.S. government has announced changes to export controls regarding high performance chips."

    # Two identical-text chunks from NVDA FY24 and NVDA FY25
    c_nvda_fy24 = make_chunk(
        "c_nvda_24_p10",
        ticker="NVDA",
        fy=2024,
        page=10,
        accession="0001045810-24-000029",
        text=nvda_risk_text,
    )
    c_nvda_fy25 = make_chunk(
        "c_nvda_25_p10",
        ticker="NVDA",
        fy=2025,
        page=10,
        accession="0001045810-25-000023",
        text=nvda_risk_text,
    )
    # Same-accession duplicate of FY24 p10 (different chunk ID, identical content key)
    c_nvda_fy24_dup = make_chunk(
        "c_nvda_24_p10_dup",
        ticker="NVDA",
        fy=2024,
        page=10,
        accession="0001045810-24-000029",
        text="  the u.s.   government has announced changes to export controls regarding high performance chips. ",
    )
    # Duplicate ID
    c_nvda_fy24_id_dup = make_chunk(
        "c_nvda_24_p10",
        ticker="NVDA",
        fy=2024,
        page=12,
        accession="0001045810-24-000029",
        text="Different text with duplicate ID",
    )
    # Unique chunk
    c_unique = make_chunk(
        "c_unique",
        ticker="AAPL",
        fy=2025,
        page=23,
        accession="0000320193-25-000079",
        text="Apple iPhone revenue reached record levels.",
    )

    input_chunks = [c_nvda_fy24, c_nvda_fy25, c_nvda_fy24_dup, c_nvda_fy24_id_dup, c_unique]
    deduped = dedupe_chunks(input_chunks)

    # Both NVDA FY24 and FY25 must survive; same-accession and duplicate IDs collapse; unique survives
    assert len(deduped) == 3
    assert [c.id for c in deduped] == ["c_nvda_24_p10", "c_nvda_25_p10", "c_unique"]
    assert deduped[0].fiscal_year == 2024
    assert deduped[1].fiscal_year == 2025
    assert deduped[2].id == "c_unique"


def test_context_within_token_budget() -> None:
    """Test fit_chunks_to_context_budget drops lowest-ranked passages exceeding token budget."""
    # Each character is ~0.25 tokens (4 chars/token).
    # 200 chars ~ 50 tokens.
    c1 = make_chunk("c1", text="A" * 200, header="")
    c2 = make_chunk("c2", text="B" * 200, header="")
    c3 = make_chunk("c3", text="C" * 200, header="")
    c4 = make_chunk("c4", text="D" * 200, header="")

    # Custom estimator for exact predictability
    def mock_estimator(c: Chunk) -> int:
        return 100

    chunks = [c1, c2, c3, c4]

    # Budget 250 allows exactly 2 chunks (200 tokens total), dropping c3 and c4
    budgeted = fit_chunks_to_context_budget(chunks, token_budget=250, token_estimator=mock_estimator)
    assert len(budgeted) == 2
    assert [c.id for c in budgeted] == ["c1", "c2"]

    # Budget 100 allows exactly 1 chunk
    budgeted_1 = fit_chunks_to_context_budget(chunks, token_budget=100, token_estimator=mock_estimator)
    assert len(budgeted_1) == 1
    assert [c.id for c in budgeted_1] == ["c1"]

    # Budget 0 returns empty list
    assert fit_chunks_to_context_budget(chunks, token_budget=0, token_estimator=mock_estimator) == []

    # Using default estimate_chunk_tokens
    c_small = make_chunk("s1", text="12345678", header="")  # 8 chars -> 2 tokens
    c_large = make_chunk("l1", text="1" * 400, header="")   # 400 chars -> 100 tokens
    res = fit_chunks_to_context_budget([c_small, c_large], token_budget=50)
    assert len(res) == 1
    assert res[0].id == "s1"


def test_shuffle_stability() -> None:
    """Test build_stable_context_order produces deterministic order regardless of input permutation."""
    c1 = make_chunk("chunk_a", relevance_score=0.95, text="Top rank")
    c2 = make_chunk("chunk_b", relevance_score=0.85, text="Second rank")
    c3 = make_chunk("chunk_c", relevance_score=0.75, text="Third rank")
    c4 = make_chunk("chunk_d", relevance_score=0.65, text="Fourth rank")
    c5 = make_chunk("chunk_e", relevance_score=0.65, text="Tied rank tiebreak by id")

    base_list = [c1, c2, c3, c4, c5]
    reference_ordered = build_stable_context_order(base_list)
    expected_ids = [c.id for c in reference_ordered]

    # Deterministic tie-breaker: c4 ('chunk_d') and c5 ('chunk_e') share score 0.65
    assert expected_ids == ["chunk_a", "chunk_b", "chunk_c", "chunk_d", "chunk_e"]

    # Shuffle 10 times with different random seeds
    for seed in range(10):
        rng = random.Random(seed)
        shuffled = list(base_list)
        rng.shuffle(shuffled)
        ordered = build_stable_context_order(shuffled)
        assert [c.id for c in ordered] == expected_ids, f"Shuffle instability detected on seed {seed}"


def test_assemble_context_pipeline() -> None:
    """Test assemble_context end-to-end integration with scope enforcement, dedupe, and budgeting."""
    scope = AccessScope(user_id=uuid.uuid4(), role="analyst", allowed_tickers=frozenset(["AAPL"]))
    c1 = make_chunk("c1", ticker="AAPL", text="First chunk", relevance_score=0.9)
    c2 = make_chunk("c2", ticker="AAPL", text="Duplicate text chunk", relevance_score=0.8)
    c3 = make_chunk("c3", ticker="AAPL", text="duplicate text  chunk", relevance_score=0.7)  # duplicate text
    c4 = make_chunk("c4", ticker="MSFT", text="Unauthorized ticker", relevance_score=0.99)  # out of scope

    # c4 should raise PermissionError during scope enforcement
    with pytest.raises(PermissionError, match=r"AccessScope.*violation"):
        assemble_context([c1, c2, c4], scope=scope)

    # Valid in-scope chunks
    assembled = assemble_context([c1, c2, c3], scope=scope, token_budget=5000)
    assert len(assembled) == 2
    assert [c.id for c in assembled] == ["c1", "c2"]


@pytest.mark.asyncio
async def test_answer_stability_under_passage_shuffle() -> None:
    """Verify shuffled passage inputs yield identical prompt contexts and grounded answers (architecture §8a)."""
    import json

    import httpx

    scope = AccessScope(user_id=uuid.uuid4(), role="analyst", allowed_tickers=frozenset(["AAPL"]))
    base_chunks = [
        make_chunk(
            "c_top",
            ticker="AAPL",
            fy=2025,
            page=23,
            accession="0000320193-25-000079",
            relevance_score=0.95,
            text="iPhone net sales were $209,586 million in fiscal 2025.",
        ),
        make_chunk(
            "c_second",
            ticker="AAPL",
            fy=2025,
            page=24,
            accession="0000320193-25-000079",
            relevance_score=0.88,
            text="Services net sales were $96,169 million in fiscal 2025.",
        ),
        make_chunk(
            "c_third",
            ticker="AAPL",
            fy=2025,
            page=25,
            accession="0000320193-25-000079",
            relevance_score=0.81,
            text="Mac net sales were $31,000 million in fiscal 2025.",
        ),
        make_chunk(
            "c_fourth",
            ticker="AAPL",
            fy=2025,
            page=26,
            accession="0000320193-25-000079",
            relevance_score=0.74,
            text="iPad net sales were $28,000 million in fiscal 2025.",
        ),
    ]

    for strategy in ("rank_order", "best_first_and_last"):
        captured_user_prompts: list[str] = []
        outputs: list[tuple[str, tuple[str, ...], bool]] = []

        def make_handler(prompts_sink: list[str]):
            def handler(request: httpx.Request) -> httpx.Response:
                body = json.loads(request.content)
                prompts_sink.append(body["messages"][1]["content"])
                return httpx.Response(
                    200,
                    json={
                        "id": "chatcmpl-shuffle-test",
                        "model": body["model"],
                        "choices": [
                            {
                                "finish_reason": "stop",
                                "message": {
                                    "role": "assistant",
                                    "content": (
                                        "iPhone net sales were $209,586 million in fiscal 2025 [P1]."
                                    )
                                },
                            }
                        ],
                        "usage": {"prompt_tokens": 200, "completion_tokens": 20, "total_tokens": 220},
                    },
                )

            return handler

        client = httpx.AsyncClient(
            transport=httpx.MockTransport(make_handler(captured_user_prompts)),
        )

        for seed in range(5):
            rng = random.Random(seed)
            shuffled = list(base_chunks)
            rng.shuffle(shuffled)
            assembled = assemble_context(shuffled, scope=scope, strategy=strategy)
            res = await generate_grounded_answer(
                "What were Apple's iPhone net sales in fiscal 2025?",
                assembled,
                http_client=client,
            )
            assert res.number_check.is_verified is True
            outputs.append((res.answer, tuple(res.citations), res.number_check.is_verified))

        await client.aclose()
        assert len(captured_user_prompts) == 5
        assert len(set(captured_user_prompts)) == 1
        assert len(set(outputs)) == 1
