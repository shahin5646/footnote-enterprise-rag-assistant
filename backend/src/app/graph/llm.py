"""LangChain OpenAI client factories with strict egress, §9a retry, and usage telemetry guards.

Centralizes ChatOpenAI and OpenAIEmbeddings construction under app/graph/ so
retrieval/ and grounding/ remain free of LangChain/LLM imports while every
outbound call passes assert_egress_allowed (including OPENAI_BASE_URL).
"""

from __future__ import annotations

import json
import logging
import re
from collections.abc import Awaitable, Callable, Sequence
from pathlib import Path
from typing import Any

import httpx
import openai
import yaml
from langchain_core.messages import AIMessage, BaseMessage
from langchain_openai import ChatOpenAI, OpenAIEmbeddings
from langchain_openai.chat_models.base import OpenAIAPIError
from pydantic import SecretStr

from app.core.config import settings
from app.core.security import assert_egress_allowed
from app.ingestion.embed import QUERY_PREFIX
from app.resilience.retry import (
    NON_RETRYABLE_STATUS_CODES,
    RETRYABLE_STATUS_CODES,
    CircuitBreaker,
    NonRetryableProviderError,
    RetryableProviderError,
    RetryEvent,
    call_with_retry,
)

logger = logging.getLogger(__name__)

# Align live query prefix with stored "passage: " embeddings (reused read-only from embed.py).
_QUERY_PREFIX = QUERY_PREFIX
_DOCUMENT_PREFIX = "Represent this SEC filing passage for retrieval: "


def is_reasoning_model_name(model_name: str) -> bool:
    """Return True for OpenAI reasoning-family models rejecting temperature."""
    name = model_name.lower()
    return any(prefix in name for prefix in ("gpt-5", "o1-", "o3-", "o1")) and "gpt-4" not in name


def build_chat_openai(
    model_name: str,
    *,
    is_public_data: bool,
    streaming: bool = False,
    http_client: httpx.AsyncClient | None = None,
    timeout: float | None = None,
    max_completion_tokens: int | None = None,
    reasoning_effort: str | None = None,
    user_agent: str = "Footnote-Assistant/1.0",
) -> ChatOpenAI:
    """Construct a ChatOpenAI client strictly behind assert_egress_allowed."""
    assert_egress_allowed(is_public_data=is_public_data)

    base_url = (settings.OPENAI_BASE_URL or "https://api.openai.com/v1").rstrip("/")
    api_key = SecretStr(settings.OPENAI_API_KEY or "missing-key")

    kwargs: dict[str, Any] = {
        "model": model_name,
        "api_key": api_key,
        "base_url": base_url,
        "max_completion_tokens": (
            settings.MAX_COMPLETION_TOKENS if max_completion_tokens is None else max_completion_tokens
        ),
        "timeout": timeout if timeout is not None else settings.GENERATION_TIMEOUT_SECONDS,
        "max_retries": 0,
        "streaming": streaming,
        "default_headers": {"User-Agent": user_agent},
    }
    if streaming:
        kwargs["stream_usage"] = True
    if http_client is not None:
        kwargs["http_async_client"] = http_client

    if is_reasoning_model_name(model_name):
        kwargs["temperature"] = None
        eff_reasoning = settings.REASONING_EFFORT if reasoning_effort is None else reasoning_effort
        if eff_reasoning:
            kwargs["reasoning_effort"] = eff_reasoning
    else:
        kwargs["temperature"] = 0.0

    return ChatOpenAI(**kwargs)


async def invoke_chat_with_retry(
    model_name: str,
    messages: Sequence[BaseMessage],
    *,
    is_public_data: bool,
    http_client: httpx.AsyncClient | None = None,
    timeout: float | None = None,
    max_completion_tokens: int | None = None,
    reasoning_effort: str | None = None,
    user_agent: str = "Footnote-Assistant/1.0",
    max_retries: int | None = None,
    deadline_s: float | None = None,
    breaker: CircuitBreaker | None = None,
    retry_events: list[RetryEvent] | None = None,
    sleep_fn: Callable[[float], Awaitable[None]] | None = None,
) -> AIMessage:
    """Execute ChatOpenAI.ainvoke under assert_egress_allowed and §9a retry/deadline rules."""
    assert_egress_allowed(is_public_data=is_public_data)
    eff_timeout = timeout if timeout is not None else settings.GENERATION_TIMEOUT_SECONDS

    async def _post_once(timeout_budget: float) -> AIMessage:
        llm = build_chat_openai(
            model_name,
            is_public_data=is_public_data,
            http_client=http_client,
            timeout=min(eff_timeout, max(timeout_budget, 0.5)),
            max_completion_tokens=max_completion_tokens,
            reasoning_effort=reasoning_effort,
            user_agent=user_agent,
        )
        try:
            return await llm.ainvoke(list(messages))
        except (openai.APIStatusError, OpenAIAPIError) as exc:
            status_code = getattr(exc, "status_code", None)
            if status_code is None:
                raise
            code = int(status_code)
            if code in NON_RETRYABLE_STATUS_CODES or (400 <= code < 500 and code != 429):
                raise NonRetryableProviderError(
                    f"Provider rejected request with HTTP {code}",
                    status_code=code,
                    reason=f"http_{code}",
                ) from exc
            if code in RETRYABLE_STATUS_CODES or code >= 500:
                exc_resp = getattr(exc, "response", None)
                retry_after = exc_resp.headers.get("Retry-After") if exc_resp is not None else None
                retry_after_val = (
                    float(retry_after)
                    if retry_after and retry_after.replace(".", "", 1).isdigit()
                    else None
                )
                raise RetryableProviderError(
                    f"Provider transient HTTP {code}",
                    status_code=code,
                    retry_after_seconds=retry_after_val,
                    reason=f"http_{code}",
                ) from exc
            raise
        except (openai.APITimeoutError, openai.APIConnectionError, httpx.RequestError) as exc:
            raise RetryableProviderError(
                f"Provider transport error: {type(exc).__name__}",
                reason=type(exc).__name__.lower(),
            ) from exc

    retry_kwargs: dict[str, Any] = {
        "max_retries": max_retries,
        "deadline_s": deadline_s,
        "breaker": breaker,
        "retry_events": retry_events,
    }
    if sleep_fn is not None:
        retry_kwargs["sleep_fn"] = sleep_fn
    return await call_with_retry(_post_once, **retry_kwargs)


def extract_usage_counts(message: BaseMessage) -> tuple[int, int, dict[str, Any]]:
    """Extract (prompt_tokens, completion_tokens, normalized_usage) preferring LangChain usage_metadata."""
    usage_meta = getattr(message, "usage_metadata", None) or {}
    resp_meta = getattr(message, "response_metadata", None) or {}
    token_usage = resp_meta.get("token_usage") or {}

    if usage_meta:
        prompt_tokens = int(usage_meta.get("input_tokens") or 0)
        completion_tokens = int(usage_meta.get("output_tokens") or 0)
        total_tokens = int(usage_meta.get("total_tokens") or (prompt_tokens + completion_tokens))
    else:
        prompt_tokens = int(token_usage.get("prompt_tokens") or 0)
        completion_tokens = int(token_usage.get("completion_tokens") or 0)
        total_tokens = int(token_usage.get("total_tokens") or (prompt_tokens + completion_tokens))

    normalized: dict[str, Any] = {
        "prompt_tokens": prompt_tokens,
        "completion_tokens": completion_tokens,
        "total_tokens": total_tokens,
        "input_tokens": prompt_tokens,
        "output_tokens": completion_tokens,
    }
    if "completion_tokens_details" in token_usage:
        normalized["completion_tokens_details"] = token_usage["completion_tokens_details"]
    return prompt_tokens, completion_tokens, normalized


class GuardedOpenAIEmbeddings:
    """LangChain OpenAIEmbeddings wrapper enforcing egress guard and bounded retries."""

    def __init__(
        self,
        *,
        model: str | None = None,
        dimensions: int | None = None,
        http_client: httpx.AsyncClient | None = None,
        timeout: float | None = None,
        max_retries: int | None = None,
        deadline_s: float | None = None,
        breaker: CircuitBreaker | None = None,
        retry_events: list[RetryEvent] | None = None,
        sleep_fn: Callable[[float], Awaitable[None]] | None = None,
        clock: Callable[[], float] | None = None,
    ) -> None:
        self.model = model or settings.OPENAI_EMBEDDING_MODEL
        self.dimensions = dimensions or settings.OPENAI_EMBEDDING_DIMENSIONS
        self.http_client = http_client
        self.timeout = timeout
        self.max_retries = max_retries
        self.deadline_s = deadline_s
        self.breaker = breaker
        self.retry_events = retry_events
        self.sleep_fn = sleep_fn
        self.clock = clock

    def _build_client(
        self,
        *,
        is_public_data: bool,
        timeout: float | None = None,
    ) -> OpenAIEmbeddings:
        assert_egress_allowed(is_public_data=is_public_data)
        base_url = (settings.OPENAI_BASE_URL or "https://api.openai.com/v1").rstrip("/")
        eff_timeout = timeout if timeout is not None else self.timeout
        kwargs: dict[str, Any] = {
            "model": self.model,
            "dimensions": self.dimensions,
            "openai_api_key": SecretStr(settings.OPENAI_API_KEY or "missing-key"),
            "openai_api_base": base_url,
            "check_embedding_ctx_length": False,
            "max_retries": 0,
        }
        if eff_timeout is not None:
            kwargs["request_timeout"] = eff_timeout
        if self.http_client is not None:
            kwargs["http_async_client"] = self.http_client
        return OpenAIEmbeddings(**kwargs)

    async def _execute_with_retry[T](
        self,
        *,
        is_public_data: bool,
        operation: Callable[[OpenAIEmbeddings], Awaitable[T]],
    ) -> T:
        """Retry embedding calls only on 5xx, timeout, or connect errors under a total time cap."""
        assert_egress_allowed(is_public_data=is_public_data)
        eff_timeout = (
            self.timeout if self.timeout is not None else settings.REQUEST_DEADLINE_SECONDS
        )

        async def _post_once(timeout_budget: float) -> T:
            client = self._build_client(
                is_public_data=is_public_data,
                timeout=min(eff_timeout, max(timeout_budget, 0.5)),
            )
            try:
                return await operation(client)
            except (openai.APIStatusError, OpenAIAPIError) as exc:
                status_code = getattr(exc, "status_code", None)
                if status_code is None:
                    raise
                code = int(status_code)
                if 500 <= code < 600:
                    raise RetryableProviderError(
                        f"Embedding transient HTTP {code}",
                        status_code=code,
                        reason=f"http_{code}",
                    ) from exc
                raise NonRetryableProviderError(
                    f"Embedding rejected request with HTTP {code}",
                    status_code=code,
                    reason=f"http_{code}",
                ) from exc
            except (openai.APITimeoutError, httpx.TimeoutException) as exc:
                raise RetryableProviderError(
                    f"Embedding timeout: {type(exc).__name__}",
                    reason=type(exc).__name__.lower(),
                ) from exc
            except httpx.ConnectError as exc:
                raise RetryableProviderError(
                    f"Embedding connect error: {type(exc).__name__}",
                    reason=type(exc).__name__.lower(),
                ) from exc
            except openai.APIConnectionError as exc:
                cause = exc.__cause__
                if cause is None or isinstance(
                    cause, (httpx.ConnectError, httpx.TimeoutException, OSError)
                ):
                    raise RetryableProviderError(
                        f"Embedding connection error: {type(exc).__name__}",
                        reason=type(cause).__name__.lower() if cause is not None else "apiconnectionerror",
                    ) from exc
                raise NonRetryableProviderError(
                    f"Embedding non-retryable transport error: {type(cause).__name__}",
                    reason=type(cause).__name__.lower(),
                ) from exc

        retry_kwargs: dict[str, Any] = {
            "max_retries": self.max_retries,
            "deadline_s": self.deadline_s,
            "breaker": self.breaker,
            "retry_events": self.retry_events,
        }
        if self.sleep_fn is not None:
            retry_kwargs["sleep_fn"] = self.sleep_fn
        if self.clock is not None:
            retry_kwargs["clock"] = self.clock
        return await call_with_retry(_post_once, **retry_kwargs)

    async def embed_query(self, query: str, *, is_public_data: bool) -> list[float]:
        """Embed one query via OpenAIEmbeddings behind assert_egress_allowed and bounded retry."""
        wrapped = query if query.startswith(_QUERY_PREFIX) else f"{_QUERY_PREFIX}{query}"
        vec = await self._execute_with_retry(
            is_public_data=is_public_data,
            operation=lambda client: client.aembed_query(wrapped),
        )
        if not vec:
            raise RuntimeError("Embedding query returned no vectors")
        return vec

    async def embed_batch(self, texts: list[str], *, is_public_data: bool) -> list[list[float]]:
        """Embed document texts via OpenAIEmbeddings behind assert_egress_allowed and bounded retry."""
        wrapped = [
            t if t.startswith(_DOCUMENT_PREFIX) else f"{_DOCUMENT_PREFIX}{t}" for t in texts
        ]
        return await self._execute_with_retry(
            is_public_data=is_public_data,
            operation=lambda client: client.aembed_documents(wrapped),
        )


def read_prompt_yaml(name: str, version: str) -> dict[str, Any]:
    """Read a versioned prompt YAML file without caching so callers own lru_cache."""
    filename = f"{name}.{version}.yaml"
    candidates = (
        Path(__file__).resolve().parent.parent / "prompts" / filename,
        Path("backend/src/app/prompts") / filename,
    )
    prompt_path = next((p for p in candidates if p.is_file()), None)
    if prompt_path is None:
        raise FileNotFoundError(f"Prompt '{filename}' not found")
    data = yaml.safe_load(prompt_path.read_text(encoding="utf-8"))
    if not isinstance(data, dict) or "system_prompt" not in data or "user_template" not in data:
        raise ValueError(f"Invalid prompt YAML structure in {prompt_path}")
    return data


def load_prompt_pair(name: str, version: str) -> tuple[str, str]:
    """Return stripped (system_prompt, user_template) strings from src/app/prompts."""
    data = read_prompt_yaml(name, version)
    return str(data["system_prompt"]).strip(), str(data["user_template"]).strip()


def strip_json_fences(raw: str) -> str:
    """Strip optional outer Markdown code fences from an LLM response."""
    text = (raw or "").strip()
    if text.startswith("```"):
        return re.sub(r"^```(?:json)?\s*|\s*```$", "", text, flags=re.IGNORECASE | re.DOTALL).strip()
    return text


def parse_json_object(raw: str) -> dict[str, Any] | None:
    """Parse a JSON dict from LLM text, falling back to the outer brace span."""
    text = strip_json_fences(raw)
    try:
        loaded = json.loads(text)
        return loaded if isinstance(loaded, dict) else None
    except ValueError:
        match = re.search(r"\{.*\}", text, flags=re.DOTALL)
        if not match:
            return None
        try:
            loaded = json.loads(match.group(0))
            return loaded if isinstance(loaded, dict) else None
        except ValueError:
            return None
