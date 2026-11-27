"""Per-sub-query scoped retrieval node with mandatory AccessScope & B1 allowlist checks."""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Sequence

from app.auth.scope import AccessScope, narrow_scope_for_subquery
from app.db.models import Chunk
from app.graph.state import SubQuery, SubQueryEvidence
from app.graph.tools import assert_tool_allowed
from app.retrieval.rerank import enforce_access_scope_on_chunks

SubQueryRetriever = Callable[[SubQuery, AccessScope], Awaitable[Sequence[Chunk]]]


async def retrieve_for_subquery(
    sub_query: SubQuery,
    *,
    scope: AccessScope,
    retriever: SubQueryRetriever,
) -> SubQueryEvidence:
    """Execute one sub-query through the allowlisted vector retriever and enforce AccessScope."""
    if scope is None:
        raise PermissionError("AccessScope is strictly required for sub-query retrieval.")

    assert_tool_allowed("retrieve_vector")
    sub_scope = narrow_scope_for_subquery(scope, sub_query.ticker)
    try:
        raw_chunks = list(await retriever(sub_query, sub_scope))
        checked = enforce_access_scope_on_chunks(
            raw_chunks,
            scope=sub_scope,
            context_label="subquery_retrieve",
        )
        return SubQueryEvidence(sub_query=sub_query, chunks=checked)
    except PermissionError:
        raise
    except Exception as exc:  # noqa: BLE001
        return SubQueryEvidence(
            sub_query=sub_query,
            chunks=[],
            error=type(exc).__name__,
        )
