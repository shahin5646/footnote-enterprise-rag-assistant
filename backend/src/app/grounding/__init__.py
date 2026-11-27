"""Grounding, citation, and verification package."""

from app.grounding.citations import format_citation_from_chunk, resolve_citations
from app.grounding.numbers import (
    extract_numbers,
    verify_numbers_grounded,
    verify_table_number_units,
)
from app.grounding.quotes import verify_verbatim_quotes
from app.grounding.sentences import SentenceSplitter, split_sentences
from app.grounding.stream_validator import (
    ClaimSupportResult,
    SentenceValidationResult,
    ValidatedStreamEvent,
    sentence_requires_claim_check,
    stream_validated_sentences,
    validate_sentence,
    validate_sentence_with_claim_support,
)

__all__ = [
    "ClaimSupportResult",
    "SentenceSplitter",
    "SentenceValidationResult",
    "ValidatedStreamEvent",
    "extract_numbers",
    "format_citation_from_chunk",
    "resolve_citations",
    "sentence_requires_claim_check",
    "split_sentences",
    "stream_validated_sentences",
    "validate_sentence",
    "validate_sentence_with_claim_support",
    "verify_numbers_grounded",
    "verify_table_number_units",
    "verify_verbatim_quotes",
]
