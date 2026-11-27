"""Embedding client for ingestion and retrieval.

Implements prefix wrapping, batched asynchronous embedding calls,
and token/cost tracking.
"""

from __future__ import annotations

from typing import Literal

import httpx

from app.core.config import settings
from app.core.security import assert_egress_allowed, mask_credential

# Prefix wrapping per Architecture §7a:
# "One wrapper function adds query and document prefixes so the two paths always match"
DOCUMENT_PREFIX = "passage: "
QUERY_PREFIX = "query: "


def wrap_embedding_input(text: str, kind: Literal["document", "query"]) -> str:
    """One wrapper function adding query or document prefix so the two paths always match (Architecture §7a)."""
    if kind == "query":
        return f"{QUERY_PREFIX}{text}"
    elif kind == "document":
        return f"{DOCUMENT_PREFIX}{text}"
    raise ValueError(f"Invalid embedding input kind: {kind!r}. Expected 'query' or 'document'.")


def wrap_document_text(text: str) -> str:
    """Add prefix to document text before embedding."""
    return wrap_embedding_input(text, kind="document")


def wrap_query_text(query: str) -> str:
    """Add prefix to search query before embedding."""
    return wrap_embedding_input(query, kind="query")


class EmbeddingClient:
    """Client for generating vector embeddings via OpenAI-compatible API."""

    def __init__(self) -> None:
        self.api_key = settings.OPENAI_API_KEY
        base = settings.OPENAI_BASE_URL.rstrip("/ ") if settings.OPENAI_BASE_URL else "https://api.openai.com/v1"
        self.endpoint_url = f"{base}/embeddings"
        self.model = settings.OPENAI_EMBEDDING_MODEL
        self.dimensions = settings.OPENAI_EMBEDDING_DIMENSIONS
        self.total_tokens_used = 0

    def __repr__(self) -> str:
        return (
            f"EmbeddingClient(endpoint='{self.endpoint_url}', "
            f"model='{self.model}', dimensions={self.dimensions}, "
            f"api_key='{mask_credential(self.api_key)}')"
        )

    @property
    def estimated_cost_usd(self) -> float:
        """Cost estimate for text-embedding-3-small ($0.02 per 1M tokens / $0.00002 per 1k tokens)."""
        return (self.total_tokens_used / 1_000_000) * 0.020

    async def _call_embeddings_api(
        self,
        wrapped_inputs: list[str],
        is_public_data: bool,
    ) -> list[list[float]]:
        """Low-level API call to the embeddings endpoint with egress enforcement and prefix verification."""
        if not wrapped_inputs:
            return []

        # Architecture §7a guard: verify no embedding call bypasses the prefix wrapper
        for item in wrapped_inputs:
            if not item.startswith((QUERY_PREFIX, DOCUMENT_PREFIX)):
                raise ValueError(
                    f"Bypass detected: embedding input missing prefix wrapper (must start with "
                    f"{QUERY_PREFIX!r} or {DOCUMENT_PREFIX!r})."
                )

        assert_egress_allowed(is_public_data=is_public_data)

        headers = {
            "Authorization": f"Bearer {self.api_key}",
            "Content-Type": "application/json",
        }
        payload = {
            "input": wrapped_inputs,
            "model": self.model,
        }

        async with httpx.AsyncClient(timeout=60.0) as client:
            resp = await client.post(self.endpoint_url, headers=headers, json=payload)
            if resp.status_code != 200:
                raise RuntimeError(
                    f"Embedding API request failed ({resp.status_code}): {resp.text}"
                )
            data = resp.json()
            usage = data.get("usage", {})
            self.total_tokens_used += usage.get("total_tokens", 0)

            items = data.get("data", [])
            # Sort by index to guarantee ordering matches input
            items.sort(key=lambda x: x["index"])
            return [item["embedding"] for item in items]

    async def embed_batch(
        self,
        texts: list[str],
        *,
        is_public_data: bool,
    ) -> list[list[float]]:
        """Embed a list of document strings, applying passage prefix.

        is_public_data is strictly required with no default.
        """
        wrapped_texts = [wrap_document_text(t) for t in texts]
        return await self._call_embeddings_api(wrapped_texts, is_public_data=is_public_data)

    async def embed_query(
        self,
        query: str,
        *,
        is_public_data: bool,
    ) -> list[float]:
        """Embed a single query string, applying query prefix.

        is_public_data is strictly required with no default.
        """
        wrapped_query = wrap_query_text(query)
        embeddings = await self._call_embeddings_api([wrapped_query], is_public_data=is_public_data)
        if not embeddings:
            raise RuntimeError("Embedding query returned no vectors")
        return embeddings[0]

    async def embed_chunks(
        self,
        chunk_texts: list[str],
        *,
        is_public_data: bool,
        batch_size: int = 25,
    ) -> list[list[float]]:
        """Embed an arbitrary number of chunk texts in sequential batches.

        is_public_data is strictly required with no default.
        """
        all_embeddings: list[list[float]] = []
        for i in range(0, len(chunk_texts), batch_size):
            batch = chunk_texts[i : i + batch_size]
            batch_vectors = await self.embed_batch(batch, is_public_data=is_public_data)
            all_embeddings.extend(batch_vectors)
        return all_embeddings
