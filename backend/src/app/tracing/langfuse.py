"""Langfuse tracing module with mandatory egress guard enforcement.

Non-negotiable rule (Architecture §8b & Production Checklist):
Every outbound path (generation, embeddings, re-ranker, Langfuse) must call
assert_egress_allowed before sending data.
"""

from __future__ import annotations

import base64
import logging
import time
import uuid
from typing import Any

import httpx

from app.core.config import settings
from app.core.security import assert_egress_allowed

logger = logging.getLogger(__name__)


async def record_langfuse_trace(
    question: str,
    answer: str,
    *,
    model: str,
    latency_ms: float,
    is_public_data: bool,
    rewritten_question: str | None = None,
    trace_name: str = "footnote-qa-stream",
    metadata: dict[str, Any] | None = None,
    http_client: httpx.AsyncClient | None = None,
) -> str:
    """Record an execution trace in Langfuse using OpenTelemetry ingestion format.

    Enforces assert_egress_allowed against is_public_data before any network transmission.
    Records both the original and rewritten question attributes on the trace span (§8a).
    Returns the trace ID (hex string).
    """
    # 1. Enforce egress security guard before constructing outbound network payload
    assert_egress_allowed(is_public_data=is_public_data)

    trace_id_hex = uuid.uuid4().hex  # 32 hex chars
    span_id_hex = uuid.uuid4().hex[:16]  # 16 hex chars
    now_nano = int(time.time() * 1e9)
    duration_nano = int(latency_ms * 1_000_000)

    pub_key = settings.LANGFUSE_PUBLIC_KEY
    sec_key = settings.LANGFUSE_SECRET_KEY
    host = settings.LANGFUSE_HOST.rstrip("/")

    if not pub_key or not sec_key:
        logger.info("Langfuse credentials not configured; generated local trace ID: %s", trace_id_hex)
        return trace_id_hex

    auth_str = f"{pub_key}:{sec_key}"
    basic_auth = base64.b64encode(auth_str.encode()).decode()

    effective_rewritten = (
        rewritten_question.strip()
        if isinstance(rewritten_question, str) and rewritten_question.strip()
        else question
    )

    trace_attributes: list[dict[str, Any]] = [
        {"key": "input.value", "value": {"stringValue": question}},
        {"key": "question.original", "value": {"stringValue": question}},
        {"key": "question.rewritten", "value": {"stringValue": effective_rewritten}},
        {"key": "output.value", "value": {"stringValue": answer}},
        {"key": "langfuse.trace.name", "value": {"stringValue": trace_name}},
        {"key": "model", "value": {"stringValue": model}},
    ]

    if metadata:
        for k, v in metadata.items():
            trace_attributes.append({"key": f"metadata.{k}", "value": {"stringValue": str(v)}})

    payload = {
        "resourceSpans": [
            {
                "resource": {
                    "attributes": [
                        {"key": "service.name", "value": {"stringValue": "footnote-backend"}},
                        {"key": "langfuse.project.id", "value": {"stringValue": pub_key}},
                    ]
                },
                "scopeSpans": [
                    {
                        "scope": {"name": "footnote-tracing"},
                        "spans": [
                            {
                                "traceId": trace_id_hex,
                                "spanId": span_id_hex,
                                "name": trace_name,
                                "kind": 1,  # SPAN_KIND_INTERNAL
                                "startTimeUnixNano": str(now_nano - duration_nano),
                                "endTimeUnixNano": str(now_nano),
                                "attributes": trace_attributes,
                                "status": {"code": 1},  # STATUS_CODE_OK
                            }
                        ],
                    }
                ],
            }
        ]
    }

    headers = {
        "Authorization": f"Basic {basic_auth}",
        "Content-Type": "application/json",
        "User-Agent": "Footnote-Tracer/1.0",
    }

    client = http_client or httpx.AsyncClient(timeout=10.0)
    close_client = http_client is None

    try:
        resp = await client.post(f"{host}/api/public/otel/v1/traces", json=payload, headers=headers)
        if resp.status_code not in (200, 201):
            logger.warning("Langfuse trace recording returned HTTP %d: %s", resp.status_code, resp.text)
        else:
            logger.info("Langfuse trace recorded successfully: %s", trace_id_hex)
    except (httpx.HTTPError, OSError) as exc:
        logger.warning("Failed to record Langfuse trace: %s", exc)
    finally:
        if close_client:
            await client.aclose()

    return trace_id_hex
