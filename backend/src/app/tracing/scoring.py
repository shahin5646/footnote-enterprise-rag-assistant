"""Per-request online checks and Langfuse trace attach_score wrapper (M4)."""

from __future__ import annotations

import base64
import hashlib
import json
import logging
import re
from collections.abc import Callable
from dataclasses import dataclass
from functools import lru_cache
from typing import Any

import httpx
from langchain_core.messages import HumanMessage, SystemMessage

from app.api.schemas import (
    DoneEvent,
    IdkEvent,
    NoticeEvent,
    RefusalEvent,
    SentenceEvent,
    StreamEvent,
)
from app.core.config import settings
from app.core.security import assert_egress_allowed

logger = logging.getLogger(__name__)

_EMAIL_PATTERN = re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b")
_SECRET_PATTERN = re.compile(r"\b(?:sk-[A-Za-z0-9_-]{12,}|sbp_[A-Za-z0-9]{12,})\b")


@dataclass(frozen=True)
class OnlineCheckScores:
    """Lightweight deterministic online quality & safety checks attached to every live trace."""

    schema_valid: bool
    citations_present: bool
    refusal_flag: bool
    no_sensitive_leak: bool

    def as_score_dict(self) -> dict[str, float]:
        return {
            "schema_valid": 1.0 if self.schema_valid else 0.0,
            "citations_present": 1.0 if self.citations_present else 0.0,
            "refusal_flag": 1.0 if self.refusal_flag else 0.0,
            "no_sensitive_leak": 1.0 if self.no_sensitive_leak else 0.0,
        }


def run_online_checks(events: list[StreamEvent]) -> OnlineCheckScores:
    """Evaluate streamed SSE events for schema integrity, citation presence, refusal flag, and leak checks."""
    schema_valid = bool(events) and isinstance(events[-1], DoneEvent)
    sentences = [ev for ev in events if isinstance(ev, SentenceEvent)]
    citations_present = True if not sentences else all(len(s.citations) >= 1 for s in sentences)
    refusal_flag = any(isinstance(ev, (RefusalEvent, IdkEvent)) for ev in events)

    # Scan rendered output fields only for accidental personal emails / secret tokens.
    text_samples = [
        *[s.text for s in sentences],
        *[n.message for n in events if isinstance(n, NoticeEvent)],
    ]
    combined = "\n".join(text_samples)
    no_sensitive_leak = not (_EMAIL_PATTERN.search(combined) or _SECRET_PATTERN.search(combined))

    return OnlineCheckScores(
        schema_valid=schema_valid,
        citations_present=citations_present,
        refusal_flag=refusal_flag,
        no_sensitive_leak=no_sensitive_leak,
    )


OnlineAlertCallback = Callable[[dict[str, Any]], None]


def check_online_score_alert(
    scores: OnlineCheckScores,
    *,
    trace_id: str | None = None,
    alert_callback: OnlineAlertCallback | None = None,
) -> dict[str, Any] | None:
    """Emit a structured alert when online schema, citation, or leak checks fail (§11a)."""
    failed_checks: list[str] = []
    if not scores.schema_valid:
        failed_checks.append("schema_valid")
    if not scores.citations_present:
        failed_checks.append("citations_present")
    if not scores.no_sensitive_leak:
        failed_checks.append("no_sensitive_leak")
    if not failed_checks:
        return None

    payload: dict[str, Any] = {
        "event": "online_quality_alert",
        "trace_id": trace_id,
        "failed_checks": failed_checks,
    }
    logger.warning(
        "online_quality_alert trace_id=%s failed_checks=%s",
        trace_id,
        ",".join(failed_checks),
    )
    if alert_callback is not None:
        alert_callback(payload)
    return payload


async def attach_score(
    trace_id: str,
    name: str,
    value: float,
    *,
    is_public_data: bool,
    comment: str | None = None,
    http_client: httpx.AsyncClient | None = None,
) -> bool:
    """Attach a numeric evaluation score to a Langfuse trace behind assert_egress_allowed."""
    assert_egress_allowed(is_public_data=is_public_data)

    pub_key = (settings.LANGFUSE_PUBLIC_KEY or "").strip()
    sec_key = (settings.LANGFUSE_SECRET_KEY or "").strip()
    if not pub_key or not sec_key:
        logger.info("Langfuse keys not configured; skipped remote attach_score for trace_id=%s", trace_id)
        return False

    host = settings.LANGFUSE_HOST.rstrip("/")
    basic_auth = base64.b64encode(f"{pub_key}:{sec_key}".encode()).decode()
    payload: dict[str, Any] = {
        "traceId": trace_id,
        "name": name,
        "value": float(value),
    }
    if comment:
        payload["comment"] = comment

    headers = {
        "Authorization": f"Basic {basic_auth}",
        "Content-Type": "application/json",
        "User-Agent": "Footnote-Scorer/1.0",
    }

    client = http_client or httpx.AsyncClient(timeout=10.0)
    close_client = http_client is None
    try:
        resp = await client.post(f"{host}/api/public/scores", json=payload, headers=headers)
        return resp.status_code in (200, 201, 202)
    except (httpx.HTTPError, OSError) as exc:
        logger.warning("Failed to attach score %s to trace_id=%s: %s", name, trace_id, exc)
        return False
    finally:
        if close_client:
            await client.aclose()


@lru_cache(maxsize=4)
def _load_online_judge_prompt(version: str = "v2") -> tuple[str, str]:
    """Load versioned judge prompt template from src/app/prompts without evals imports."""
    from app.graph.llm import load_prompt_pair

    return load_prompt_pair("judge", version)


def should_sample_online_judge(
    trace_id: str | None,
    *,
    sample_rate: float | None = None,
    rng_fn: Callable[[], float] | None = None,
) -> bool:
    """Deterministically sample traces at `ONLINE_JUDGE_SAMPLE_RATE` (default 0.0 off)."""
    if not trace_id:
        return False
    rate = settings.ONLINE_JUDGE_SAMPLE_RATE if sample_rate is None else float(sample_rate)
    if rate <= 0.0:
        return False
    if rate >= 1.0:
        return True
    if rng_fn is not None:
        return float(rng_fn()) < rate
    digest = hashlib.sha256(trace_id.encode("utf-8")).digest()
    unit_val = int.from_bytes(digest[:8], "big") / float(1 << 64)
    return unit_val < rate


@dataclass(frozen=True)
class OnlineJudgeSampleResult:
    """Outcome of optional sampled online judge evaluation on a streamed trace."""

    sampled: bool
    supported: bool | None = None
    relevancy_score: float | None = None
    reason: str = ""
    alert_triggered: bool = False


async def maybe_run_online_judge_sample(
    *,
    trace_id: str | None,
    question: str,
    passages: list[str],
    answer: str,
    is_public_data: bool,
    sample_rate: float | None = None,
    judge_model: str | None = None,
    rng_fn: Callable[[], float] | None = None,
    http_client: httpx.AsyncClient | None = None,
    alert_callback: OnlineAlertCallback | None = None,
) -> OnlineJudgeSampleResult:
    """Run sampled independent online judge scoring behind assert_egress_allowed (§11a)."""
    assert_egress_allowed(is_public_data=is_public_data)
    if not trace_id or not should_sample_online_judge(
        trace_id, sample_rate=sample_rate, rng_fn=rng_fn
    ):
        return OnlineJudgeSampleResult(sampled=False, reason="not_sampled")

    chosen_model = (judge_model if judge_model is not None else settings.JUDGE_CHAT_MODEL) or ""
    chosen_model = chosen_model.strip()
    if not chosen_model:
        return OnlineJudgeSampleResult(sampled=False, reason="judge_model_unconfigured")
    if chosen_model == settings.OPENAI_CHAT_MODEL.strip():
        raise ValueError("Online judge model must differ from primary generator model.")
    if not passages or not answer.strip():
        return OnlineJudgeSampleResult(sampled=False, reason="missing_context")

    from app.graph.llm import invoke_chat_with_retry, strip_json_fences

    sys_prompt, user_tmpl = _load_online_judge_prompt("v2")
    passages_block = "\n\n---\n\n".join(passages)
    user_content = user_tmpl.format(
        question=question,
        passages_block=passages_block,
        answer=answer,
    )

    try:
        ai_msg = await invoke_chat_with_retry(
            chosen_model,
            [SystemMessage(content=sys_prompt), HumanMessage(content=user_content)],
            is_public_data=is_public_data,
            http_client=http_client,
            user_agent="Footnote-OnlineJudge/1.0",
            max_retries=1,
        )
        raw = strip_json_fences(str(getattr(ai_msg, "content", "") or ""))
        parsed = json.loads(raw)
        supported = bool(parsed.get("supported"))
        rel_raw = parsed.get("relevancy_score")
        relevancy = (
            max(0.0, min(1.0, float(rel_raw)))
            if isinstance(rel_raw, (int, float))
            else None
        )
    except (httpx.HTTPError, OSError, json.JSONDecodeError, ValueError, RuntimeError) as exc:
        logger.warning("Online judge sample failed for trace_id=%s: %s", trace_id, type(exc).__name__)
        return OnlineJudgeSampleResult(sampled=True, reason=type(exc).__name__)

    await attach_score(
        trace_id,
        "online_judge_faithfulness",
        1.0 if supported else 0.0,
        is_public_data=is_public_data,
        http_client=http_client,
    )
    if relevancy is not None:
        await attach_score(
            trace_id,
            "online_judge_relevancy",
            relevancy,
            is_public_data=is_public_data,
            http_client=http_client,
        )

    alert_triggered = not supported
    if alert_triggered:
        payload: dict[str, Any] = {
            "event": "online_quality_alert",
            "trace_id": trace_id,
            "failed_checks": ["online_judge_faithfulness"],
        }
        logger.warning(
            "online_quality_alert trace_id=%s failed_checks=online_judge_faithfulness",
            trace_id,
        )
        if alert_callback is not None:
            alert_callback(payload)

    return OnlineJudgeSampleResult(
        sampled=True,
        supported=supported,
        relevancy_score=relevancy,
        reason=str(parsed.get("reason", ""))[:200],
        alert_triggered=alert_triggered,
    )
