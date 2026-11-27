"""Unit tests for query embedding and egress guard enforcement."""

import pytest

from app.core.config import settings
from app.ingestion.embed import (
    QUERY_PREFIX,
    EmbeddingClient,
    wrap_document_text,
    wrap_embedding_input,
    wrap_query_text,
)


def test_wrap_query_text() -> None:
    """Ensure query text prefix matches Architecture §7a requirement."""
    raw = "What were iPhone sales in fiscal 2025?"
    wrapped = wrap_query_text(raw)
    assert wrapped == f"{QUERY_PREFIX}{raw}"
    assert wrapped.startswith("query: ")


def test_wrap_embedding_input_matches_paths() -> None:
    """Verify single wrapper function adds query and document prefixes matching both paths (Architecture §7a)."""
    raw_query = "What were Apple's Services revenues in 2024?"
    raw_doc = "Services revenue was $85.2 billion."

    assert wrap_embedding_input(raw_query, kind="query") == f"query: {raw_query}"
    assert wrap_embedding_input(raw_doc, kind="document") == f"passage: {raw_doc}"
    assert wrap_document_text(raw_doc) == f"passage: {raw_doc}"

    with pytest.raises(ValueError, match="Invalid embedding input kind"):
        wrap_embedding_input("test", kind="unsupported")  # type: ignore[arg-type]


@pytest.mark.asyncio
async def test_embedding_api_rejects_unwrapped_inputs() -> None:
    """Ensure _call_embeddings_api rejects any raw unwrapped input that bypasses prefix wrapping."""
    client = EmbeddingClient()
    unwrapped_inputs = ["Raw text without query or passage prefix"]

    with pytest.raises(ValueError, match=r"Bypass detected: embedding input missing prefix wrapper"):
        await client._call_embeddings_api(unwrapped_inputs, is_public_data=True)


@pytest.mark.asyncio
async def test_embed_methods_always_apply_prefix(monkeypatch: pytest.MonkeyPatch) -> None:
    """Verify embed_query and embed_batch always apply correct prefix before transmission."""
    import httpx

    captured_payloads: list[dict] = []

    def mock_transport(request: httpx.Request) -> httpx.Response:
        import json
        payload = json.loads(request.content.decode("utf-8"))
        captured_payloads.append(payload)
        return httpx.Response(
            status_code=200,
            json={
                "data": [{"index": i, "embedding": [0.1] * 1536} for i in range(len(payload["input"]))],
                "usage": {"total_tokens": 10},
            },
        )

    client = EmbeddingClient()
    # Intercept httpx.AsyncClient
    orig_async_client = httpx.AsyncClient

    def make_mock_client(*args, **kwargs):
        kwargs["transport"] = httpx.MockTransport(mock_transport)
        return orig_async_client(*args, **kwargs)

    monkeypatch.setattr(httpx, "AsyncClient", make_mock_client)

    # 1. Test embed_query
    await client.embed_query("Apple revenue", is_public_data=True)
    assert len(captured_payloads) == 1
    assert captured_payloads[0]["input"] == ["query: Apple revenue"]

    # 2. Test embed_batch
    await client.embed_batch(["Note 1 overview", "Note 2 revenue"], is_public_data=True)
    assert len(captured_payloads) == 2
    assert captured_payloads[1]["input"] == ["passage: Note 1 overview", "passage: Note 2 revenue"]


@pytest.mark.asyncio
async def test_embed_query_enforces_egress_for_non_public(monkeypatch: pytest.MonkeyPatch) -> None:
    """embed_query must refuse non-public data when routed to an unverified third-party gateway."""
    monkeypatch.setattr(settings, "OPENAI_BASE_URL", "https://proxy.example/api/v1")
    client = EmbeddingClient()
    with pytest.raises(PermissionError) as exc_info:
        await client.embed_query("Sensitive internal query", is_public_data=False)
    assert "Refusing to send non-public data" in str(exc_info.value)


@pytest.mark.asyncio
async def test_embed_methods_require_is_public_data() -> None:
    """embed_batch, embed_query and vector_search_chunks must raise TypeError when is_public_data is omitted."""
    client = EmbeddingClient()

    # embed_query without is_public_data
    with pytest.raises(TypeError):
        await client.embed_query("test query")  # type: ignore[call-arg]

    # embed_batch without is_public_data
    with pytest.raises(TypeError):
        await client.embed_batch(["test doc"])  # type: ignore[call-arg]

    # embed_chunks without is_public_data
    with pytest.raises(TypeError):
        await client.embed_chunks(["test chunk"])  # type: ignore[call-arg]


@pytest.mark.asyncio
async def test_vector_search_chunks_requires_is_public_data() -> None:
    """vector_search_chunks must raise TypeError when is_public_data is omitted."""
    from unittest.mock import AsyncMock, MagicMock

    from app.retrieval.queries import vector_search_chunks

    mock_session = AsyncMock()
    mock_scope = MagicMock()

    with pytest.raises(TypeError):
        await vector_search_chunks(mock_session, "test", mock_scope)  # type: ignore[call-arg]
