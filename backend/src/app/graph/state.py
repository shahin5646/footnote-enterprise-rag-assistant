"""Typed state structures for the Footnote LangGraph workflow (architecture §5)."""

from __future__ import annotations

import operator
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, SkipValidation

from app.auth.scope import AccessScope
from app.db.models import Chunk

AnalyzeStatus = Literal["resolvable", "refusal", "absent", "dont_know_period", "clarify"]


@dataclass(frozen=True)
class SubQuery:
    """One company x fiscal-year retrieval task emitted by analyze/plan."""

    ticker: str
    fiscal_year: int | None
    query_text: str
    keyword_query: str | None = None
    cache_key_query: str | None = None


@dataclass(frozen=True)
class SubQueryEvidence:
    """Passages retrieved for one planned company x fiscal-year sub-query."""

    sub_query: SubQuery
    chunks: list[Chunk] = field(default_factory=list)
    error: str | None = None
    pre_rerank_chunks: list[Chunk] = field(default_factory=list)
    reranked: bool = False
    rerank_fallback: bool = False
    from_evidence_cache: bool = False


@dataclass(frozen=True)
class AnalyzeResult:
    """Output of the analyze node (input scope check, entity/FY resolution, sub-query plan)."""

    status: AnalyzeStatus
    original_question: str
    rewritten_question: str
    refusal_kind: str | None = None
    message: str | None = None
    sub_queries: list[SubQuery] = field(default_factory=list)
    resolved_tickers: tuple[str, ...] = ()
    resolved_fiscal_years: tuple[int, ...] = ()
    resolved_filing_types: tuple[str, ...] = ()


class ChatGraphState(BaseModel):
    """Typed LangGraph BaseModel state (nominal StateLike subtype for Pyright & Pyrefly)."""

    model_config = ConfigDict(arbitrary_types_allowed=True)

    question: str
    scope: SkipValidation[AccessScope]
    history: Sequence[dict[str, str]] | None = None
    latest_fy_by_ticker: dict[str, int] | None = None
    available_forms_by_ticker: dict[str, tuple[str, ...]] | None = None
    is_public_data: bool = True
    override_plan: list[SubQuery] | None = None
    max_steps: int = 12
    token_budget: int | None = None
    max_seconds: float | None = None
    max_generation_tokens: int | None = None
    bypass_cache: bool = False
    kill_switch: bool | None = None
    record_trace: bool = False
    t_start: float = 0.0

    analyzed: SkipValidation[AnalyzeResult | None] = None
    terminal_emitted: bool = False
    incomplete_reason: str | None = None
    cache_hit_layer: str | None = None
    fallback_used: bool = False
    safe_mode_used: bool = False
    planned_sub_queries: list[SubQuery] = Field(default_factory=list)
    dropped_sub_queries: list[SubQuery] = Field(default_factory=list)
    loop_capped: bool = False
    subquery_results: Annotated[
        SkipValidation[list[tuple[int, SubQueryEvidence]]], operator.add
    ] = Field(default_factory=list)
    final_chunks: SkipValidation[list[Chunk]] = Field(default_factory=list)
    reranker_degraded: bool = False
    extra: dict[str, Any] = Field(default_factory=dict)
