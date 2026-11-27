"""Unit tests for Langfuse tracing and egress firewall enforcement."""

import httpx
import pytest

from app.tracing.langfuse import record_langfuse_trace


@pytest.mark.asyncio
async def test_langfuse_trace_requires_is_public_data() -> None:
    """Omitting is_public_data from record_langfuse_trace must raise TypeError."""
    with pytest.raises(TypeError):
        await record_langfuse_trace(  # type: ignore[call-arg]
            "Question?",
            "Answer.",
            model="gpt-5.4-mini-2026-03-17",
            latency_ms=100.0,
        )


@pytest.mark.asyncio
async def test_langfuse_trace_enforces_egress_guard_for_non_public(monkeypatch: pytest.MonkeyPatch) -> None:
    """Non-public data routed through an unverified proxy must trigger PermissionError."""
    from app.core.config import settings

    monkeypatch.setattr(settings, "OPENAI_BASE_URL", "https://proxy.example/api/v1")
    monkeypatch.setattr(settings, "LANGFUSE_PUBLIC_KEY", "pk-lf-test")
    monkeypatch.setattr(settings, "LANGFUSE_SECRET_KEY", "sk-lf-test")

    with pytest.raises(PermissionError) as exc_info:
        await record_langfuse_trace(
            "Internal confidential query",
            "Internal confidential response",
            model="gpt-5.4-mini-2026-03-17",
            latency_ms=150.0,
            is_public_data=False,
        )
    assert "Refusing to send non-public data" in str(exc_info.value)


@pytest.mark.asyncio
async def test_langfuse_trace_noop_when_keys_missing(monkeypatch: pytest.MonkeyPatch) -> None:
    """When Langfuse credentials are not configured, record_langfuse_trace returns local ID without network call."""
    from app.core.config import settings

    monkeypatch.setattr(settings, "LANGFUSE_PUBLIC_KEY", "")
    monkeypatch.setattr(settings, "LANGFUSE_SECRET_KEY", "")

    trace_id = await record_langfuse_trace(
        "Question?",
        "Answer.",
        model="gpt-5.4-mini-2026-03-17",
        latency_ms=100.0,
        is_public_data=True,
    )
    assert len(trace_id) == 32


@pytest.mark.asyncio
async def test_langfuse_trace_records_successful_payload(monkeypatch: pytest.MonkeyPatch) -> None:
    """Public trace constructs valid OpenTelemetry payload and returns trace ID."""
    from app.core.config import settings

    monkeypatch.setattr(settings, "LANGFUSE_PUBLIC_KEY", "pk-lf-test")
    monkeypatch.setattr(settings, "LANGFUSE_SECRET_KEY", "sk-lf-test")
    monkeypatch.setattr(settings, "LANGFUSE_HOST", "https://cloud.langfuse.com")
    posted_payload = {}

    def handler(request: httpx.Request) -> httpx.Response:
        import json
        nonlocal posted_payload
        posted_payload = json.loads(request.content)
        return httpx.Response(200, json={"status": "ok"})

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    trace_id = await record_langfuse_trace(
        "How did iPhone sales change in fiscal 2025?",
        "iPhone net sales were $209,586 million in fiscal 2025 [P1].",
        model="gpt-5.4-mini-2026-03-17",
        latency_ms=250.0,
        is_public_data=True,
        http_client=client,
    )

    assert len(trace_id) == 32
    assert "resourceSpans" in posted_payload
    spans = posted_payload["resourceSpans"][0]["scopeSpans"][0]["spans"]
    assert len(spans) == 1
    assert spans[0]["traceId"] == trace_id
    attrs = {a["key"]: a["value"]["stringValue"] for a in spans[0]["attributes"]}
    assert attrs["question.original"] == "How did iPhone sales change in fiscal 2025?"
    assert attrs["question.rewritten"] == "How did iPhone sales change in fiscal 2025?"


@pytest.mark.asyncio
async def test_langfuse_trace_logs_original_and_rewritten_question(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Trace span must include distinct original and rewritten question attributes when rewritten."""
    from app.core.config import settings

    monkeypatch.setattr(settings, "LANGFUSE_PUBLIC_KEY", "pk-lf-test")
    monkeypatch.setattr(settings, "LANGFUSE_SECRET_KEY", "sk-lf-test")
    monkeypatch.setattr(settings, "LANGFUSE_HOST", "https://cloud.langfuse.com")
    posted_payload: dict = {}

    def handler(request: httpx.Request) -> httpx.Response:
        import json

        nonlocal posted_payload
        posted_payload = json.loads(request.content)
        return httpx.Response(200, json={"status": "ok"})

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    orig = "What about 2023?"
    rewritten = "What were Apple's Services net sales in fiscal 2023?"

    trace_id = await record_langfuse_trace(
        orig,
        "Apple Services net sales were $85,200 million in fiscal 2023 [P1].",
        model="gpt-5.4-mini-2026-03-17",
        latency_ms=190.0,
        is_public_data=True,
        rewritten_question=rewritten,
        http_client=client,
    )

    assert len(trace_id) == 32
    spans = posted_payload["resourceSpans"][0]["scopeSpans"][0]["spans"]
    attrs = {a["key"]: a["value"]["stringValue"] for a in spans[0]["attributes"]}
    assert attrs["input.value"] == orig
    assert attrs["question.original"] == orig
    assert attrs["question.rewritten"] == rewritten
