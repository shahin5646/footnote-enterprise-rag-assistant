"""LLM-backed claim-support verifier node for numeric and comparison sentences (§6a).

Enforces assert_egress_allowed on outbound payloads, loads versioned prompt from prompts/,
routes through §9a retry wrapper, and records latency as claim_check_ms.
"""

from __future__ import annotations

import json
import time
from collections.abc import Awaitable, Callable
from functools import lru_cache
from typing import Any

import httpx
from langchain_core.messages import HumanMessage, SystemMessage

from app.core.config import settings
from app.graph.llm import extract_usage_counts, invoke_chat_with_retry, load_prompt_pair
from app.grounding.stream_validator import ClaimSupportResult
from app.resilience.retry import CircuitBreaker, RetryEvent


# Keep @lru_cache here so conftest and tests can call cache_clear() independently.
@lru_cache(maxsize=8)
def load_claim_check_prompt(version: str = "v1") -> tuple[str, str]:
    """Load system prompt and user template from versioned prompts/claim_check.<version>.yaml."""
    return load_prompt_pair("claim_check", version)


async def verify_claim_support(
    sentence: str,
    cited_passages: list[str],
    *,
    is_public_data: bool,
    model: str | None = None,
    prompt_version: str = "v1",
    http_client: httpx.AsyncClient | None = None,
    max_retries: int | None = None,
    breaker: CircuitBreaker | None = None,
    retry_events: list[RetryEvent] | None = None,
    sleep_fn: Callable[[float], Awaitable[None]] | None = None,
    on_usage: Callable[[dict[str, Any]], None] | None = None,
) -> ClaimSupportResult:
    """Verify whether cited passages support the claim sentence's meaning and figures (§6a)."""
    system_prompt, user_template = load_claim_check_prompt(version=prompt_version)
    passages_block = "\n\n---\n\n".join(cited_passages)
    user_content = user_template.format(sentence=sentence, passages_block=passages_block)

    chosen_model = model or settings.OPENAI_CHAT_MODEL
    t0 = time.perf_counter()
    ai_msg = await invoke_chat_with_retry(
        chosen_model,
        [
            SystemMessage(content=system_prompt),
            HumanMessage(content=user_content),
        ],
        is_public_data=is_public_data,
        http_client=http_client,
        user_agent="Footnote-ClaimVerifier/1.0",
        max_retries=max_retries,
        breaker=breaker,
        retry_events=retry_events,
        sleep_fn=sleep_fn,
    )
    elapsed_ms = (time.perf_counter() - t0) * 1000.0
    if on_usage is not None:
        _, _, usage = extract_usage_counts(ai_msg)
        if usage.get("total_tokens", 0) > 0:
            on_usage(usage)
    raw = (ai_msg.content if isinstance(ai_msg.content, str) else str(ai_msg.content or "")).strip()

    try:
        parsed = json.loads(raw)
        supported = bool(parsed.get("supported", False))
        reason = parsed.get("reason")
        return ClaimSupportResult(
            supported=supported,
            reason=str(reason) if reason is not None else None,
            claim_check_ms=elapsed_ms,
        )
    except (ValueError, TypeError):
        upper = raw.upper()
        if upper.startswith("SUPPORTED") or '"supported": true' in raw.lower():
            return ClaimSupportResult(supported=True, claim_check_ms=elapsed_ms)
        return ClaimSupportResult(
            supported=False,
            reason="unparseable_verifier_response",
            claim_check_ms=elapsed_ms,
        )
