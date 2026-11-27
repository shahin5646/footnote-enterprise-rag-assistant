"""Fast LLM equivalence check for gray-zone semantic cache candidates (2-stage gate)."""

from __future__ import annotations

import json
import logging
import time
from collections.abc import Callable
from functools import lru_cache
from typing import Any

import httpx
from langchain_core.messages import HumanMessage, SystemMessage

from app.core.config import settings
from app.graph.llm import extract_usage_counts, invoke_chat_with_retry, load_prompt_pair

logger = logging.getLogger(__name__)


@lru_cache(maxsize=8)
def load_cache_equiv_prompt(version: str = "v1") -> tuple[str, str]:
    """Load system prompt and user template from versioned prompts/cache_equiv.<version>.yaml."""
    return load_prompt_pair("cache_equiv", version)


async def check_question_equivalence(
    incoming_question: str,
    cached_question: str,
    *,
    is_public_data: bool,
    model: str | None = None,
    prompt_version: str = "v1",
    http_client: httpx.AsyncClient | None = None,
    on_usage: Callable[[dict[str, Any]], None] | None = None,
) -> bool:
    """Return True only when two financial questions ask for the same facts; fail closed on error."""
    system_prompt, user_template = load_cache_equiv_prompt(version=prompt_version)
    user_content = user_template.format(
        incoming_question=(incoming_question or "").strip(),
        cached_question=(cached_question or "").strip(),
    )
    chosen_model = model or settings.JUDGE_CHAT_MODEL or settings.OPENAI_CHAT_MODEL
    eff_reasoning = "none" if "gpt-5.4" in chosen_model.lower() else None
    t0 = time.perf_counter()
    try:
        ai_msg = await invoke_chat_with_retry(
            chosen_model,
            [
                SystemMessage(content=system_prompt),
                HumanMessage(content=user_content),
            ],
            is_public_data=is_public_data,
            http_client=http_client,
            timeout=min(settings.REQUEST_DEADLINE_SECONDS, 5.0),
            max_completion_tokens=200,
            reasoning_effort=eff_reasoning,
            user_agent="Footnote-CacheEquiv/1.0",
            max_retries=1,
            deadline_s=min(settings.REQUEST_DEADLINE_SECONDS, 6.0),
        )
    except Exception as exc:  # noqa: BLE001
        logger.warning("cache_equiv_failed error_type=%s", type(exc).__name__)
        return False

    elapsed_ms = (time.perf_counter() - t0) * 1000.0
    if on_usage is not None:
        _, _, usage = extract_usage_counts(ai_msg)
        if usage.get("total_tokens", 0) > 0:
            on_usage(usage)

    raw = (ai_msg.content if isinstance(ai_msg.content, str) else str(ai_msg.content or "")).strip()
    equivalent = False
    reason = ""
    try:
        parsed = json.loads(raw)
        equivalent = bool(parsed.get("equivalent", False))
        reason = str(parsed.get("reason") or "")[:80]
    except (ValueError, TypeError):
        equivalent = '"equivalent": true' in raw.lower()
        reason = "unparseable_response" if not equivalent else "fallback_parse"

    logger.info(
        "cache_equiv model=%s equivalent=%s latency_ms=%.2f reason=%r",
        chosen_model,
        equivalent,
        elapsed_ms,
        reason,
    )
    return equivalent
