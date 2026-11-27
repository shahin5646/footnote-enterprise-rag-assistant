"""Backend API and SSE stream event contract schemas (architecture §§6, 6a).

Kept in strict 1:1 parity with `frontend/src/lib/sse.ts`.
"""

from __future__ import annotations

import json
import uuid
from datetime import datetime
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter

NoticeKind = Literal["withheld", "missing_evidence", "degraded", "safe_mode"]
RefusalKind = Literal["out_of_scope", "blocked"]
DoneMode = Literal["normal", "fallback", "safe"]


class CitationPayload(BaseModel):
    """Source citation metadata serialized with a validated sentence event."""

    model_config = ConfigDict(extra="forbid")

    chunk_id: str
    company: str
    form: str
    fiscal_year: int
    printed_page: int
    source_url: str
    label: str
    section: str = ""


class ResolvedPlanScope(BaseModel):
    """Structured companies, fiscal years, and forms resolved by the query planner."""

    model_config = ConfigDict(extra="forbid")

    tickers: list[str] = Field(default_factory=list)
    fiscal_years: list[int] = Field(default_factory=list)
    forms: list[str] = Field(default_factory=list)


class StatusEvent(BaseModel):
    """Progress status event emitted within ~1s of request receipt."""

    model_config = ConfigDict(extra="forbid")

    type: Literal["status"] = "status"
    message: str
    scope: ResolvedPlanScope | None = None


class SentenceEvent(BaseModel):
    """Validated answer sentence with passage-metadata citations."""

    model_config = ConfigDict(extra="forbid")

    type: Literal["sentence"] = "sentence"
    text: str
    citations: list[CitationPayload]


class NoticeEvent(BaseModel):
    """Notice event for withheld remainder, missing multi-filing evidence, or degraded/safe mode."""

    model_config = ConfigDict(extra="forbid")

    type: Literal["notice"] = "notice"
    kind: NoticeKind
    message: str
    missing: list[str] = Field(default_factory=list)
    withheld_count: int | None = None
    reason: str | None = None
    gate: str | None = None
    verified_figures: list[str] = Field(default_factory=list)


class RefusalEvent(BaseModel):
    """Terminal refusal event for out-of-scope or policy-blocked queries."""

    model_config = ConfigDict(extra="forbid")

    type: Literal["refusal"] = "refusal"
    kind: RefusalKind
    message: str


class ClarifyEvent(BaseModel):
    """Clarifying question emitted when query entity/metric scope is genuinely ambiguous."""

    model_config = ConfigDict(extra="forbid")

    type: Literal["clarify"] = "clarify"
    question: str
    companies: list[str] = Field(default_factory=list)
    fiscal_years: list[int] = Field(default_factory=list)


class IdkEvent(BaseModel):
    """Terminal 'I don't know' event for absence or out-of-coverage queries."""

    model_config = ConfigDict(extra="forbid")

    type: Literal["idk"] = "idk"
    message: str
    suggestion: str | None = None


class ErrorEvent(BaseModel):
    """Error event (auth failure, 429 rate limit with Retry-After, outage)."""

    model_config = ConfigDict(extra="forbid")

    type: Literal["error"] = "error"
    code: str
    message: str
    retry_after_seconds: int | None = None


class DoneEvent(BaseModel):
    """Terminal stream completion event."""

    model_config = ConfigDict(extra="forbid")

    type: Literal["done"] = "done"
    cached: bool = False
    mode: DoneMode = "normal"
    trace_id: str | None = None


StreamEvent = Annotated[
    StatusEvent
    | SentenceEvent
    | NoticeEvent
    | RefusalEvent
    | ClarifyEvent
    | IdkEvent
    | ErrorEvent
    | DoneEvent,
    Field(discriminator="type"),
]

_STREAM_EVENT_ADAPTER: TypeAdapter[StreamEvent] = TypeAdapter(StreamEvent)


def format_sse_event(event: StreamEvent) -> str:
    """Serialize one typed stream event into standard SSE wire format."""
    payload = event.model_dump(mode="json")
    return f"event: {event.type}\ndata: {json.dumps(payload, separators=(',', ':'))}\n\n"


def parse_sse_event(raw_data: str | dict[str, object]) -> StreamEvent:
    """Validate raw SSE JSON string or dict against the canonical StreamEvent union."""
    if isinstance(raw_data, str):
        return _STREAM_EVENT_ADAPTER.validate_json(raw_data)
    return _STREAM_EVENT_ADAPTER.validate_python(raw_data)


class ChatStreamRequest(BaseModel):
    """POST /chat/stream payload."""

    model_config = ConfigDict(extra="forbid")

    question: str = Field(min_length=1, max_length=4000)
    thread_id: uuid.UUID | None = None


class SourceChunkResponse(BaseModel):
    """GET /sources/chunks/{chunk_id} payload for the citation source panel."""

    model_config = ConfigDict(extra="forbid")

    chunk_id: str
    company: str
    form: str
    fiscal_year: int
    printed_page: int
    section: str
    kind: str
    header: str
    text: str
    source_url: str


class ThreadSummary(BaseModel):
    """List item for GET /threads."""

    model_config = ConfigDict(extra="forbid")

    id: uuid.UUID
    title: str
    created_at: datetime
    updated_at: datetime


class MessageRecord(BaseModel):
    """Persisted thread message returned by GET /threads/{id}."""

    model_config = ConfigDict(extra="forbid")

    id: uuid.UUID
    role: str
    content: str
    citations: list[CitationPayload] = Field(default_factory=list)
    notice: dict[str, object] | None = None
    done_mode: str | None = None
    trace_id: str | None = None
    created_at: datetime


class ThreadDetailResponse(BaseModel):
    """Thread detail including up to the last 20 non-expired turns (Q5)."""

    model_config = ConfigDict(extra="forbid")

    id: uuid.UUID
    title: str
    created_at: datetime
    updated_at: datetime
    messages: list[MessageRecord]


class DeleteThreadResponse(BaseModel):
    """DELETE /threads/{id} confirmation payload."""

    model_config = ConfigDict(extra="forbid")

    deleted: bool
    thread_id: uuid.UUID


class FeedbackRequest(BaseModel):
    """POST /feedback payload."""

    model_config = ConfigDict(extra="forbid")

    message_id: uuid.UUID
    rating: Literal[-1, 1]
    note: str | None = Field(default=None, max_length=2000)


class FeedbackResponse(BaseModel):
    """POST /feedback persistence confirmation."""

    model_config = ConfigDict(extra="forbid")

    id: uuid.UUID
    message_id: uuid.UUID
    rating: int


class AdminFeedbackItem(BaseModel):
    """Single thumbs-down feedback record joined with question/answer context for M8 triage."""

    model_config = ConfigDict(extra="forbid")

    feedback_id: uuid.UUID
    message_id: uuid.UUID
    thread_id: uuid.UUID
    user_id: uuid.UUID
    rating: int
    note: str | None = None
    question: str
    answer: str
    citations: list[CitationPayload] = Field(default_factory=list)
    done_mode: str | None = None
    trace_id: str | None = None
    promoted: bool = False
    promoted_at: datetime | None = None
    created_at: datetime


class AdminFeedbackListResponse(BaseModel):
    """GET /admin/feedback payload."""

    model_config = ConfigDict(extra="forbid")

    items: list[AdminFeedbackItem]
    total: int
    promoted_count: int


class GoldenCandidatePreview(BaseModel):
    """Structured candidate summary returned after promoting a thumbs-down answer."""

    model_config = ConfigDict(extra="forbid")

    candidate_id: str
    question: str
    answer_excerpt: str
    note: str | None = None
    required_companies: list[str] = Field(default_factory=list)
    target_fiscal_years: list[int] = Field(default_factory=list)
    source_chunk_ids: list[str] = Field(default_factory=list)
    done_mode: str | None = None
    trace_id: str | None = None


class PromoteFeedbackResponse(BaseModel):
    """POST /admin/feedback/{feedback_id}/promote confirmation payload."""

    model_config = ConfigDict(extra="forbid")

    feedback_id: uuid.UUID
    promoted: bool
    already_promoted: bool
    audit_log_id: uuid.UUID
    promoted_at: datetime
    candidate: GoldenCandidatePreview


class CacheMetricsResponse(BaseModel):
    """GET /admin/cache/metrics cumulative cache telemetry response."""

    model_config = ConfigDict(extra="forbid")

    exact_hits: int
    exact_misses: int
    semantic_hits: int
    semantic_misses: int
    semantic_errors: int
    evidence_hits: int = 0
    evidence_misses: int = 0
    equiv_calls: int = 0
    equiv_accepts: int = 0
    equiv_rejects: int = 0
    bypasses: int
    stores: int
    exact_hit_rate: float
    semantic_hit_rate: float
    overall_hit_rate: float
    semantic_enabled: bool
    semantic_threshold: float
    semantic_ttl_seconds: int
