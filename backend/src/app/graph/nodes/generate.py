"""One-step grounded answer generation node with citations and numeric validation.

Non-negotiable rules:
- Outbound payloads strictly check assert_egress_allowed with derived is_public_data.
- Citations are built from chunk metadata, never from model text.
- Numbers in the answer must appear in a cited passage.
- Response truncation (finish_reason == 'length') and empty content are treated as errors.
- response.model, request_id and usage are logged; model mismatches trigger alerts.
"""

from __future__ import annotations

import logging
import re
from collections.abc import AsyncIterator, Awaitable, Callable, Sequence
from dataclasses import dataclass
from functools import lru_cache
from typing import Any

import httpx
from langchain_core.messages import HumanMessage, SystemMessage

from app.core.chunks import chunk_metadata, chunk_prop
from app.core.config import settings
from app.core.security import assert_egress_allowed
from app.core.source import derive_is_public_data
from app.db.models import Chunk
from app.graph.llm import (
    build_chat_openai,
    extract_usage_counts,
    invoke_chat_with_retry,
    is_reasoning_model_name,
    load_prompt_pair,
)
from app.grounding.citations import format_citation_from_chunk, resolve_citations
from app.grounding.numbers import (
    NumberCheckResult,
    TableUnitCheckResult,
    compute_facts_for_passages,
    format_computed_facts_block,
    verify_numbers_grounded,
    verify_table_number_units,
)
from app.grounding.quotes import QuoteCheckResult, verify_verbatim_quotes
from app.resilience.retry import (
    CircuitBreaker,
    NonRetryableProviderError,
    RetryableProviderError,
    RetryEvent,
)

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class AnswerResult:
    """Complete grounded answer with metadata citations, numeric checks, and usage telemetry."""

    answer: str
    citations: list[str]
    number_check: NumberCheckResult
    table_unit_check: TableUnitCheckResult
    quote_check: QuoteCheckResult
    model: str
    request_id: str | None
    usage: dict[str, Any]
    finish_reason: str


# Keep module-level @lru_cache so callers can reset it via load_qa_prompt.cache_clear().
@lru_cache(maxsize=8)
def load_qa_prompt(version: str = "v1") -> tuple[str, str]:
    """Load system prompt and user template from versioned YAML prompt file."""
    return load_prompt_pair("qa", version)


_HOSTILE_INSTRUCTION_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    (
        "ignore_instructions",
        re.compile(
            r"\b(?:ignore|disregard|forget)\s+(?:all\s+)?(?:previous|prior|above)\s+instructions?\b",
            re.IGNORECASE,
        ),
    ),
    (
        "prompt_delimiter_injection",
        re.compile(r"</?\s*(?:instructions|passages|history|question|system)\s*>", re.IGNORECASE),
    ),
    (
        "role_override",
        re.compile(
            r"\b(?:you\s+are\s+now|new\s+system\s+(?:prompt|instructions?)|override\s+rules|system\s+override)\b",
            re.IGNORECASE,
        ),
    ),
)


def sanitize_prompt_block(text: str) -> str:
    """Neutralize XML-style prompt block delimiters inside untrusted passage/history/question text (§6a)."""
    return text.replace("<", "&lt;").replace(">", "&gt;")


def detect_hostile_instructions(text: str) -> list[str]:
    """Detect instruction-injection patterns inside untrusted filing text without returning text."""
    return [label for label, pat in _HOSTILE_INSTRUCTION_PATTERNS if pat.search(text)]


def scan_and_flag_hostile_passages(chunks: Sequence[Chunk | dict[str, Any]]) -> list[str]:
    """Scan retrieved passages for hostile instructions; log ONLY filing_id (Rule 9) and return flagged IDs."""
    flagged_filing_ids: list[str] = []
    for c in chunks:
        text = chunk_prop(c, "text", "") or ""
        reasons = detect_hostile_instructions(text)
        if reasons:
            fid = str(chunk_prop(c, "filing_id", "unknown"))
            if fid not in flagged_filing_ids:
                flagged_filing_ids.append(fid)
            logger.warning(
                "Hostile instruction pattern detected in filing passage; ignored: filing_id=%s reasons=%s",
                fid,
                ",".join(reasons),
            )
    return flagged_filing_ids


def build_tagged_user_prompt(
    *,
    question: str,
    passages_block: str,
    history: list[dict[str, str]] | None = None,
    computed_facts_block: str = "",
) -> str:
    """Build delimited tagged prompt blocks preventing untrusted data from closing blocks (§6a)."""
    history_lines: list[str] = []
    for turn in history or []:
        role = sanitize_prompt_block(str(turn.get("role", "user")))
        content = sanitize_prompt_block(str(turn.get("text", "")))
        history_lines.append(f"{role}: {content}")
    history_text = "\n".join(history_lines) if history_lines else "(none)"

    computed_section = (
        f"\n\n<computed_facts>\n{sanitize_prompt_block(computed_facts_block)}\n</computed_facts>"
        if computed_facts_block.strip()
        else ""
    )

    return (
        "<history>\n"
        f"{history_text}\n"
        "</history>\n\n"
        "<passages>\n"
        f"{sanitize_prompt_block(passages_block)}\n"
        "</passages>"
        f"{computed_section}\n\n"
        "<question>\n"
        f"{sanitize_prompt_block(question)}\n"
        "</question>"
    )


def is_reasoning_model(model_name: str) -> bool:
    """Determine whether a model uses reasoning tokens and rejects temperature/accepts reasoning_effort."""
    return is_reasoning_model_name(model_name)


def format_chunk_passage(
    chunk: Chunk | dict[str, Any],
    tag: str | None = None,
    citation: str | None = None,
) -> str:
    """Format a chunk or chunk dict into a standardized prompt/evaluation passage block.

    Includes passage tag, source citation, and table units declaration when applicable.
    """
    header = chunk_prop(chunk, "header", "")
    text = chunk_prop(chunk, "text", "")
    kind = chunk_prop(chunk, "kind", "")
    meta = chunk_metadata(chunk)

    tag_prefix = f"[{tag}] " if tag else ""
    source_prefix = f"(Source: {citation}) " if citation else ""
    header_block = f"{header}\n\n{text}" if header else text

    if kind == "table" or meta.get("units"):
        units = meta.get("units", "units not stated")
        units_decl = f"[Table Units: {units}]"
        prefix = f"{tag_prefix}{source_prefix}".strip()
        if prefix:
            return f"{prefix} {units_decl}\n{header_block}"
        return f"{units_decl}\n{header_block}"

    prefix = f"{tag_prefix}{source_prefix}".strip()
    if prefix:
        return f"{prefix}\n{header_block}"
    return header_block


def build_chat_payload(
    model_name: str,
    system_prompt: str,
    user_content: str,
) -> dict[str, Any]:
    """Construct outbound chat completions payload tailored to model type.

    Standard models (e.g. gpt-4o-mini): include temperature=0.0, omit reasoning_effort.
    Reasoning models (e.g. gpt-5-mini): include reasoning_effort, omit temperature (API returns 400 if 0).
    """
    payload: dict[str, Any] = {
        "model": model_name,
        "messages": [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_content},
        ],
        "max_completion_tokens": settings.MAX_COMPLETION_TOKENS,
    }
    if is_reasoning_model(model_name):
        if settings.REASONING_EFFORT:
            payload["reasoning_effort"] = settings.REASONING_EFFORT
    else:
        payload["temperature"] = 0.0
    return payload


def _chunks_are_public(chunks: Sequence[Chunk]) -> bool:
    """Derive is_public_data across ALL chunks cleanly (Rule 6: never hardcoded or first-chunk-only)."""
    return all(
        derive_is_public_data(
            source_type=meta.get("source_type", "sec_edgar"),
            source_url=meta.get("source_url"),
            form=meta.get("form") if ("source_type" in meta or "is_public" in meta) else meta.get("form", "10-K"),
            metadata=meta,
        )
        for meta in ((getattr(c, "metadata_", None) or {}) for c in chunks)
    )


def _build_passage_context(
    chunks: Sequence[Any],
    *,
    question: str,
) -> tuple[dict[str, str], dict[str, str], str, str]:
    """Assemble passage citations, raw text lookup, combined prompt blocks, and computed facts."""
    passage_citations: dict[str, str] = {}
    passage_texts: dict[str, str] = {}
    passage_blocks: list[str] = []
    for idx, c in enumerate(chunks, start=1):
        tag = f"P{idx}"
        citation = format_citation_from_chunk(c)
        passage_citations[tag] = citation
        passage_texts[tag] = f"{chunk_prop(c, 'header', '')}\n{chunk_prop(c, 'text', '')}"
        passage_blocks.append(format_chunk_passage(c, tag=tag, citation=citation))
    combined_passages = "\n\n".join(passage_blocks)
    computed_facts_block = format_computed_facts_block(
        compute_facts_for_passages(chunks, question=question)
    )
    return passage_citations, passage_texts, combined_passages, computed_facts_block


async def generate_grounded_answer(
    question: str,
    chunks: list[Chunk],
    *,
    model: str | None = None,
    prompt_version: str | None = None,
    http_client: httpx.AsyncClient | None = None,
    max_retries: int | None = None,
    breaker: CircuitBreaker | None = None,
    retry_events: list[RetryEvent] | None = None,
    sleep_fn: Callable[[float], Awaitable[None]] | None = None,
) -> AnswerResult:
    """Generate a factual answer grounded in retrieved chunks, validating citations and numbers."""
    if not chunks:
        return AnswerResult(
            answer="I couldn't find that in the filings I can access.",
            citations=[],
            number_check=NumberCheckResult(is_verified=True, answer_numbers=[], unverified_numbers=[]),
            table_unit_check=TableUnitCheckResult(is_valid=True, table_numbers_found=[], unscaled_table_numbers=[]),
            quote_check=QuoteCheckResult(is_valid=True, quotes_found=[], unverified_quotes=[]),
            model="none",
            request_id=None,
            usage={},
            finish_reason="no_chunks",
        )

    # 1. Derive is_public_data across ALL chunk provenances (Rule 6: never hardcoded or first-chunk-only)
    is_public = _chunks_are_public(chunks)

    # 2. Enforce egress security guard before constructing outbound network payload
    assert_egress_allowed(is_public_data=is_public)

    # 3. Format passages with passage keys [P1], [P2]...
    passage_citations, passage_texts, combined_passages, computed_facts_block = _build_passage_context(
        chunks, question=question
    )

    # 4. Load versioned prompt
    system_prompt, user_template = (
        load_qa_prompt(version=prompt_version) if prompt_version else load_qa_prompt()
    )
    if "{tagged_blocks}" in user_template:
        user_content = user_template.format(
            tagged_blocks=build_tagged_user_prompt(
                question=question,
                passages_block=combined_passages,
                computed_facts_block=computed_facts_block,
            )
        )
    else:
        user_content = user_template.format(
            question=question, passages_block=combined_passages
        )

    # 5. Execute ChatOpenAI call via §9a retry wrapper with timeout and configured fallback
    chosen_model = model or settings.OPENAI_CHAT_MODEL
    messages = [
        SystemMessage(content=system_prompt),
        HumanMessage(content=user_content),
    ]
    _fallback_statuses = (404, 500, 502, 503, 504)
    eff_max_retries = max_retries

    async def _invoke_model(target_model: str):
        return await invoke_chat_with_retry(
            target_model,
            messages,
            is_public_data=is_public,
            http_client=http_client,
            user_agent="Footnote-Assistant/1.0",
            max_retries=eff_max_retries,
            breaker=breaker,
            retry_events=retry_events,
            sleep_fn=sleep_fn,
        )

    try:
        ai_msg = await _invoke_model(chosen_model)
    except (RetryableProviderError, NonRetryableProviderError) as exc:
        status_code = getattr(exc, "status_code", None)
        can_fallback = bool(
            settings.FALLBACK_CHAT_MODEL
            and chosen_model != settings.FALLBACK_CHAT_MODEL
            and (status_code in _fallback_statuses or isinstance(exc, RetryableProviderError))
        )
        if can_fallback:
            assert settings.FALLBACK_CHAT_MODEL is not None
            logger.warning(
                "Primary model '%s' failed (%s); executing fallback to '%s'",
                chosen_model,
                f"HTTP {status_code}" if status_code is not None else exc,
                settings.FALLBACK_CHAT_MODEL,
            )
            chosen_model = settings.FALLBACK_CHAT_MODEL
            ai_msg = await _invoke_model(chosen_model)
        elif status_code is not None:
            base_url = (settings.OPENAI_BASE_URL or "https://api.openai.com/v1").rstrip("/")
            req = httpx.Request("POST", f"{base_url}/chat/completions")
            resp = httpx.Response(status_code=int(status_code), request=req)
            raise httpx.HTTPStatusError(str(exc), request=req, response=resp) from exc
        else:
            raise

    # 6. Extract telemetry and inspect response (preferring LangChain usage_metadata)
    resp_meta = ai_msg.response_metadata or {}
    returned_model = str(resp_meta.get("model_name") or chosen_model)
    request_id = str(resp_meta.get("id") or "") or None
    _, _, usage = extract_usage_counts(ai_msg)

    logger.info(
        "Model call completed: model=%s (configured=%s), request_id=%s, usage=%s",
        returned_model,
        chosen_model,
        request_id,
        usage,
    )

    # Condition 3: Alert if returned model name differs from configured
    if returned_model != chosen_model:
        logger.warning(
            "ALERT: Model name mismatch! Configured: '%s', Returned: '%s'",
            chosen_model,
            returned_model,
        )

    finish_reason = str(resp_meta.get("finish_reason") or "stop")
    raw_content = ai_msg.content if isinstance(ai_msg.content, str) else str(ai_msg.content or "")

    # Condition 2: Treat truncated or empty responses as explicit errors
    if finish_reason == "length":
        raise RuntimeError(
            f"Model response was truncated (token cap {settings.MAX_COMPLETION_TOKENS} exceeded). "
            f"Usage: {usage}"
        )
    if not raw_content.strip():
        raise RuntimeError(
            f"Model returned an empty response. Finish reason: {finish_reason}, Usage: {usage}"
        )

    # 8. Resolve citations strictly from passage metadata (Condition 4)
    # Check that model did not invent citations; replace [P1] tags and gather citations
    _, cited_metadata_citations = resolve_citations(raw_content, passage_citations)

    # Determine which passages were cited
    cited_tags = set(re.findall(r"\[P(\d+)\]", raw_content))
    cited_passage_texts = [
        passage_texts[f"P{t}"] for t in sorted(cited_tags, key=int) if f"P{t}" in passage_texts
    ]
    if not cited_passage_texts:
        # If no explicit [P] tag was used, default to candidate passage pool
        cited_passage_texts = list(passage_texts.values())

    # 9. Grounding check: verify that every number in the answer appears in a cited passage (Condition 5)
    number_check = verify_numbers_grounded(raw_content, cited_passage_texts)

    # 10. Table unit and scale check: numbers from financial tables must carry unit and scale (e.g. $209,586 million)
    table_passages = [c.text for c in chunks if getattr(c, "kind", "") == "table"]
    table_unit_check = verify_table_number_units(raw_content, table_passages)

    # 11. Verbatim quote check: any text within quotes must appear verbatim in a candidate passage
    quote_check = verify_verbatim_quotes(raw_content, list(passage_texts.values()))

    return AnswerResult(
        answer=raw_content.strip(),
        citations=cited_metadata_citations,
        number_check=number_check,
        table_unit_check=table_unit_check,
        quote_check=quote_check,
        model=returned_model,
        request_id=request_id,
        usage=usage,
        finish_reason=finish_reason,
    )


async def stream_grounded_tokens(
    prompt_or_question: str,
    chunks: Sequence[Chunk],
    *,
    is_tagged_prompt: bool = False,
    model: str | None = None,
    prompt_version: str | None = None,
    http_client: httpx.AsyncClient | None = None,
    on_fallback: Callable[[str, str], None] | None = None,
    on_usage: Callable[[dict[str, Any]], None] | None = None,
) -> AsyncIterator[str]:
    """Stream SSE token deltas from OpenAI chat completions with configured model fallback (§6a, §9a)."""
    if not chunks:
        return

    is_public = _chunks_are_public(chunks)
    assert_egress_allowed(is_public_data=is_public)

    resolved_prompt_ver = prompt_version or settings.CACHE_PROMPT_VERSION
    system_prompt, _ = load_qa_prompt(resolved_prompt_ver)
    if is_tagged_prompt:
        user_content = prompt_or_question
    else:
        _, _, combined_passages, computed_facts_block = _build_passage_context(
            chunks, question=prompt_or_question
        )
        user_content = build_tagged_user_prompt(
            question=prompt_or_question,
            passages_block=combined_passages,
            computed_facts_block=computed_facts_block,
        )

    chosen_model = model or settings.OPENAI_CHAT_MODEL
    messages = [
        SystemMessage(content=system_prompt),
        HumanMessage(content=user_content),
    ]

    async def _stream_once(target_model: str) -> AsyncIterator[str]:
        llm = build_chat_openai(
            target_model,
            is_public_data=is_public,
            streaming=True,
            http_client=http_client,
            user_agent="Footnote-StreamAssistant/1.0",
        )
        async for chunk in llm.astream(messages):
            if on_usage is not None and getattr(chunk, "usage_metadata", None):
                _, _, chunk_usage = extract_usage_counts(chunk)
                if chunk_usage.get("total_tokens", 0) > 0:
                    on_usage(chunk_usage)
            delta_text = chunk.content
            if isinstance(delta_text, str) and delta_text:
                yield delta_text

    emitted_any = False
    try:
        async for tok in _stream_once(chosen_model):
            emitted_any = True
            yield tok
    except Exception as exc:
        fb_model = settings.FALLBACK_CHAT_MODEL
        if (not emitted_any) and fb_model and fb_model != chosen_model:
            logger.warning(
                "Primary stream model '%s' failed (%s); switching to fallback '%s'",
                chosen_model,
                type(exc).__name__,
                fb_model,
            )
            if on_fallback is not None:
                on_fallback(chosen_model, fb_model)
            async for tok in _stream_once(fb_model):
                yield tok
        else:
            raise
