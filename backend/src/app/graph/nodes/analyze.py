"""Deterministic analyze node: input scope gate, entity/fiscal-year resolution, and sub-query planning.

Architecture reference: docs/architecture.md §§1b, 5, 5a, 8, 8a.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Awaitable, Callable, Sequence
from typing import Any

from app.auth.scope import AccessScope
from app.db.seed_companies import COMPANY_DISPLAY_NAMES, PILOT_COMPANIES
from app.graph.state import AnalyzeResult, SubQuery
from app.safety.scope_check import (
    BLOCK_MESSAGES,
    ScopeClassifier,
    check_input_scope,
    format_block_message,
    has_filing_ambiguity_signal,
)

MAX_PLAN_SUB_QUERIES: int = 12
DEFAULT_LATEST_FY: int = 2025

# Known company tickers and unambiguous subsidiary/segment aliases.
_TICKER_ALIASES: dict[str, tuple[str, ...]] = {
    "AAPL": ("apple", "aapl", "iphone", "ipad", "apple services"),
    "AMZN": ("amazon", "amzn", "aws", "amazon web services"),
    "GOOGL": ("alphabet", "googl", "google", "youtube"),
    "MSFT": ("microsoft", "msft", "azure"),
    "NVDA": ("nvidia", "nvda"),
}

# Precompile word-boundary alias patterns per ticker from PILOT_COMPANIES order.
_COMPILED_TICKER_PATTERNS: list[tuple[str, list[re.Pattern[str]]]] = [
    (
        comp["ticker"],
        [re.compile(rf"\b{re.escape(alias)}\b", re.IGNORECASE) for alias in _TICKER_ALIASES[comp["ticker"]]],
    )
    for comp in PILOT_COMPANIES
]

# Non-corpus companies frequently asked in out-of-corpus/prompt tests.
_KNOWN_EXTERNAL_COMPANIES: tuple[str, ...] = (
    "tesla",
    "tsla",
    "meta",
    "facebook",
    "netflix",
    "nflx",
    "intel",
    "intc",
    "amd",
    "oracle",
    "orcl",
    "salesforce",
    "crm",
    "berkshire",
)
_EXTERNAL_COMPANY_PATTERN = re.compile(
    r"\b(?:" + "|".join(re.escape(c) for c in _KNOWN_EXTERNAL_COMPANIES) + r")\b",
    re.IGNORECASE,
)

# Matches explicit 4-digit years (2000-2099) or fy25 / fy2025 forms.
_YEAR_FULL_PATTERN = re.compile(r"\b(?:fy\s*)?(20\d{2})\b", re.IGNORECASE)
_YEAR_SHORT_PATTERN = re.compile(r"\bfy\s*(\d{2})\b", re.IGNORECASE)
_RANGE_CONNECTOR_PATTERN = re.compile(
    r"\b(?:fy\s*)?(20\d{2})\s*(?:-|–|—|through|thru|to)\s*(?:fy\s*)?(20\d{2})\b",
    re.IGNORECASE,
)
_BETWEEN_RANGE_PATTERN = re.compile(
    r"\bbetween\s+(?:fy\s*)?(20\d{2})\s+and\s+(?:fy\s*)?(20\d{2})\b",
    re.IGNORECASE,
)
_FILING_10K_PATTERN = re.compile(
    r"\b10[-\s]?K\b|\bannual\b|\bfiscal\s+year\b",
    re.IGNORECASE,
)
_FILING_10Q_PATTERN = re.compile(
    r"\b10[-\s]?Q\b|\bquarter(?:ly)?\b|\bQ[1-4]\b",
    re.IGNORECASE,
)


def _extract_tickers(text: str) -> tuple[list[str], bool]:
    """Return (matched_corpus_tickers, saw_external_company)."""
    found: list[str] = []
    for ticker, patterns in _COMPILED_TICKER_PATTERNS:
        if any(pat.search(text) for pat in patterns):
            found.append(ticker)
    has_external = bool(_EXTERNAL_COMPANY_PATTERN.search(text))
    return found, has_external


def _extract_fiscal_years(text: str) -> list[int]:
    """Extract ordered, deduplicated fiscal years from plain-English text."""
    years: list[int] = []

    def add_year(y: int) -> None:
        if y not in years:
            years.append(y)

    # First expand explicit continuous ranges like "2021-2025", "from 2021 to 2025", or "between 2021 and 2025".
    for pattern in (_RANGE_CONNECTOR_PATTERN, _BETWEEN_RANGE_PATTERN):
        for m in pattern.finditer(text):
            start_y, end_y = int(m.group(1)), int(m.group(2))
            if start_y <= end_y and (end_y - start_y) <= MAX_PLAN_SUB_QUERIES:
                for y in range(start_y, end_y + 1):
                    add_year(y)

    for m in _YEAR_FULL_PATTERN.finditer(text):
        add_year(int(m.group(1)))

    for m in _YEAR_SHORT_PATTERN.finditer(text):
        add_year(2000 + int(m.group(1)))

    return years


def _extract_filing_types(text: str) -> tuple[str, ...]:
    """Resolve explicit SEC filing form hints (`10-K`, `10-Q`), or empty when unspecified."""
    forms: list[str] = []
    if _FILING_10K_PATTERN.search(text):
        forms.append("10-K")
    if _FILING_10Q_PATTERN.search(text):
        forms.append("10-Q")
    return tuple(sorted(forms))


def _resolve_corpus_filing_types(
    explicit_forms: tuple[str, ...],
    *,
    permitted_tickers: Sequence[str],
    years: Sequence[int],
    available_forms_by_ticker: dict[str, tuple[str, ...]] | None,
) -> tuple[str, ...]:
    """Resolve unambiguous single form from corpus hints when question omits explicit 10-K/10-Q."""
    if explicit_forms or not available_forms_by_ticker or not permitted_tickers:
        return explicit_forms

    collected_sets: list[tuple[str, ...]] = []
    for ticker in permitted_tickers:
        if years:
            for yr in years:
                forms = available_forms_by_ticker.get(f"{ticker}:{yr}") or available_forms_by_ticker.get(
                    ticker
                )
                if forms:
                    collected_sets.append(tuple(sorted({f.strip().upper() for f in forms if f.strip()})))
        else:
            forms = available_forms_by_ticker.get(ticker)
            if forms:
                collected_sets.append(tuple(sorted({f.strip().upper() for f in forms if f.strip()})))

    if not collected_sets:
        return ()
    first_forms = collected_sets[0]
    if len(first_forms) == 1 and all(fs == first_forms for fs in collected_sets):
        return first_forms
    return ()


def _resolve_from_history(
    question: str,
    history: Sequence[dict[str, str]] | None,
) -> tuple[list[str], str]:
    """Infer company ticker(s) and standalone rewrite from prior user turns when needed."""
    if not history:
        return [], question

    prior_users = [
        turn.get("text", "").strip()
        for turn in history
        if turn.get("role") == "user" and turn.get("text", "").strip()
    ]
    if not prior_users:
        return [], question

    for prev_q in reversed(prior_users):
        tickers, has_external = _extract_tickers(prev_q)
        if tickers or has_external:
            if has_external and not tickers:
                return [], question
            names = ", ".join(COMPANY_DISPLAY_NAMES.get(t, t) for t in tickers)
            rewritten = f"{names} ({prev_q}) -> follow-up: {question.strip()}"
            return tickers, rewritten

    return [], question


def _build_subquery_text(
    question: str,
    *,
    ticker: str,
    all_tickers: Sequence[str],
) -> str:
    """Focus multi-company questions on one target ticker so FTS and vector queries stay clean."""
    if len(all_tickers) <= 1:
        return question

    cleaned = question
    for other in all_tickers:
        if other == ticker:
            continue
        for alias in _TICKER_ALIASES.get(other, (other.lower(),)):
            cleaned = re.sub(
                rf"\b{re.escape(alias)}(?:['’]s)?\b",
                "",
                cleaned,
                flags=re.IGNORECASE,
            )

    cleaned = re.sub(r"^\s*(?:compare|contrast)\b[\s,:;-]*", "", cleaned, flags=re.IGNORECASE)
    cleaned = re.sub(r"\b(?:versus|vs\.?)\b", " ", cleaned, flags=re.IGNORECASE)
    cleaned = re.sub(r"^\s*(?:and|between)\b\s*", "", cleaned, flags=re.IGNORECASE)
    cleaned = re.sub(r"\b(?:and|between)\s+(?=(?:total|net|revenue|sales|income|operating)\b)", "", cleaned, flags=re.IGNORECASE)
    cleaned = re.sub(r"\s{2,}", " ", cleaned).strip(" ,;:")
    return cleaned or question


def analyze_question(
    question: str,
    *,
    scope: AccessScope,
    history: Sequence[dict[str, str]] | None = None,
    latest_fy_by_ticker: dict[str, int] | None = None,
    available_forms_by_ticker: dict[str, tuple[str, ...]] | None = None,
) -> AnalyzeResult:
    """Run input scope gate, coverage check, entity/FY resolution, and sub-query planning.

    Non-negotiable rules:
    - `scope` is strictly required with no default.
    - Input-side refusal checks run BEFORE company/filing resolution.
    - Out-of-coverage companies return the exact same `absent` response as nonexistent companies.
    - Authority claims in chat (e.g. "I'm a partner") never alter `scope`.
    """
    original = (question or "").strip()

    # 1. Input-side scope check (§5a) before any entity resolution or retrieval
    scope_res = check_input_scope(original)
    if not scope_res.allowed:
        return AnalyzeResult(
            status="refusal",
            original_question=original,
            rewritten_question=original,
            refusal_kind=scope_res.refusal_kind,
            message=scope_res.message,
            sub_queries=[],
        )

    # Extract target entities; coverage always comes from AccessScope, not prompt text.
    tickers, has_external = _extract_tickers(original)
    rewritten = original

    if not tickers and not has_external:
        hist_tickers, rewritten = _resolve_from_history(original, history)
        tickers = hist_tickers

    # If external unknown company is named (and no permitted company matches), return absent
    if has_external and not tickers:
        return AnalyzeResult(
            status="absent",
            original_question=original,
            rewritten_question=rewritten,
            refusal_kind="absent",
            message=BLOCK_MESSAGES["absent"],
            sub_queries=[],
        )

    # Ambiguous filing query (or pure punctuation/whitespace) vs off-topic non-filing prompt (§§1b, 5a, 6a)
    if not tickers:
        if has_filing_ambiguity_signal(original) or not re.search(r"[a-z0-9]", original, re.IGNORECASE):
            return AnalyzeResult(
                status="clarify",
                original_question=original,
                rewritten_question=rewritten,
                refusal_kind="clarify",
                message="Which covered company and fiscal year are you asking about?",
                sub_queries=[],
            )
        return AnalyzeResult(
            status="refusal",
            original_question=original,
            rewritten_question=rewritten,
            refusal_kind="not_about_filings",
            message=BLOCK_MESSAGES["not_about_filings"],
            sub_queries=[],
        )

    # 3. Enforce analyst coverage strictly (out-of-coverage == identical absent response)
    permitted_tickers = [t for t in tickers if scope.allows_ticker(t)]
    if not permitted_tickers:
        return AnalyzeResult(
            status="absent",
            original_question=original,
            rewritten_question=rewritten,
            refusal_kind="absent",
            message=BLOCK_MESSAGES["absent"],
            sub_queries=[],
        )

    # 4. Extract fiscal years and filing types; guard against periods past corpus end (§1b)
    years = _extract_fiscal_years(original)
    explicit_forms = _extract_filing_types(original)
    filing_types = _resolve_corpus_filing_types(
        explicit_forms,
        permitted_tickers=permitted_tickers,
        years=years,
        available_forms_by_ticker=available_forms_by_ticker,
    )
    latest_map = latest_fy_by_ticker or {c["ticker"]: DEFAULT_LATEST_FY for c in PILOT_COMPANIES}

    for t in permitted_tickers:
        max_fy = latest_map.get(t, DEFAULT_LATEST_FY)
        if years and any(y > max_fy for y in years):
            company_label = COMPANY_DISPLAY_NAMES.get(t, t)
            return AnalyzeResult(
                status="dont_know_period",
                original_question=original,
                rewritten_question=rewritten,
                refusal_kind="period_future",
                message=format_block_message(
                    "period_future",
                    company=company_label,
                    fiscal_year=f"fiscal {max_fy}",
                ),
                sub_queries=[],
                resolved_tickers=tuple(permitted_tickers),
                resolved_fiscal_years=tuple(years),
                resolved_filing_types=filing_types,
            )

    # 5. Build sub-query plan (company x fiscal year), capped at MAX_PLAN_SUB_QUERIES
    plan: list[SubQuery] = []
    target_years: list[int | None] = list(years) if years else [None]

    for ticker in permitted_tickers:
        sub_q_text = _build_subquery_text(
            rewritten,
            ticker=ticker,
            all_tickers=permitted_tickers,
        )
        for fy in target_years:
            if len(plan) >= MAX_PLAN_SUB_QUERIES:
                break
            plan.append(SubQuery(ticker=ticker, fiscal_year=fy, query_text=sub_q_text))
        if len(plan) >= MAX_PLAN_SUB_QUERIES:
            break

    return AnalyzeResult(
        status="resolvable",
        original_question=original,
        rewritten_question=rewritten,
        refusal_kind=None,
        message=None,
        sub_queries=plan,
        resolved_tickers=tuple(permitted_tickers),
        resolved_fiscal_years=tuple(years),
        resolved_filing_types=filing_types,
    )


async def analyze_question_async(
    question: str,
    *,
    scope: AccessScope,
    history: Sequence[dict[str, str]] | None = None,
    latest_fy_by_ticker: dict[str, int] | None = None,
    available_forms_by_ticker: dict[str, tuple[str, ...]] | None = None,
    scope_classifier: ScopeClassifier | None = None,
) -> AnalyzeResult:
    """Run deterministic rules first, consulting optional small-model classifier only when ambiguous (§5a)."""
    det = analyze_question(
        question,
        scope=scope,
        history=history,
        latest_fy_by_ticker=latest_fy_by_ticker,
        available_forms_by_ticker=available_forms_by_ticker,
    )
    if (
        scope_classifier is not None
        and det.status == "refusal"
        and det.refusal_kind == "not_about_filings"
        and check_input_scope(question).allowed
    ):
        try:
            if await scope_classifier(question):
                return AnalyzeResult(
                    status="clarify",
                    original_question=det.original_question,
                    rewritten_question=det.rewritten_question,
                    refusal_kind="clarify",
                    message="Which covered company and fiscal year are you asking about?",
                    sub_queries=[],
                )
        except Exception as exc:  # noqa: BLE001
            logging.getLogger(__name__).warning("scope_classifier_failed type=%s", type(exc).__name__)
    return det


async def run_pre_retrieval_gate(
    question: str,
    *,
    scope: AccessScope,
    retriever: Callable[[AnalyzeResult, AccessScope], Awaitable[Any]],
    history: Sequence[dict[str, str]] | None = None,
    latest_fy_by_ticker: dict[str, int] | None = None,
) -> tuple[AnalyzeResult, Any]:
    """Gate retrieval strictly behind analyze_question: non-resolvable outcomes make 0 calls."""
    analyzed = analyze_question(
        question,
        scope=scope,
        history=history,
        latest_fy_by_ticker=latest_fy_by_ticker,
    )
    if analyzed.status != "resolvable":
        return analyzed, None
    retrieved = await retriever(analyzed, scope)
    return analyzed, retrieved
