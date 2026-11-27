"""Part B1 tool inventory and strict allowlist enforcement (architecture §17)."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Any

# Canonical read-only tool inventory from docs/architecture.md §17 (B1).
ALLOWED_GRAPH_TOOLS: frozenset[str] = frozenset(
    {
        "embed_query",
        "retrieve_vector",
        "retrieve_keyword",
        "rerank",
        "expand_table_parts",
        "cache_lookup",
        "scope_classify",
        "subquery_rewrite",
        "llm_generate",
        "claim_verify",
    }
)


class UnlistedToolError(PermissionError):
    """Raised when graph execution attempts to invoke a tool outside ALLOWED_GRAPH_TOOLS."""


def assert_tool_allowed(tool_name: str) -> None:
    """Verify `tool_name` is explicitly listed in ALLOWED_GRAPH_TOOLS before execution."""
    if tool_name not in ALLOWED_GRAPH_TOOLS:
        raise UnlistedToolError(
            f"Tool '{tool_name}' is not in ALLOWED_GRAPH_TOOLS; rejecting call (Part B1)."
        )


async def invoke_allowed_tool[T](
    tool_name: str,
    fn: Callable[..., Awaitable[T]],
    *args: Any,
    **kwargs: Any,
) -> T:
    """Execute an async tool only if its name is on the fixed B1 allowlist."""
    assert_tool_allowed(tool_name)
    return await fn(*args, **kwargs)
