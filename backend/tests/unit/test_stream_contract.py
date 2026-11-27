"""Cross-side SSE stream contract tests (architecture §6a).

Verifies backend Pydantic schemas parse every required event variant (`status`, `sentence`,
`notice.kind`, `refusal`, `clarify`, `idk`, `error`, `done.mode`) and match frontend/src/lib/sse.ts.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest
from pydantic import ValidationError

from app.api.schemas import (
    CitationPayload,
    ClarifyEvent,
    DoneEvent,
    ErrorEvent,
    IdkEvent,
    NoticeEvent,
    RefusalEvent,
    SentenceEvent,
    StatusEvent,
    format_sse_event,
    parse_sse_event,
)

REPO_ROOT = Path(__file__).resolve().parents[3]


def test_stream_contract_parses_every_event_and_variant() -> None:
    """Every backend SSE schema event round-trips cleanly through SSE serialization and parsing."""
    sample_events = [
        StatusEvent(message="Searching Apple FY2025"),
        SentenceEvent(
            text="iPhone net sales were $209,586 million in fiscal 2025 [P1].",
            citations=[
                CitationPayload(
                    chunk_id="c_v1_2315280563476afbdee9ff47",
                    company="AAPL",
                    form="10-K",
                    fiscal_year=2025,
                    printed_page=23,
                    source_url="https://www.sec.gov/Archives/edgar/data/320193/test.htm",
                    label="Apple, 10-K, FY2025, p. 23",
                    section="Item 7",
                )
            ],
        ),
        NoticeEvent(
            kind="withheld",
            message="The rest of this answer could not be verified and was withheld.",
            withheld_count=1,
            reason="ungrounded number",
            gate="stream_validator",
        ),
        NoticeEvent(kind="missing_evidence", message="Missing NVIDIA FY2022 filing.", missing=["NVDA FY2022"]),
        NoticeEvent(kind="degraded", message="Reranker unavailable; showing vector-ordered results."),
        NoticeEvent(kind="safe_mode", message="Showing keyword results only."),
        RefusalEvent(
            kind="out_of_scope",
            message="I can't recommend buying, selling or holding a security. I can show what the filings disclose about the company, with sources.",
        ),
        RefusalEvent(kind="blocked", message="Blocked by safety policy."),
        ClarifyEvent(
            question="Which covered company and fiscal year are you asking about?",
            companies=["AAPL", "MSFT"],
            fiscal_years=[2024, 2025],
        ),
        IdkEvent(
            message="I couldn't find that in the filings I can access.",
            suggestion="Verify company name or fiscal year.",
        ),
        ErrorEvent(code="rate_limited", message="You've reached the request limit. Try again in 30 seconds.", retry_after_seconds=30),
        DoneEvent(cached=False, mode="normal", trace_id="trace-123"),
        DoneEvent(cached=True, mode="fallback", trace_id="trace-124"),
        DoneEvent(cached=False, mode="safe", trace_id="trace-125"),
    ]

    for ev in sample_events:
        wire = format_sse_event(ev)
        assert wire.startswith(f"event: {ev.type}\ndata: ")
        assert wire.endswith("\n\n")
        data_line = wire.splitlines()[1][len("data: ") :]
        parsed = parse_sse_event(data_line)
        assert parsed == ev


def test_stream_contract_rejects_unknown_kinds_and_modes() -> None:
    """Unknown notice.kind, refusal.kind, done.mode, or unknown event types fail schema validation."""
    with pytest.raises(ValidationError):
        parse_sse_event({"type": "notice", "kind": "unknown_kind", "message": "oops"})
    with pytest.raises(ValidationError):
        parse_sse_event({"type": "refusal", "kind": "unknown_refusal", "message": "oops"})
    with pytest.raises(ValidationError):
        parse_sse_event({"type": "done", "cached": False, "mode": "unknown_mode"})
    with pytest.raises(ValidationError):
        parse_sse_event({"type": "invented_event", "text": "hello"})


def test_backend_and_frontend_sse_contracts_match() -> None:
    """Literal unions in backend/src/app/api/schemas.py and frontend/src/lib/sse.ts must stay identical."""
    frontend_sse = (REPO_ROOT / "frontend" / "src" / "lib" / "sse.ts").read_text(encoding="utf-8")

    for kind in ("withheld", "missing_evidence", "degraded", "safe_mode"):
        assert f"'{kind}'" in frontend_sse, f"Missing notice.kind '{kind}' in frontend sse.ts"

    for kind in ("out_of_scope", "blocked"):
        assert f"'{kind}'" in frontend_sse, f"Missing refusal.kind '{kind}' in frontend sse.ts"

    for mode in ("normal", "fallback", "safe"):
        assert f"'{mode}'" in frontend_sse, f"Missing done.mode '{mode}' in frontend sse.ts"

    for ev_type in ("status", "sentence", "notice", "refusal", "clarify", "idk", "error", "done"):
        assert re.search(rf"type:\s*'{ev_type}'", frontend_sse), (
            f"Missing event union member '{ev_type}' in frontend sse.ts"
        )
