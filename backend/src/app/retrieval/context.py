"""Context building, deduplication, token budgeting, and ordering stability for Footnote retrieval.

Architecture reference: docs/architecture.md section 8a.
"""

from __future__ import annotations

import hashlib
from collections.abc import Callable
from typing import Any

from app.auth.scope import AccessScope
from app.core.chunks import chunk_accession
from app.db.models import Chunk
from app.retrieval.rerank import enforce_access_scope_on_chunks

# Context token budget: provisional, owner decision, validated by the kept-passages test.
# Source: docs/architecture.md §8a ("Context token budget, separate from prompt, history and answer: TBD: owner?").
DEFAULT_CONTEXT_TOKEN_BUDGET: int = 4000

# Conservative 4 chars/token avoids prompt overflow on dense numerical tables.
DEFAULT_CHARS_PER_TOKEN: float = 4.0


def get_chunk_accession(chunk: Any) -> str | None:
    """Extract filing accession from chunk ORM model, dict, or metadata."""
    return chunk_accession(chunk)


def dedupe_chunks(chunks: list[Chunk]) -> list[Chunk]:
    """Deduplicate passages while preserving rank order.

    Dedupe key = (accession, page, normalized text hash), never text alone.
    Architecture reference: docs/architecture.md section 8a.

    Rules:
    1. Passages with duplicate chunk IDs are dropped (first occurrence retained).
    2. Passages sharing the same (accession, page, normalized_text_hash) are collapsed
       (first occurrence retained).
    3. Passages with identical text across different filings (e.g. NVDA FY24 vs FY25)
       or different pages within the same filing are preserved as distinct evidence.
    """
    seen_ids: set[str] = set()
    seen_content_keys: set[tuple[str, int, str]] = set()
    deduped: list[Chunk] = []

    for c in chunks:
        cid = getattr(c, "id", None)
        if cid is not None:
            if cid in seen_ids:
                continue
            seen_ids.add(cid)

        acc = get_chunk_accession(c) or ""
        page = getattr(c, "printed_page", 0) or 0
        text = getattr(c, "text", "") or ""
        normalized_text = " ".join(text.split()).strip().lower()

        if normalized_text:
            text_hash = hashlib.sha256(normalized_text.encode("utf-8")).hexdigest()
            content_key = (acc, page, text_hash)
            if content_key in seen_content_keys:
                continue
            seen_content_keys.add(content_key)

        deduped.append(c)

    return deduped


def estimate_chunk_tokens(chunk: Chunk, chars_per_token: float = DEFAULT_CHARS_PER_TOKEN) -> int:
    """Estimate token count of a Chunk including text and breadcrumb header."""
    header = getattr(chunk, "header", None) or ""
    text = getattr(chunk, "text", "") or ""
    total_chars = len(header) + len(text)
    return max(1, int(total_chars / chars_per_token)) if total_chars > 0 else 0


def fit_chunks_to_context_budget(
    chunks: list[Chunk],
    token_budget: int = DEFAULT_CONTEXT_TOKEN_BUDGET,
    token_estimator: Callable[[Chunk], int] | None = None,
) -> list[Chunk]:
    """Select top-ranked passages within a dedicated context token budget.

    Architecture reference: docs/architecture.md section 8a.
    Passages are evaluated in priority order (rank order).
    Passages that would exceed the total token_budget are dropped (lowest-ranked dropped first).
    """
    if token_budget <= 0 or not chunks:
        return []

    estimator = token_estimator or estimate_chunk_tokens
    selected: list[Chunk] = []
    cumulative_tokens = 0

    for c in chunks:
        t_count = estimator(c)
        if cumulative_tokens + t_count <= token_budget:
            selected.append(c)
            cumulative_tokens += t_count
        else:
            # Cannot fit this chunk; drop it and subsequent lower-ranked chunks
            break

    return selected


def build_stable_context_order(
    chunks: list[Chunk],
    strategy: str = "rank_order",
) -> list[Chunk]:
    """Order passages deterministically to guarantee shuffle stability.

    Architecture reference: docs/architecture.md section 8a:
    'Shuffle stability: shuffle the same passages 3 or more times; if answers change,
    use fewer passages or put the best evidence first and last.'

    Supported strategies:
    - 'rank_order': Preserves exact descending relevance/rank order with deterministic tie-breaking.
    - 'best_first_and_last': Positions top evidence at the beginning and end of the context
      to mitigate lost-in-the-middle attention degradation while maintaining strict determinism.
    """
    if not chunks:
        return []

    sorted_chunks = sorted(
        chunks,
        key=lambda c: (
            -float(getattr(c, "relevance_score", 0.0) or 0.0)
            if getattr(c, "relevance_score", None) is not None
            else float(getattr(c, "distance", 1.0) or 1.0),
            str(getattr(c, "id", "")),
        ),
    )

    if strategy == "best_first_and_last" and len(sorted_chunks) >= 3:
        reordered = [sorted_chunks[0]]
        reordered.extend(sorted_chunks[2:])
        reordered.append(sorted_chunks[1])
        return reordered

    return sorted_chunks


def assemble_context(
    chunks: list[Chunk],
    scope: AccessScope,
    token_budget: int = DEFAULT_CONTEXT_TOKEN_BUDGET,
    strategy: str = "rank_order",
) -> list[Chunk]:
    """End-to-end context assembly pipeline (architecture §8a).

    1. AccessScope verification (fail closed).
    2. Deduplication (exact & text-hash).
    3. Context token budgeting (drop lowest-ranked).
    4. Deterministic stable ordering (shuffle stability).
    """
    # 1. Scope exit-gate
    checked = enforce_access_scope_on_chunks(chunks, scope=scope, context_label="context_assembly")

    # 2. Dedupe
    deduped = dedupe_chunks(checked)

    # 3. Fit token budget
    budgeted = fit_chunks_to_context_budget(deduped, token_budget=token_budget)

    # 4. Stable ordering
    return build_stable_context_order(budgeted, strategy=strategy)
