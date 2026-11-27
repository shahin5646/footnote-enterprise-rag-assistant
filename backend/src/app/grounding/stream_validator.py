"""Sentence-by-sentence stream validator with single silent first-sentence retry.

Architecture reference: docs/architecture.md §§6, 6a, 8b; docs/industry-plan.md M3 Done-when.
Zero model imports. Validates citations, numeric grounding, fiscal-year labels, and optional
claim-support verification before any sentence reaches the client stream.
"""

from __future__ import annotations

import re
import time
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any, Literal

from app.auth.scope import AccessScope
from app.core.chunks import chunk_passage_text, chunk_prop
from app.grounding.citations import format_citation_from_chunk
from app.grounding.numbers import (
    compute_facts_for_passages,
    extract_numbers,
    is_year_token,
    normalize_numeric_token,
    verify_numbers_grounded,
)
from app.grounding.sentences import SentenceSplitter
from app.safety.scope_check import BLOCK_MESSAGES

# Matches both "[P1]" (internal QA prompt tag) and "[1]" (architecture §6 tag).
_CITATION_TAG_PATTERN = re.compile(r"\[(P?)(\d+)\]")

# Matches explicit filing identity year references (e.g. "fiscal 2024 10-K", "2024 Form 10-K").
_FILING_YEAR_PATTERN = re.compile(
    r"\b(?:fiscal\s+(20\d{2})\s+(?:Form\s+)?10-[KQ]|(20\d{2})\s+Form\s+10-[KQ])\b",
    re.IGNORECASE,
)

# Matches explicit fiscal-year qualifiers in claims (e.g. "fiscal 2024", "FY2024", "FY24").
_FISCAL_YEAR_LABEL_PATTERN = re.compile(
    r"\b(?:fiscal\s+(?:year\s+)?(20\d{2})|FY\s*(20\d{2})|FY\s*(\d{2}))\b",
    re.IGNORECASE,
)

# Comparison trigger terms from docs/architecture.md §6a ("Claim-support check").
_COMPARISON_PATTERN = re.compile(
    r"\b(?:up|down|higher|lower|than|change)\b",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class ClaimSupportResult:
    """Result from checking whether cited passages support the claim's meaning."""

    supported: bool
    reason: str | None = None
    claim_check_ms: float = 0.0


ClaimSupportVerifier = Callable[[str, list[str]], Awaitable[ClaimSupportResult]]


@dataclass(frozen=True)
class SentenceValidationResult:
    """Validation decision for a single streamed sentence."""

    is_valid: bool
    reason: str | None = None
    citations: list[str] = field(default_factory=list)
    unverified_numbers: list[str] = field(default_factory=list)
    grounded_figures: list[str] = field(default_factory=list)
    computed_facts: list[str] = field(default_factory=list)
    claim_check_ms: float | None = None
    guardrail_down: bool = False


@dataclass(frozen=True)
class ValidatedStreamEvent:
    """SSE-ready validated stream event."""

    type: Literal["sentence", "notice", "idk", "done"]
    text: str = ""
    citations: list[str] = field(default_factory=list)
    notice_kind: str | None = None
    withheld: bool = False
    retried: bool = False
    claim_check_ms: float | None = None
    failure_reason: str | None = None
    unverified_numbers: list[str] = field(default_factory=list)
    grounded_figures: list[str] = field(default_factory=list)
    computed_facts: list[str] = field(default_factory=list)
    withheld_sentence: str = ""
    generated_text: str = ""


_ABSTENTION_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"\bi\s+could(?:n't|n\u2019t|\s+not)\s+(?:find|assess|determine|verify|compare)\b", re.IGNORECASE),
    re.compile(
        r"\b(?:unable|cannot|can't|can\u2019t)\s+(?:to\s+)?(?:assess|determine|find|answer|compare)\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"\b(?:do|does|did)\s+not\s+(?:contain|provide|state|disclose|show|include)\s+"
        r"(?:sufficient\s+|enough\s+|overall\s+|explicit\s+|any\s+)?",
        re.IGNORECASE,
    ),
    re.compile(r"\bno\s+(?:sufficient\s+)?evidence\s+(?:was\s+)?found\b", re.IGNORECASE),
)

_MIXED_ABSTENTION_SPLIT_RE = re.compile(
    r"(?:,\s*(?:but|however|while|although|though)\b|;\s*(?:however|but|while)?\b|\bbecause\s+)",
    re.IGNORECASE,
)


def _has_non_year_number(text: str) -> bool:
    for tok in extract_numbers(text):
        if not is_year_token(tok, normalize_numeric_token(tok)):
            return True
    return False


_COMPANY_NAME_ALIASES: dict[str, tuple[str, ...]] = {
    "AAPL": ("aapl", "apple"),
    "AMZN": ("amzn", "amazon"),
    "GOOGL": ("googl", "alphabet", "google"),
    "MSFT": ("msft", "microsoft"),
    "NVDA": ("nvda", "nvidia"),
}


def split_mixed_abstention(sentence: str) -> list[str]:
    """Split a mixed '<abstention>, but <cited fact>' sentence into grounded clauses before abstention.

    Positive clauses validate through the normal validator and claim verifier without years or missing
    entities from the abstention clause; the trailing abstention clause still routes to 'idk'.
    """
    if not any(p.search(sentence) for p in _ABSTENTION_PATTERNS):
        return [sentence]
    if is_abstention_sentence(sentence):
        return [sentence]

    raw_parts = [p.strip(" ,;") for p in _MIXED_ABSTENTION_SPLIT_RE.split(sentence) if p.strip(" ,;")]
    if len(raw_parts) < 2:
        return [sentence]
    # Preserve leading-positive mixed sentences intact; only split leading abstentions followed by cited facts.
    if not any(p.search(clean_sentence_for_display(raw_parts[0])) for p in _ABSTENTION_PATTERNS):
        return [sentence]

    # Never borrow tags backward from a leading negative clause onto an uncited positive clause;
    # still split the sentence so uncited or ungrounded positive clauses fail validation on their own.
    positive_parts: list[str] = []
    abstention_parts: list[str] = []
    for idx_part, part in enumerate(raw_parts):
        clean_part = clean_sentence_for_display(part)
        if not clean_part:
            continue
        is_neg = any(p.search(clean_part) for p in _ABSTENTION_PATTERNS)
        has_own_tag = bool(_CITATION_TAG_PATTERN.search(part))
        has_metric = _has_non_year_number(clean_part) or has_own_tag
        if is_neg:
            abstention_parts.append(part if part.endswith((".", "!", "?")) else f"{part}.")
        elif has_metric:
            pos = part.rstrip(".!?").strip()
            if not has_own_tag:
                # Only inherit tags from trailing clauses after this positive clause, never from leading clause.
                after_tags = "".join(
                    f"[{p}{i}]" for tp in raw_parts[idx_part + 1 :] for p, i in _CITATION_TAG_PATTERN.findall(tp)
                )
                if after_tags:
                    pos = f"{pos} {after_tags}"
            if pos and pos[0].islower() and (len(pos) == 1 or not pos[1].isupper()):
                pos = pos[0].upper() + pos[1:]
            positive_parts.append(f"{pos}.")
        else:
            abstention_parts.append(part if part.endswith((".", "!", "?")) else f"{part}.")

    if positive_parts and abstention_parts:
        return [*positive_parts, *abstention_parts]
    return [sentence]


def is_abstention_sentence(sentence: str) -> bool:
    """Return True only when a sentence purely states inability to find/assess without numeric metric claims."""
    clean = clean_sentence_for_display(sentence)
    if not clean or _has_non_year_number(clean):
        return False

    norm_clean = re.sub(r"\s+", " ", clean.replace("\u2019", "'")).strip().rstrip(".!?").lower()
    norm_absent = BLOCK_MESSAGES["absent"].replace("\u2019", "'").strip().rstrip(".!?").lower()
    if norm_clean == norm_absent:
        return True
    return any(p.search(clean) for p in _ABSTENTION_PATTERNS)


def clean_sentence_for_display(sentence: str) -> str:
    """Strip internal [P#]/[#] passage markers and normalize punctuation spacing for user display."""
    stripped = re.sub(r"\s*(?:\[P?\d+\])+", "", sentence)
    collapsed = re.sub(r"\s{2,}", " ", stripped).strip()
    return re.sub(r"\s+([.,;:!?])", r"\1", collapsed)


def sentence_requires_claim_check(sentence: str) -> bool:
    """Return True when a tag-stripped sentence states a figure or comparison (§6a)."""
    clean = _CITATION_TAG_PATTERN.sub("", sentence).strip()
    if not clean:
        return False
    return bool(extract_numbers(clean) or _COMPARISON_PATTERN.search(clean))


def _chunk_fiscal_year(chunk: Any) -> int | None:
    fy = chunk_prop(chunk, "fiscal_year", None)
    return int(fy) if fy is not None else None


def _chunk_ticker(chunk: Any) -> str:
    t = chunk_prop(chunk, "company_ticker", None) or (
        chunk.get("ticker") if isinstance(chunk, dict) else ""
    ) or ""
    return str(t).strip().upper()


def _resolve_sentence_chunks(
    sentence: str,
    chunks_by_index: dict[int, Any],
    scope: AccessScope,
) -> tuple[list[Any], str | None]:
    """Resolve [P1]/[1] markers in sentence, verifying existence and AccessScope."""
    matches = _CITATION_TAG_PATTERN.findall(sentence)
    if not matches:
        return [], "missing_citation"

    cited_chunks: list[Any] = []
    seen_indices: set[int] = set()
    for _prefix, idx_str in matches:
        idx = int(idx_str)
        if idx not in chunks_by_index:
            return [], f"invalid_citation_index:{idx}"
        chunk = chunks_by_index[idx]
        if not scope.is_unrestricted:
            ticker = _chunk_ticker(chunk)
            if not ticker or not scope.allows_ticker(ticker):
                raise PermissionError(
                    f"AccessScope violation in stream validator: ticker {ticker!r} not in scope."
                )
        if idx not in seen_indices:
            seen_indices.add(idx)
            cited_chunks.append(chunk)

    return cited_chunks, None


def _verify_fiscal_year_labels(sentence: str, cited_chunks: list[Any]) -> str | None:
    """Verify stated fiscal years match cited passage metadata or comparative table/body years."""
    metadata_years = {fy for fy in (_chunk_fiscal_year(c) for c in cited_chunks) if fy is not None}
    passage_texts = " ".join(chunk_passage_text(c) for c in cited_chunks)
    mentioned_years = {int(y) for y in re.findall(r"\b(20\d{2})\b", passage_texts)}

    # 1. Explicit filing identity claims ("fiscal 2024 10-K" / "2024 Form 10-K") must match chunk metadata
    for m in _FILING_YEAR_PATTERN.finditer(sentence):
        filing_year = int(m.group(1) or m.group(2))
        if filing_year not in metadata_years:
            return f"wrong_fiscal_year_filing:{filing_year}"

    # 2. General fiscal-year figure labels must match metadata OR appear in the cited passage text/columns
    for m in _FISCAL_YEAR_LABEL_PATTERN.finditer(sentence):
        raw_y = m.group(1) or m.group(2)
        year = int(raw_y) if raw_y is not None else 2000 + int(m.group(3))
        if year not in metadata_years and year not in mentioned_years:
            return f"wrong_fiscal_year_label:{year}"

    return None


def _collect_verified_figures(
    clean_sentence: str,
    cited_chunks: list[Any],
    grounded_numbers: list[str],
    calculated_values: list[str],
) -> list[str]:
    """Build display-safe verified cited figures (excluding bare calendar years)."""
    figures: list[str] = []
    seen: set[str] = set()
    chunk_pairs = [(format_citation_from_chunk(c), chunk_passage_text(c)) for c in cited_chunks]
    all_nums = [*grounded_numbers, *calculated_values]
    for tok in all_nums:
        norm = normalize_numeric_token(tok)
        if is_year_token(tok, norm):
            continue
        m_unit = re.search(
            rf"{re.escape(tok)}(?:\s+(?:trillion|billion|million|thousand)s?)?",
            clean_sentence,
            re.IGNORECASE,
        )
        fig_text = m_unit.group(0).strip() if m_unit else tok
        matching_cits = [cit for cit, body in chunk_pairs if tok in body or (norm and norm in body)]
        entry = f"{fig_text} ({'; '.join(matching_cits)})" if matching_cits else fig_text
        if entry not in seen:
            seen.add(entry)
            figures.append(entry)
    return figures


def _check_cross_company_attribution(clean_sentence: str, cited_chunks: list[Any]) -> str | None:
    """Require all cited companies to be named when comparing across multiple companies."""
    cited_tickers = {_chunk_ticker(c) for c in cited_chunks if _chunk_ticker(c)}
    if len(cited_tickers) < 2:
        return None
    lower_clean = clean_sentence.lower()
    missing = [
        t
        for t in sorted(cited_tickers)
        if not any(
            re.search(rf"\b{re.escape(alias)}\b", lower_clean)
            for alias in _COMPANY_NAME_ALIASES.get(t, (t.lower(),))
        )
    ]
    return "single_company_attribution_for_cross_company_calc" if missing else None


def _validate_deterministic(
    sentence: str,
    chunks: list[Any],
    *,
    scope: AccessScope,
) -> tuple[SentenceValidationResult, str, list[str]]:
    """Run synchronous citation, numeric, and fiscal-year checks."""
    chunks_by_index = {idx: c for idx, c in enumerate(chunks, start=1)}

    cited_chunks, cit_err = _resolve_sentence_chunks(sentence, chunks_by_index, scope)
    if cit_err is not None:
        return SentenceValidationResult(is_valid=False, reason=cit_err), "", []

    clean_sentence = _CITATION_TAG_PATTERN.sub("", sentence).strip()
    cited_texts = [chunk_passage_text(c) for c in cited_chunks]
    computed_fact_lines = [f.summary_line for f in compute_facts_for_passages(cited_chunks)]
    num_res = verify_numbers_grounded(clean_sentence, cited_texts, cited_chunks=cited_chunks)
    verified_figs = _collect_verified_figures(
        clean_sentence,
        cited_chunks,
        num_res.grounded_numbers,
        [c.value for c in num_res.calculated_numbers],
    )
    if not num_res.is_verified:
        return (
            SentenceValidationResult(
                is_valid=False,
                reason="ungrounded_number",
                unverified_numbers=list(num_res.unverified_numbers),
                grounded_figures=verified_figs,
                computed_facts=computed_fact_lines,
            ),
            clean_sentence,
            cited_texts,
        )

    label_err = _verify_fiscal_year_labels(clean_sentence, cited_chunks) or (
        _check_cross_company_attribution(clean_sentence, cited_chunks)
        if num_res.calculated_numbers
        else None
    )
    if label_err is not None:
        return (
            SentenceValidationResult(
                is_valid=False,
                reason=label_err,
                grounded_figures=verified_figs,
                computed_facts=computed_fact_lines,
            ),
            clean_sentence,
            cited_texts,
        )

    citations = list(dict.fromkeys(format_citation_from_chunk(c) for c in cited_chunks))
    return (
        SentenceValidationResult(
            is_valid=True,
            citations=citations,
            grounded_figures=verified_figs,
            computed_facts=computed_fact_lines,
        ),
        clean_sentence,
        cited_texts,
    )


def validate_sentence(
    sentence: str,
    chunks: list[Any],
    *,
    scope: AccessScope,
) -> SentenceValidationResult:
    """Validate one sentence deterministically for citations, numbers, and fiscal-year labels (§6)."""
    res, _, _ = _validate_deterministic(sentence, chunks, scope=scope)
    return res


async def validate_sentence_with_claim_support(
    sentence: str,
    chunks: list[Any],
    *,
    scope: AccessScope,
    claim_verifier: ClaimSupportVerifier | None = None,
) -> SentenceValidationResult:
    """Validate one sentence deterministically, then check claim support for figures/comparisons (§6a)."""
    det_res, clean_sentence, cited_texts = _validate_deterministic(sentence, chunks, scope=scope)
    if not det_res.is_valid:
        return det_res

    if claim_verifier is None or not sentence_requires_claim_check(sentence):
        return det_res

    t0 = time.perf_counter()
    try:
        support = await claim_verifier(clean_sentence, cited_texts)
    except Exception:  # noqa: BLE001
        elapsed_ms = (time.perf_counter() - t0) * 1000.0
        # Fail closed when claim-support guardrail is unavailable on high-risk claims (§8b).
        return SentenceValidationResult(
            is_valid=False,
            reason="claim_verifier_down",
            claim_check_ms=elapsed_ms,
            guardrail_down=True,
        )

    elapsed_ms = support.claim_check_ms if support.claim_check_ms > 0.0 else (time.perf_counter() - t0) * 1000.0
    if not support.supported:
        return SentenceValidationResult(
            is_valid=False,
            reason=support.reason or "unsupported_claim",
            claim_check_ms=elapsed_ms,
        )

    return SentenceValidationResult(
        is_valid=True,
        citations=det_res.citations,
        grounded_figures=det_res.grounded_figures,
        computed_facts=det_res.computed_facts,
        claim_check_ms=elapsed_ms,
    )


async def _collect_validated_attempt(
    token_stream: AsyncIterator[str],
    chunks: list[Any],
    scope: AccessScope,
    claim_verifier: ClaimSupportVerifier | None = None,
    raw_tokens_out: list[str] | None = None,
) -> AsyncIterator[tuple[str, SentenceValidationResult | Literal["idk"]]]:
    """Buffer tokens into sentences cleanly, split mixed abstentions, and route pure abstentions to 'idk'."""
    async def _emit_clauses(
        sentence_text: str,
    ) -> AsyncIterator[tuple[str, SentenceValidationResult | Literal["idk"]]]:
        for sub in split_mixed_abstention(sentence_text):
            if is_abstention_sentence(sub):
                yield sub, "idk"
            else:
                yield sub, await validate_sentence_with_claim_support(
                    sub, chunks, scope=scope, claim_verifier=claim_verifier
                )

    splitter = SentenceSplitter()
    async for token in token_stream:
        if raw_tokens_out is not None:
            raw_tokens_out.append(token)
        for sent in splitter.feed(token):
            async for item in _emit_clauses(sent):
                yield item
    for rem in splitter.flush():
        async for item in _emit_clauses(rem):
            yield item


def _build_withheld_notice(
    sent: str,
    validation: SentenceValidationResult,
    raw_tokens: list[str],
    *,
    notice_kind: Literal["withheld", "guardrail_down"],
    retried: bool,
) -> ValidatedStreamEvent:
    """Build a withheld or guardrail_down notice event with attached validation diagnostics."""
    return ValidatedStreamEvent(
        type="notice",
        text=BLOCK_MESSAGES[notice_kind],
        notice_kind=notice_kind,
        withheld=True,
        retried=retried,
        claim_check_ms=validation.claim_check_ms,
        failure_reason=validation.reason,
        unverified_numbers=list(validation.unverified_numbers),
        grounded_figures=list(validation.grounded_figures),
        computed_facts=list(validation.computed_facts),
        withheld_sentence=sent,
        generated_text="".join(raw_tokens).strip() or sent,
    )


async def stream_validated_sentences(
    stream_factory: Callable[[int], AsyncIterator[str]],
    chunks: list[Any],
    *,
    scope: AccessScope,
    claim_verifier: ClaimSupportVerifier | None = None,
) -> AsyncIterator[ValidatedStreamEvent]:
    """Stream sentences only after passing validation, with one silent first-sentence retry (§6/§6a).

    - First sentence fails -> silent retry once (nothing emitted before success).
    - Claim-support guardrail unavailable -> fails closed immediately with BLOCK_MESSAGES["guardrail_down"].
    - Retry fails on first sentence, or any later sentence fails -> withhold remainder and stop.
    """
    emitted_count = 0
    retried = False
    withheld = False

    attempt = 1
    while attempt <= 2:
        first_sentence_failed = False
        attempt_stream = stream_factory(attempt)
        raw_tokens: list[str] = []

        async for sent, validation in _collect_validated_attempt(
            attempt_stream,
            chunks,
            scope,
            claim_verifier=claim_verifier,
            raw_tokens_out=raw_tokens,
        ):
            if validation == "idk":
                yield ValidatedStreamEvent(type="idk", text=BLOCK_MESSAGES["absent"], retried=retried)
                break

            if validation.guardrail_down:
                withheld = True
                yield _build_withheld_notice(
                    sent, validation, raw_tokens, notice_kind="guardrail_down", retried=retried
                )
                yield ValidatedStreamEvent(type="done", withheld=True, retried=retried)
                return

            if validation.is_valid:
                emitted_count += 1
                yield ValidatedStreamEvent(
                    type="sentence",
                    text=sent,
                    citations=validation.citations,
                    retried=retried,
                    grounded_figures=list(validation.grounded_figures),
                    computed_facts=list(validation.computed_facts),
                    claim_check_ms=validation.claim_check_ms,
                )
            else:
                if emitted_count == 0 and attempt == 1:
                    # First sentence failed while nothing has been shown: silently retry once.
                    first_sentence_failed = True
                    retried = True
                    break
                # Either retry failed on first sentence OR a later sentence failed after output began.
                withheld = True
                yield _build_withheld_notice(
                    sent, validation, raw_tokens, notice_kind="withheld", retried=retried
                )
                break

        if first_sentence_failed:
            attempt += 1
            continue
        break

    yield ValidatedStreamEvent(type="done", withheld=withheld, retried=retried)
