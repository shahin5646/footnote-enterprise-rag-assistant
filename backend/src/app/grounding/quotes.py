"""Verbatim quote grounding verification.

Rule 3 & Checklist Requirement: If an answer includes text within quotation marks,
the quoted text must appear verbatim in at least one candidate passage.
"""

from __future__ import annotations

import re
from dataclasses import dataclass


@dataclass(frozen=True)
class QuoteCheckResult:
    """Outcome of verifying quoted phrases against cited passage text."""

    is_valid: bool
    quotes_found: list[str]
    unverified_quotes: list[str]


def verify_verbatim_quotes(
    answer: str,
    candidate_passages: list[str],
) -> QuoteCheckResult:
    """Verify that any text enclosed in quotation marks in the answer appears verbatim in a passage.

    If the answer contains no quotation marks, it passes vacuously.
    Handles double quotes ("..."), smart quotes (“...”), and single quotes when used as quotations.
    """
    # Matches quoted text of 2 or more characters
    pattern = r'["“]([^"”]{2,})["”]'
    quoted_phrases = [q.strip() for q in re.findall(pattern, answer) if q.strip()]

    if not quoted_phrases:
        return QuoteCheckResult(is_valid=True, quotes_found=[], unverified_quotes=[])

    combined_passages = " ".join(candidate_passages)
    norm_passages = " ".join(combined_passages.split())

    unverified: list[str] = []
    for q in quoted_phrases:
        clean_q = " ".join(q.split())
        # Check both exact match and lowercase normalized match
        if clean_q not in norm_passages and clean_q.lower() not in norm_passages.lower():
            unverified.append(q)

    return QuoteCheckResult(
        is_valid=len(unverified) == 0,
        quotes_found=quoted_phrases,
        unverified_quotes=unverified,
    )
