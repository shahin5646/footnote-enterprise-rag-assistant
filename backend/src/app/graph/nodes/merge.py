"""Evidence merge node: round-robin interleaving, context assembly, hostile scan, and B9 completeness check."""

from __future__ import annotations

from dataclasses import dataclass, field

from app.auth.scope import AccessScope
from app.db.models import Chunk
from app.graph.nodes.generate import scan_and_flag_hostile_passages
from app.graph.nodes.retrieve import SubQueryEvidence
from app.retrieval.context import DEFAULT_CONTEXT_TOKEN_BUDGET, assemble_context, dedupe_chunks
from app.retrieval.rerank import enforce_access_scope_on_chunks


@dataclass(frozen=True)
class MergedEvidence:
    """Merged, scope-checked, deduped context plus explicit missing filing targets (Part B9)."""

    chunks: list[Chunk] = field(default_factory=list)
    missing_targets: list[str] = field(default_factory=list)
    flagged_filing_ids: list[str] = field(default_factory=list)


def _format_target_label(ticker: str, fiscal_year: int | None) -> str:
    return f"{ticker} FY{fiscal_year}" if fiscal_year is not None else ticker


def merge_subquery_evidence(
    subquery_results: list[SubQueryEvidence],
    *,
    scope: AccessScope,
    token_budget: int = DEFAULT_CONTEXT_TOKEN_BUDGET,
    apply_token_budget: bool = True,
) -> MergedEvidence:
    """Combine sub-query results via round-robin interleaving and verify per-target completeness.

    Part B9: Any sub-query yielding 0 chunks or failing is recorded in `missing_targets`
    so a partial multi-filing answer is never presented as complete.
    When `apply_token_budget=False`, chunks are scope-checked and deduped without applying the
    4,000-token context truncation yet so downstream reranking sees the full candidate pool.
    """
    if scope is None:
        raise PermissionError("AccessScope is strictly required for merge.")

    missing_targets: list[str] = []
    non_empty_lists: list[list[Chunk]] = []

    for res in subquery_results:
        if res.error is not None or not res.chunks:
            label = _format_target_label(res.sub_query.ticker, res.sub_query.fiscal_year)
            if label not in missing_targets:
                missing_targets.append(label)
        else:
            non_empty_lists.append(list(res.chunks))

    # Round-robin interleave across sub-queries so every entity/year retains top slots.
    interleaved: list[Chunk] = []
    max_len = max((len(lst) for lst in non_empty_lists), default=0)
    for idx in range(max_len):
        for lst in non_empty_lists:
            if idx < len(lst):
                interleaved.append(lst[idx])

    flagged_ids = scan_and_flag_hostile_passages(interleaved)
    if apply_token_budget:
        assembled = assemble_context(interleaved, scope=scope, token_budget=token_budget)
    else:
        scoped = enforce_access_scope_on_chunks(
            interleaved, scope=scope, context_label="merge_pre_rerank"
        )
        assembled = dedupe_chunks(scoped)

    return MergedEvidence(
        chunks=assembled,
        missing_targets=missing_targets,
        flagged_filing_ids=flagged_ids,
    )
