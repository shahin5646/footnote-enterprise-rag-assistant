"""Conditional LLM sub-query focus & keyword distillator (2026 retrieval upgrade)."""

from __future__ import annotations

import json
import logging
import re
from collections.abc import Callable, Sequence
from dataclasses import replace
from functools import lru_cache
from typing import Any

import httpx
from langchain_core.messages import HumanMessage, SystemMessage

from app.core.config import settings
from app.db.seed_companies import COMPANY_DISPLAY_NAMES
from app.graph.llm import (
    extract_usage_counts,
    invoke_chat_with_retry,
    load_prompt_pair,
    parse_json_object,
)
from app.graph.state import SubQuery
from app.graph.tools import assert_tool_allowed

logger = logging.getLogger(__name__)

_MULTI_SENTENCE_RE = re.compile(r"[.?!]\s+[A-Z0-9]")
_MAX_KEYWORD_QUERY_CHARS = 240


@lru_cache(maxsize=8)
def load_subquery_rewrite_prompt(version: str = "v1") -> tuple[str, str]:
    """Load system prompt and user template from prompts/subquery_rewrite.<version>.yaml."""
    return load_prompt_pair("subquery_rewrite", version)


def should_rewrite_subqueries(question: str, sub_queries: Sequence[SubQuery]) -> bool:
    """Return True when verbose framing or multi-target retrieval benefits from query focusing."""
    if not settings.SUBQUERY_REWRITE_ENABLED or not sub_queries:
        return False
    cleaned = (question or "").strip()
    if len(sub_queries) > 1:
        return True
    if len(cleaned) >= settings.SUBQUERY_REWRITE_MIN_CHARS:
        return True
    return bool(_MULTI_SENTENCE_RE.search(cleaned))


def sanitize_keyword_query(raw: str | None, fallback: str) -> str:
    """Validate and clean an OR-joined websearch_to_tsquery string without altering meaning."""
    candidate = " ".join((raw or "").replace("\n", " ").split()).strip()
    if not candidate:
        return fallback
    # Balance quotes so PostgreSQL websearch_to_tsquery never receives dangling quotes.
    if candidate.count('"') % 2 != 0:
        candidate = candidate.replace('"', "")
    cleaned = re.sub(r"[^\w\s\"'-]", " ", candidate)
    cleaned = " ".join(cleaned.split()).strip()
    return cleaned[:_MAX_KEYWORD_QUERY_CHARS] if cleaned else fallback


_STOPWORDS = frozenset(
    {
        "what",
        "were",
        "was",
        "does",
        "did",
        "the",
        "and",
        "for",
        "from",
        "with",
        "that",
        "this",
        "these",
        "their",
        "in",
        "on",
        "of",
        "to",
        "by",
        "at",
        "as",
        "or",
        "an",
        "is",
        "it",
        "its",
        "according",
        "based",
        "about",
        "how",
        "could",
        "into",
        "over",
        "across",
        "between",
        "both",
        "company",
        "annual",
        "report",
        "reports",
        "filing",
        "filings",
        "fiscal",
        "year",
        "periods",
        "period",
        "compare",
        "analyze",
        "describe",
        "demonstrate",
        "consistent",
        "upward",
        "downward",
        "trend",
        "movements",
        "diverge",
        "shifted",
        "corresponding",
        "changes",
        "indicators",
        "developments",
        "levels",
        "reporting",
    }
)


def build_deterministic_keyword_query(sub_query: SubQuery) -> str:
    """Produce a safe fallback OR-style keyword query if LLM focusing is disabled or fails."""
    text = (sub_query.query_text or "").strip()
    tokens = [
        tok
        for tok in re.findall(r"[A-Za-z0-9$%.-]{2,}", text)
        if tok.lower() not in _STOPWORDS
        and not re.fullmatch(r"(?:fy)?20\d{2}", tok, flags=re.IGNORECASE)
        and not re.fullmatch(r"10-[kq]", tok, flags=re.IGNORECASE)
    ]
    deduped: list[str] = []
    seen: set[str] = set()
    for tok in tokens:
        low = tok.lower()
        if low not in seen:
            seen.add(low)
            deduped.append(tok)
    if not deduped:
        return text
    return " OR ".join(deduped[:8])


async def focus_subqueries(
    question: str,
    sub_queries: Sequence[SubQuery],
    *,
    is_public_data: bool,
    model: str | None = None,
    prompt_version: str = "v1",
    http_client: httpx.AsyncClient | None = None,
    on_usage: Callable[[dict[str, Any]], None] | None = None,
) -> list[SubQuery]:
    """Focus verbose or multi-target sub-queries via nano model, preserving exact targets cleanly."""
    base_queries = [
        replace(
            sq,
            keyword_query=sq.keyword_query or build_deterministic_keyword_query(sq),
            cache_key_query=sq.cache_key_query or sq.query_text,
        )
        for sq in sub_queries
    ]
    if not should_rewrite_subqueries(question, base_queries):
        return base_queries

    assert_tool_allowed("subquery_rewrite")
    system_prompt, user_template = load_subquery_rewrite_prompt(version=prompt_version)
    targets_payload = [
        {
            "ticker": sq.ticker.upper(),
            "company_name": COMPANY_DISPLAY_NAMES.get(sq.ticker.upper(), sq.ticker.upper()),
            "fiscal_year": sq.fiscal_year,
        }
        for sq in base_queries
    ]
    user_content = user_template.format(
        question=(question or "").strip(),
        targets_json=json.dumps(targets_payload),
    )
    chosen_model = model or settings.JUDGE_CHAT_MODEL or settings.OPENAI_CHAT_MODEL
    eff_reasoning = "none" if "gpt-5.4" in chosen_model.lower() else None

    try:
        ai_msg = await invoke_chat_with_retry(
            chosen_model,
            [
                SystemMessage(content=system_prompt),
                HumanMessage(content=user_content),
            ],
            is_public_data=is_public_data,
            http_client=http_client,
            timeout=min(settings.REQUEST_DEADLINE_SECONDS, 8.5),
            max_completion_tokens=320,
            reasoning_effort=eff_reasoning,
            user_agent="Footnote-SubqueryFocus/1.0",
            max_retries=1,
            deadline_s=max(settings.REQUEST_DEADLINE_SECONDS, 9.0),
        )
    except Exception as exc:  # noqa: BLE001
        logger.warning("subquery_rewrite_failed error_type=%s", type(exc).__name__)
        return base_queries

    if on_usage is not None:
        _, _, usage = extract_usage_counts(ai_msg)
        if usage.get("total_tokens", 0) > 0:
            on_usage(usage)

    raw = (ai_msg.content if isinstance(ai_msg.content, str) else str(ai_msg.content or "")).strip()
    parsed = parse_json_object(raw)
    if parsed is None:
        return base_queries

    raw_targets = parsed.get("targets")
    if not isinstance(raw_targets, list):
        return base_queries

    by_key: dict[tuple[str, int | None], tuple[str, str]] = {}
    for entry in raw_targets:
        if not isinstance(entry, dict):
            continue
        tkr = str(entry.get("ticker") or "").strip().upper()
        fy_raw = entry.get("fiscal_year")
        fy = int(fy_raw) if isinstance(fy_raw, (int, str)) and str(fy_raw).isdigit() else None
        sem_q = " ".join(str(entry.get("semantic_query") or "").split()).strip()
        kw_q = sanitize_keyword_query(
            str(entry.get("keyword_query") or ""),
            fallback="",
        )
        if tkr and sem_q:
            by_key[(tkr, fy)] = (sem_q[:320], kw_q)

    focused: list[SubQuery] = []
    for sq in base_queries:
        key = (sq.ticker.upper(), sq.fiscal_year)
        match = by_key.get(key) or by_key.get((sq.ticker.upper(), None))
        if match is None:
            focused.append(sq)
            continue
        sem_q, kw_q = match
        focused.append(
            SubQuery(
                ticker=sq.ticker,
                fiscal_year=sq.fiscal_year,
                query_text=sem_q or sq.query_text,
                keyword_query=kw_q or sq.keyword_query,
                cache_key_query=sq.cache_key_query,
            )
        )
    return focused
