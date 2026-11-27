"""Unit tests for M3 Step 4: Claim-support check inside the sentence loop (§6a, §8b).

Required test name from docs/todo.md & docs/backend-rules-detail.md:
- test_claim_support_rejects_wrong_claim_with_correct_number
"""

from __future__ import annotations

import json
import uuid
from collections.abc import AsyncIterator

import httpx
import pytest

from app.auth.scope import AccessScope
from app.core.config import settings
from app.graph.nodes.claim_check import verify_claim_support
from app.grounding.stream_validator import (
    ClaimSupportResult,
    sentence_requires_claim_check,
    stream_validated_sentences,
    validate_sentence_with_claim_support,
)
from app.safety.scope_check import BLOCK_MESSAGES


class DummyChunk:
    def __init__(
        self,
        text: str,
        *,
        ticker: str = "AAPL",
        fy: int = 2025,
        page: int = 23,
        section: str = "Item 7",
        company_name: str = "Apple Inc.",
    ) -> None:
        self.text = text
        self.company_ticker = ticker
        self.fiscal_year = fy
        self.printed_page = page
        self.section = section
        self.header = f"{ticker} | 10-K | FY{fy} | {section}"
        self.metadata_ = {"form": "10-K", "company_name": company_name}


def _scope() -> AccessScope:
    return AccessScope(user_id=uuid.uuid4(), role="analyst", allowed_tickers=frozenset({"AAPL"}))


async def _token_chunks(parts: list[str]) -> AsyncIterator[str]:
    for part in parts:
        yield part


@pytest.mark.asyncio
async def test_claim_support_rejects_wrong_claim_with_correct_number() -> None:
    """Wrong directional/entity claim carrying exact passage numbers must be rejected inside sentence loop.

    Architecture §6a: 'A correct number attached to a wrong claim (revenue rose about a segment
    that fell) passes deterministic number checks; claim-support check must catch and reject it.'
    """
    chunks = [
        DummyChunk(
            "Mac net sales were $29,984 million in fiscal 2025, down 3% from the prior year. "
            "iPhone net sales were $209,586 million in fiscal 2025, up 4%.",
            fy=2025,
            page=23,
        )
    ]

    # Exact numbers "$29,984" and "4%" BOTH appear verbatim in [P1], so deterministic checks alone pass;
    # the claim is wrong because Mac fell 3%, while iPhone was the segment up 4%.
    wrong_claim = "Mac net sales rose 4% to $29,984 million in fiscal 2025 [P1]."
    right_claim = "Mac net sales were $29,984 million in fiscal 2025, down 3% from the prior year [P1]."

    async def mock_verifier(clean_sentence: str, cited_texts: list[str]) -> ClaimSupportResult:
        if "rose 4%" in clean_sentence and "Mac" in clean_sentence:
            return ClaimSupportResult(
                supported=False,
                reason="Mac net sales were down 3%, not up 4%",
                claim_check_ms=12.4,
            )
        return ClaimSupportResult(supported=True, claim_check_ms=9.1)

    # 1. Single-sentence check: rejects wrong claim, records claim_check_ms latency
    bad_res = await validate_sentence_with_claim_support(
        wrong_claim,
        chunks,
        scope=_scope(),
        claim_verifier=mock_verifier,
    )
    assert bad_res.is_valid is False
    assert bad_res.reason == "Mac net sales were down 3%, not up 4%"
    assert bad_res.claim_check_ms == 12.4

    # 2. First sentence fails -> single silent retry succeeds when corrected
    attempts: list[int] = []

    def retry_factory(attempt: int) -> AsyncIterator[str]:
        attempts.append(attempt)
        if attempt == 1:
            return _token_chunks([wrong_claim])
        return _token_chunks([right_claim])

    retry_events = [
        ev
        async for ev in stream_validated_sentences(
            retry_factory,
            chunks,
            scope=_scope(),
            claim_verifier=mock_verifier,
        )
    ]
    assert attempts == [1, 2]
    assert [e.type for e in retry_events] == ["sentence", "done"]
    assert retry_events[0].text == right_claim
    assert retry_events[0].claim_check_ms == 9.1
    assert retry_events[1].withheld is False

    # 3. Later sentence fails -> validated first sentence stays emitted, zero retry, remainder withheld
    later_calls = 0

    def later_fail_factory(attempt: int) -> AsyncIterator[str]:
        nonlocal later_calls
        later_calls += 1
        return _token_chunks([f"{right_claim} ", wrong_claim])

    later_events = [
        ev
        async for ev in stream_validated_sentences(
            later_fail_factory,
            chunks,
            scope=_scope(),
            claim_verifier=mock_verifier,
        )
    ]
    assert later_calls == 1
    assert [e.type for e in later_events] == ["sentence", "notice", "done"]
    assert later_events[0].text == right_claim
    assert later_events[1].notice_kind == "withheld"
    assert later_events[1].text == BLOCK_MESSAGES["withheld"]
    assert later_events[2].withheld is True


@pytest.mark.asyncio
async def test_claim_support_triggers_only_on_figures_or_comparisons() -> None:
    """Non-numeric prose sentences skip claim verifier; comparison/figure sentences invoke it."""
    assert sentence_requires_claim_check("Apple designs consumer hardware [P1].") is False
    assert sentence_requires_claim_check("Services revenue was higher than last year [P1].") is True
    assert sentence_requires_claim_check("iPhone revenue was $209,586 million [P1].") is True

    chunks = [DummyChunk("Apple designs and sells consumer electronics and software.", fy=2025, page=1)]
    verifier_calls = 0

    async def spy_verifier(clean_sentence: str, cited_texts: list[str]) -> ClaimSupportResult:
        nonlocal verifier_calls
        verifier_calls += 1
        return ClaimSupportResult(supported=True, claim_check_ms=5.0)

    res = await validate_sentence_with_claim_support(
        "Apple designs consumer hardware [P1].",
        chunks,
        scope=_scope(),
        claim_verifier=spy_verifier,
    )
    assert res.is_valid is True
    assert res.claim_check_ms is None
    assert verifier_calls == 0


@pytest.mark.asyncio
async def test_claim_support_guardrail_down_fails_closed() -> None:
    """When claim-support guardrail errors on a high-risk figure claim, stream fails closed (§8b)."""
    chunks = [DummyChunk("iPhone net sales were $209,586 million in fiscal 2025.", fy=2025, page=23)]

    async def failing_verifier(clean_sentence: str, cited_texts: list[str]) -> ClaimSupportResult:
        raise httpx.ReadTimeout("verifier timeout")

    def factory(attempt: int) -> AsyncIterator[str]:
        return _token_chunks(["iPhone net sales were $209,586 million in fiscal 2025 [P1]."])

    events = [
        ev
        async for ev in stream_validated_sentences(
            factory,
            chunks,
            scope=_scope(),
            claim_verifier=failing_verifier,
        )
    ]
    assert [e.type for e in events] == ["notice", "done"]
    assert events[0].notice_kind == "guardrail_down"
    assert events[0].text == BLOCK_MESSAGES["guardrail_down"]
    assert events[1].withheld is True


@pytest.mark.asyncio
async def test_verify_claim_support_http_client_and_egress_guard(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """verify_claim_support enforces egress guard and parses JSON verifier verdicts hermetically."""
    monkeypatch.setattr(settings, "OPENAI_BASE_URL", "https://proxy.example/api/v1")
    with pytest.raises(PermissionError, match="Refusing to send non-public data"):
        await verify_claim_support(
            "Mac net sales rose 4% [P1].",
            ["Mac net sales fell 3%."],
            is_public_data=False,
        )

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        assert "Mac net sales rose 4%" in body["messages"][1]["content"]
        return httpx.Response(
            200,
            json={
                "choices": [
                    {
                        "message": {
                            "role": "assistant",
                            "content": '{"supported": false, "reason": "Passage says Mac fell 3%, not rose 4%"}'
                        }
                    }
                ]
            },
        )

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    res = await verify_claim_support(
        "Mac net sales rose 4% [P1].",
        ["Mac net sales fell 3%."],
        is_public_data=True,
        http_client=client,
    )
    await client.aclose()
    assert res.supported is False
    assert res.reason == "Passage says Mac fell 3%, not rose 4%"
    assert res.claim_check_ms >= 0.0
