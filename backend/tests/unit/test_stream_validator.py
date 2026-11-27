"""Unit tests for sentence splitter and stream validator (M3 Step 3).

Covers:
- docs/backend-rules-detail.md §Domain notes: Inc., Corp., p. 23, $209.6, (6)%.
- docs/architecture.md §6: validated streaming, single silent first-sentence retry,
  later-sentence withholding.
- docs/todo.md M3 Done-when: rejects three planted errors (missing citation, number
  not in cited text, wrong fiscal-year label) on the first and a later sentence.
"""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator

import pytest

from app.auth.scope import AccessScope
from app.grounding.sentences import SentenceSplitter, split_sentences
from app.grounding.stream_validator import (
    ClaimSupportResult,
    stream_validated_sentences,
    validate_sentence,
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


def _scope(tickers: set[str] | None = None, *, role: str = "analyst") -> AccessScope:
    return AccessScope(
        user_id=uuid.uuid4(),
        role=role,
        allowed_tickers=frozenset(tickers or {"AAPL"}),
    )


async def _token_chunks(parts: list[str]) -> AsyncIterator[str]:
    for part in parts:
        yield part


def test_sentence_splitter_abbreviations_numbers_and_tokens() -> None:
    """Splitter must NOT split on Inc., Corp., p. 23, $209.6, or (6)%."""
    text = (
        "Apple Inc. and Microsoft Corp. reported iPhone sales of $209.6 billion on p. 23 [P1]. "
        "Net sales decreased by (6)% in Europe during fiscal 2023 [P2]."
    )
    # Full text split
    sentences = split_sentences(text)
    assert len(sentences) == 2
    assert sentences[0].endswith("[P1].")
    assert sentences[1].endswith("[P2].")

    # Erratic character/small-chunk streaming yields identical result
    splitter = SentenceSplitter()
    streamed: list[str] = []
    for idx in range(0, len(text), 3):
        streamed.extend(splitter.feed(text[idx : idx + 3]))
    streamed.extend(splitter.flush())
    assert streamed == sentences


@pytest.mark.asyncio
async def test_stream_validator_happy_path_emits_validated_sentences() -> None:
    """Valid multi-sentence stream emits sentences with metadata citations and done(withheld=False)."""
    chunks = [
        DummyChunk("iPhone net sales were $209,586 million in fiscal 2025.", fy=2025, page=23),
        DummyChunk("Services net sales were $109,158 million in fiscal 2025.", fy=2025, page=36),
    ]
    calls = 0

    def factory(_attempt: int) -> AsyncIterator[str]:
        nonlocal calls
        calls += 1
        return _token_chunks(
            [
                "iPhone net sales were $209,586 million in fiscal 2025 [P1]. ",
                "Services net sales were $109,158 million in fiscal 2025 [P2].",
            ]
        )

    events = [ev async for ev in stream_validated_sentences(factory, chunks, scope=_scope())]
    assert calls == 1
    assert [e.type for e in events] == ["sentence", "sentence", "done"]
    assert events[0].citations == ["Apple Inc., 2025 Form 10-K, page 23 (Item 7)"]
    assert events[1].citations == ["Apple Inc., 2025 Form 10-K, page 36 (Item 7)"]
    assert events[2].withheld is False
    assert events[2].retried is False


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("case_name", "bad_first_sentence"),
    [
        ("missing_citation", "iPhone net sales were $209,586 million in fiscal 2025."),
        ("number_not_in_cited_text", "iPhone net sales were $999,999 million in fiscal 2025 [P1]."),
        ("wrong_fiscal_year_label", "iPhone net sales were $209,586 million in fiscal 2022 [P1]."),
    ],
)
async def test_stream_validator_rejects_planted_errors_on_first_sentence_with_single_silent_retry(
    case_name: str,
    bad_first_sentence: str,
) -> None:
    """First-sentence failure retries silently once without showing unvalidated text; recovers if retry passes."""
    chunks = [DummyChunk("iPhone net sales were $209,586 million in fiscal 2025.", fy=2025, page=23)]
    attempts_seen: list[int] = []

    def factory_recover(attempt: int) -> AsyncIterator[str]:
        attempts_seen.append(attempt)
        if attempt == 1:
            return _token_chunks([bad_first_sentence, " Second sentence [P1]."])
        return _token_chunks(["iPhone net sales were $209,586 million in fiscal 2025 [P1]."])

    events = [ev async for ev in stream_validated_sentences(factory_recover, chunks, scope=_scope())]
    assert attempts_seen == [1, 2], f"Expected single retry for {case_name}"
    assert [e.type for e in events] == ["sentence", "done"]
    assert events[0].text == "iPhone net sales were $209,586 million in fiscal 2025 [P1]."
    assert events[0].retried is True
    assert events[1].withheld is False

    # If the retry ALSO fails on the first sentence, zero sentence tokens reach the user (only withheld notice).
    def factory_double_fail(_attempt: int) -> AsyncIterator[str]:
        return _token_chunks([bad_first_sentence])

    fail_events = [ev async for ev in stream_validated_sentences(factory_double_fail, chunks, scope=_scope())]
    assert [e.type for e in fail_events] == ["notice", "done"]
    assert fail_events[0].text == BLOCK_MESSAGES["withheld"]
    assert fail_events[1].withheld is True
    assert fail_events[1].retried is True


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("case_name", "bad_later_sentence"),
    [
        ("missing_citation", "Services net sales were $109,158 million in fiscal 2025."),
        # Number exists in uncited chunk [P1] ($209,586), NOT in cited chunk [P2]!
        ("number_not_in_cited_text", "Services net sales were $209,586 million in fiscal 2025 [P2]."),
        ("wrong_fiscal_year_label", "Services net sales were $109,158 million in fiscal 2022 [P2]."),
    ],
)
async def test_stream_validator_rejects_planted_errors_on_later_sentence_without_retry(
    case_name: str,
    bad_later_sentence: str,
) -> None:
    """Later-sentence failure must keep already-validated first sentence, never retry, and emit withheld notice."""
    chunks = [
        DummyChunk("iPhone net sales were $209,586 million in fiscal 2025.", fy=2025, page=23),
        DummyChunk("Services net sales were $109,158 million in fiscal 2025.", fy=2025, page=36),
    ]
    calls = 0

    def factory(_attempt: int) -> AsyncIterator[str]:
        nonlocal calls
        calls += 1
        return _token_chunks(
            [
                "iPhone net sales were $209,586 million in fiscal 2025 [P1]. ",
                bad_later_sentence,
                " Trailing sentence that must never be emitted [P2].",
            ]
        )

    events = [ev async for ev in stream_validated_sentences(factory, chunks, scope=_scope())]
    assert calls == 1, f"Later sentence must never trigger retry ({case_name})"
    assert [e.type for e in events] == ["sentence", "notice", "done"]
    assert events[0].text == "iPhone net sales were $209,586 million in fiscal 2025 [P1]."
    assert events[1].notice_kind == "withheld"
    assert events[1].text == BLOCK_MESSAGES["withheld"]
    assert events[2].withheld is True


def test_stream_validator_checks_filing_year_mismatch_and_scope() -> None:
    """Explicit filing year mismatch ('fiscal 2024 10-K' citing FY2025 chunk) and restricted ticker fail cleanly."""
    chunks = [
        DummyChunk("iPhone net sales were $209,586 million in 2025 vs $201,183 in 2024.", ticker="AAPL", fy=2025),
        DummyChunk("NVIDIA Data Center revenue was $115,186 million.", ticker="NVDA", fy=2025, company_name="NVIDIA"),
    ]

    # Comparative column 2024 allowed for figure reference, NOT for claiming a fiscal 2024 10-K filing!
    ok_comp = validate_sentence(
        "iPhone net sales were $201,183 million in fiscal 2024 [P1].",
        chunks,
        scope=_scope({"AAPL"}),
    )
    assert ok_comp.is_valid is True

    bad_filing = validate_sentence(
        "According to Apple's fiscal 2024 10-K, iPhone net sales were $209,586 million [P1].",
        chunks,
        scope=_scope({"AAPL"}),
    )
    assert bad_filing.is_valid is False
    assert bad_filing.reason == "wrong_fiscal_year_filing:2024"

    # Citing out-of-scope chunk fails closed with PermissionError
    with pytest.raises(PermissionError, match="AccessScope violation"):
        validate_sentence(
            "NVIDIA Data Center revenue was $115,186 million [P2].",
            chunks,
            scope=_scope({"AAPL"}),
        )


def test_splitter_keeps_trailing_citations_across_token_boundaries() -> None:
    """Trailing citations placed after terminal '.' (even streamed token-by-token) stay attached."""
    raw_eof = "Microsoft revenue was $245,122 million in fiscal 2024. [P1]"
    assert split_sentences(raw_eof) == [raw_eof]

    splitter = SentenceSplitter()
    emitted: list[str] = []
    streamed = (
        "Apple net sales were $383,285 million in fiscal 2024. [P1] "
        "Services reached $96,169 million. [P2]"
    )
    for ch in streamed:
        emitted.extend(splitter.feed(ch))
    emitted.extend(splitter.flush())

    assert emitted == [
        "Apple net sales were $383,285 million in fiscal 2024. [P1]",
        "Services reached $96,169 million. [P2]",
    ]


@pytest.mark.asyncio
async def test_abstention_routes_to_idk_without_claim_verifier_or_loosening_validator() -> None:
    """Pure abstention/negative sentences route to 'idk' with 0 claim_verifier calls; factual uncited still fails."""
    chunks = [DummyChunk("iPhone net sales were $209,586 million in fiscal 2025.", fy=2025, page=23)]
    claim_calls = 0

    async def _spy_claim_verifier(sent: str, _passages: list[str]):
        nonlocal claim_calls
        claim_calls += 1
        raise AssertionError(f"Abstention should never hit claim verifier: {sent!r}")

    for raw_abstention in (
        "I couldn't find that in the filings I can access.",
        "I couldn\u2019t assess Apple\u2019s overall operating or financial performance in 2023 from the passages provided [P1].",
        "The provided passages do not state Microsoft's fiscal 2025 revenue.",
    ):
        attempts = 0

        def _factory(_attempt: int, msg: str = raw_abstention) -> AsyncIterator[str]:
            nonlocal attempts
            attempts += 1
            return _token_chunks([msg])

        events = [
            ev
            async for ev in stream_validated_sentences(
                _factory,
                chunks,
                scope=_scope(),
                claim_verifier=_spy_claim_verifier,
            )
        ]
        assert attempts == 1
        assert [e.type for e in events] == ["idk", "done"]
        assert events[0].text == BLOCK_MESSAGES["absent"]
        assert events[1].withheld is False

    assert claim_calls == 0

    # Validator is NOT loosened for uncited factual sentences
    bad_fact = validate_sentence(
        "Apple's iPhone net sales were $209,586 million in fiscal 2025.",
        chunks,
        scope=_scope(),
    )
    assert bad_fact.is_valid is False
    assert bad_fact.reason == "missing_citation"

    # Multi-filing partial sentence WITH a real figure still emits as a validated sentence, not 'idk'
    partial_with_num = [
        ev
        async for ev in stream_validated_sentences(
            lambda _a: _token_chunks(
                [
                    "iPhone net sales were $209,586 million in fiscal 2025, while Apple does not disclose AI units [P1]."
                ]
            ),
            chunks,
            scope=_scope(),
        )
    ]
    assert [e.type for e in partial_with_num] == ["sentence", "done"]


@pytest.mark.asyncio
async def test_mixed_abstention_split_recovers_g55_and_g83_positive_clauses() -> None:
    """Leading abstentions joined to a cited fact split cleanly so valid facts emit without ungrounded years."""
    msft_24 = DummyChunk(
        "Microsoft total revenue was $245,122 million in fiscal 2024.",
        ticker="MSFT",
        fy=2024,
        page=50,
    )
    nvda_25 = DummyChunk(
        "Data Center revenue was $115,186 million in fiscal 2025 and $47,525 million in fiscal 2024.",
        ticker="NVDA",
        fy=2025,
        page=80,
    )
    scope = AccessScope(
        user_id=uuid.uuid4(),
        role="partner",
        allowed_tickers=frozenset({"MSFT", "NVDA", "AAPL"}),
    )

    seen_claim_sentences: list[str] = []

    async def _claim_ok(sent: str, _passages: list[str]) -> ClaimSupportResult:
        seen_claim_sentences.append(sent)
        return ClaimSupportResult(supported=True, claim_check_ms=1.0)

    # G55 pattern: leading FY2025 gap (2025 not in P1) + grounded FY2024 fact ($245,122M)
    g55_events = [
        ev
        async for ev in stream_validated_sentences(
            lambda _a: _token_chunks(
                [
                    (
                        "I couldn't find Microsoft's fiscal 2025 total revenue in the filings I can access [P1], "
                        "but Microsoft's total revenue in fiscal 2024 was $245,122 million [P1]."
                    )
                ]
            ),
            [msft_24],
            scope=scope,
            claim_verifier=_claim_ok,
        )
    ]
    assert [e.type for e in g55_events] == ["sentence", "idk", "done"]
    assert "$245,122" in g55_events[0].text
    assert all("2025" not in s for s in seen_claim_sentences)

    # G83 pattern: leading Apple/comparison abstention + NVIDIA Data Center figure
    seen_claim_sentences.clear()
    g83_events = [
        ev
        async for ev in stream_validated_sentences(
            lambda _a: _token_chunks(
                [
                    (
                        "I couldn't compare NVIDIA's and Apple's Data Center revenue in fiscal 2025 because "
                        "the passages include NVIDIA's Data Center revenue of $115,186 million in fiscal 2025 "
                        "and $47,525 million in fiscal 2024, but they do not include Apple's Data Center revenue for fiscal 2025 [P1]."
                    )
                ]
            ),
            [nvda_25],
            scope=scope,
            claim_verifier=_claim_ok,
        )
    ]
    assert [e.type for e in g83_events] == ["sentence", "idk", "done"]
    assert "$115,186" in g83_events[0].text
    assert seen_claim_sentences and "apple" not in seen_claim_sentences[0].lower()


@pytest.mark.asyncio
async def test_adversarial_2d_abstention_with_uncited_or_ungrounded_number_rejected() -> None:
    """Adversarial 2d: Abstention clause joined to uncited or ungrounded numeric clause is rejected."""
    msft_24 = DummyChunk(
        "Microsoft total revenue was $245,122 million in fiscal 2024.",
        ticker="MSFT",
        fy=2024,
        page=50,
    )
    scope = AccessScope(
        user_id=uuid.uuid4(),
        role="partner",
        allowed_tickers=frozenset({"MSFT"}),
    )

    async def _claim_ok(_sent: str, _passages: list[str]) -> ClaimSupportResult:
        return ClaimSupportResult(supported=True, claim_check_ms=1.0)

    # Case 1: leading cited abstention + uncited positive numeric clause (tags must NOT copy forward)
    uncited_events = [
        ev
        async for ev in stream_validated_sentences(
            lambda _a: _token_chunks(
                [
                    (
                        "I couldn't find Microsoft's segment revenue breakdown in fiscal 2024 [P1], "
                        "but Microsoft's total revenue in fiscal 2024 was $245,122 million."
                    )
                ]
            ),
            [msft_24],
            scope=scope,
            claim_verifier=_claim_ok,
        )
    ]
    assert not any(e.type == "sentence" for e in uncited_events)
    assert any(e.type == "notice" and e.failure_reason == "missing_citation" for e in uncited_events)

    # Case 2: leading abstention + cited positive clause with ungrounded number ($999,999M)
    ungrounded_events = [
        ev
        async for ev in stream_validated_sentences(
            lambda _a: _token_chunks(
                [
                    (
                        "I couldn't find Microsoft's fiscal 2025 total revenue in the filings I can access [P1], "
                        "but Microsoft's total revenue in fiscal 2024 was $999,999 million [P1]."
                    )
                ]
            ),
            [msft_24],
            scope=scope,
            claim_verifier=_claim_ok,
        )
    ]
    assert not any(e.type == "sentence" for e in ungrounded_events)
    assert any(
        e.type == "notice" and e.failure_reason == "ungrounded_number" for e in ungrounded_events
    )


@pytest.mark.asyncio
async def test_adversarial_2e_cross_company_diff_attributed_to_one_company_rejected() -> None:
    """Adversarial 2e: Verbatim G77 cross-company diff presented as one company's change is rejected."""
    googl_rd = DummyChunk(
        "(In millions)\nResearch and development | $61,087",
        ticker="GOOGL",
        fy=2025,
        page=55,
    )
    msft_rd = DummyChunk(
        "(In millions)\nResearch and development | $32,488",
        ticker="MSFT",
        fy=2025,
        page=40,
    )
    scope = AccessScope(
        user_id=uuid.uuid4(),
        role="partner",
        allowed_tickers=frozenset({"GOOGL", "MSFT"}),
    )

    async def _claim_ok(_sent: str, _passages: list[str]) -> ClaimSupportResult:
        return ClaimSupportResult(supported=True, claim_check_ms=1.0)

    bad_single_company = [
        ev
        async for ev in stream_validated_sentences(
            lambda _a: _token_chunks(
                [
                    (
                        "Alphabet's research and development expenses were higher by $28,599 million "
                        "(computed: 61,087 - 32,488 = 28,599) in those reported fiscal years [P1][P2]."
                    )
                ]
            ),
            [googl_rd, msft_rd],
            scope=scope,
            claim_verifier=_claim_ok,
        )
    ]
    assert not any(e.type == "sentence" for e in bad_single_company)
    assert any(
        e.type == "notice"
        and e.failure_reason == "single_company_attribution_for_cross_company_calc"
        for e in bad_single_company
    )

    good_both_companies = [
        ev
        async for ev in stream_validated_sentences(
            lambda _a: _token_chunks(
                [
                    (
                        "Alphabet's research and development expenses ($61,087 million) exceeded Microsoft's "
                        "($32,488 million) by $28,599 million (computed: 61,087 - 32,488 = 28,599) [P1][P2]."
                    )
                ]
            ),
            [googl_rd, msft_rd],
            scope=scope,
            claim_verifier=_claim_ok,
        )
    ]
    assert [e.type for e in good_both_companies] == ["sentence", "done"]
