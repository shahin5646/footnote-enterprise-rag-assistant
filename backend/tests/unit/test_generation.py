"""Unit tests for grounded generation node (Conditions 2, 3, 6)."""

import httpx
import pytest

from app.core.source import derive_is_public_data
from app.graph.nodes.generate import format_chunk_passage, generate_grounded_answer


class MockChunk:
    def __init__(self, text: str, page: int = 23, ticker: str = "AAPL", section: str = "Item 7") -> None:
        self.text = text
        self.header = f"{ticker} | 10-K | FY2025 | {section}"
        self.printed_page = page
        self.company_ticker = ticker
        self.fiscal_year = 2025
        self.section = section
        self.metadata_ = {
            "form": "10-K",
            "company_name": "Apple Inc.",
            "source_url": "https://www.sec.gov/ix?doc=/Archives/edgar/data/320193/000032019325000079/aapl-20250927.htm",
        }


def test_derive_is_public_data_from_provenance() -> None:
    """derive_is_public_data accurately distinguishes public SEC filings from private notes."""
    # SEC EDGAR filings are public
    assert derive_is_public_data(source_url="https://www.sec.gov/edgar/filings") is True
    assert derive_is_public_data(form="10-K") is True
    assert derive_is_public_data(form="10-Q") is True
    assert derive_is_public_data(source_type="sec_edgar") is True

    # Internal analyst notes, client portfolios, empty sources are non-public
    assert derive_is_public_data(source_type="internal_notes") is False
    assert derive_is_public_data(source_type="client_portfolio") is False
    assert derive_is_public_data(source_url=None, form=None, source_type=None) is False


@pytest.mark.asyncio
async def test_generation_empty_chunks_returns_refusal() -> None:
    """Empty retrieved chunks must return exact refusal message."""
    res = await generate_grounded_answer("What is the revenue?", [])
    assert res.answer == "I couldn't find that in the filings I can access."
    assert res.citations == []
    assert res.finish_reason == "no_chunks"


@pytest.mark.asyncio
async def test_generate_detects_truncation_error() -> None:
    """finish_reason == 'length' must be treated as an explicit error."""
    chunk = MockChunk(text="iPhone net sales: $209,586")

    # Mock transport returning truncated response
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "id": "chatcmpl-test-trunc",
                "model": "gpt-5.6-luna",
                "choices": [
                    {
                        "finish_reason": "length",
                        "message": {"role": "assistant", "content": "In fiscal 2025, iPhone sales were"},
                    }
                ],
                "usage": {"prompt_tokens": 100, "completion_tokens": 3000, "total_tokens": 3100},
            },
        )

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    with pytest.raises(RuntimeError) as exc_info:
        await generate_grounded_answer("What were sales?", [chunk], http_client=client)  # type: ignore[arg-type]
    assert "truncated" in str(exc_info.value).lower()


@pytest.mark.asyncio
async def test_generate_detects_empty_response_error() -> None:
    """Empty content returned by model must be treated as an explicit error."""
    chunk = MockChunk(text="iPhone net sales: $209,586")

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "id": "chatcmpl-test-empty",
                "model": "gpt-5.6-luna",
                "choices": [
                    {
                        "finish_reason": "stop",
                        "message": {"role": "assistant", "content": "   "},
                    }
                ],
                "usage": {"prompt_tokens": 100, "completion_tokens": 10, "total_tokens": 110},
            },
        )

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    with pytest.raises(RuntimeError) as exc_info:
        await generate_grounded_answer("What were sales?", [chunk], http_client=client)  # type: ignore[arg-type]
    assert "empty response" in str(exc_info.value).lower()


@pytest.mark.asyncio
async def test_generate_logs_and_returns_valid_answer(caplog: pytest.LogCaptureFixture) -> None:
    """Successful generation logs telemetry and verifies numbers."""
    chunk = MockChunk(text="iPhone net sales were $209,586 million in fiscal 2025, up 4% from $201,183 million in 2024.")

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "id": "chatcmpl-test-success-123",
                "model": "gpt-5.6-luna",
                "choices": [
                    {
                        "finish_reason": "stop",
                        "message": {
                            "role": "assistant",
                            "content": "iPhone net sales rose 4% to $209,586 million in 2025 from $201,183 million in 2024 [P1]."
                        },
                    }
                ],
                "usage": {
                    "prompt_tokens": 150,
                    "completion_tokens": 30,
                    "total_tokens": 180,
                    "completion_tokens_details": {"reasoning_tokens": 0},
                },
            },
        )

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    with caplog.at_level("INFO"):
        res = await generate_grounded_answer("How did iPhone sales change?", [chunk], http_client=client)  # type: ignore[arg-type]

    assert "209,586" in res.answer
    assert len(res.citations) == 1
    assert "page 23" in res.citations[0]
    assert res.number_check.is_verified is True
    assert res.request_id == "chatcmpl-test-success-123"
    assert res.usage["total_tokens"] == 180


@pytest.mark.asyncio
async def test_generate_alerts_on_model_mismatch(caplog: pytest.LogCaptureFixture) -> None:
    """When returned model differs from configured model, an alert must be logged."""
    chunk = MockChunk(text="iPhone net sales were $209,586 in 2025.")

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "id": "chatcmpl-test-mismatch",
                "model": "gpt-4o-mini-proxy-rewrite",  # Differing returned model
                "choices": [
                    {
                        "finish_reason": "stop",
                        "message": {"role": "assistant", "content": "iPhone sales were $209,586 in 2025 [P1]."},
                    }
                ],
                "usage": {"prompt_tokens": 100, "completion_tokens": 20, "total_tokens": 120},
            },
        )

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    with caplog.at_level("WARNING"):
        res = await generate_grounded_answer("Sales?", [chunk], model="gpt-5.6-luna", http_client=client)  # type: ignore[arg-type]

    assert res.model == "gpt-4o-mini-proxy-rewrite"
    assert any("ALERT: Model name mismatch!" in record.message for record in caplog.records)


def test_build_chat_payload_reasoning_vs_standard() -> None:
    """Payload construction distinguishes reasoning models from standard models."""
    from app.graph.nodes.generate import build_chat_payload, is_reasoning_model

    assert is_reasoning_model("gpt-5-mini-2025-08-07") is True
    assert is_reasoning_model("gpt-5.4-mini-2026-03-17") is True
    assert is_reasoning_model("gpt-5.4-nano-2026-03-17") is True
    assert is_reasoning_model("gpt-5") is True
    assert is_reasoning_model("o1-mini") is True
    assert is_reasoning_model("gpt-4o-mini") is False
    assert is_reasoning_model("gpt-4o") is False

    # Reasoning model payload
    p_reasoning = build_chat_payload("gpt-5-mini-2025-08-07", "sys", "usr")
    assert "reasoning_effort" in p_reasoning
    assert "temperature" not in p_reasoning

    # Standard model payload
    p_standard = build_chat_payload("gpt-4o-mini", "sys", "usr")
    assert "reasoning_effort" not in p_standard
    assert p_standard.get("temperature") == 0.0


@pytest.mark.asyncio
async def test_generate_executes_fallback_on_primary_failure(
    caplog: pytest.LogCaptureFixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """When primary model fails (404/5xx), generation routes to fallback if configured."""
    monkeypatch.setattr("app.graph.nodes.generate.settings.FALLBACK_CHAT_MODEL", "gpt-5.2-2025-12-11")
    chunk = MockChunk(text="iPhone net sales were $209,586 million in fiscal 2025.")
    attempts = []

    def handler(request: httpx.Request) -> httpx.Response:
        import json

        body = json.loads(request.content)
        model_req = body.get("model")
        attempts.append(model_req)

        if model_req == "gpt-5-mini-2025-08-07":
            # Primary model returns 404 (or 500)
            return httpx.Response(404, json={"error": {"message": "model_not_found"}})
        elif model_req == "gpt-5.2-2025-12-11":
            # Fallback model succeeds
            return httpx.Response(
                200,
                json={
                    "id": "chatcmpl-fallback-456",
                    "model": "gpt-5.2-2025-12-11",
                    "choices": [
                        {
                            "finish_reason": "stop",
                            "message": {
                                "role": "assistant",
                                "content": "iPhone net sales reached $209,586 million in fiscal 2025 [P1]."
                            },
                        }
                    ],
                    "usage": {"prompt_tokens": 120, "completion_tokens": 25, "total_tokens": 145},
                },
            )
        return httpx.Response(400)

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    with caplog.at_level("WARNING"):
        res = await generate_grounded_answer(
            "What were sales?",
            [chunk],  # pyright: ignore[reportArgumentType]
            model="gpt-5-mini-2025-08-07",
            http_client=client,
        )

    assert attempts == ["gpt-5-mini-2025-08-07", "gpt-5.2-2025-12-11"]
    assert res.model == "gpt-5.2-2025-12-11"
    assert "209,586" in res.answer
    assert any("executing fallback to 'gpt-5.2-2025-12-11'" in record.message for record in caplog.records)


@pytest.mark.asyncio
async def test_generation_fails_closed_when_fallback_is_none(monkeypatch: pytest.MonkeyPatch) -> None:
    """When FALLBACK_CHAT_MODEL is None or empty, generation fails closed and raises HTTP error directly."""
    monkeypatch.setattr("app.graph.nodes.generate.settings.FALLBACK_CHAT_MODEL", None)
    chunk = MockChunk(text="iPhone net sales were $209,586 million in fiscal 2025.")

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(500, json={"error": {"message": "internal_error"}})

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    with pytest.raises(httpx.HTTPStatusError):
        await generate_grounded_answer(
            "What were sales?",
            [chunk],  # pyright: ignore[reportArgumentType]
            model="gpt-5.4-mini-2026-03-17",
            http_client=client,
        )


def test_format_chunk_passage_byte_identical_to_legacy() -> None:
    """Verify format_chunk_passage outputs byte-identical passages to the legacy inline code.

    Evaluates across all 3 variants:
    1. Text chunk
    2. Table chunk with units
    3. Table chunk without units
    """

    class ChunkVariant:
        def __init__(
            self,
            text: str,
            kind: str = "text",
            units: str | None = None,
            header: str = "AAPL | 10-K | FY2025 | Item 7",
        ) -> None:
            self.text = text
            self.kind = kind
            self.header = header
            self.metadata_ = {"units": units} if units is not None else {}

    def legacy_inline_formatter(c: ChunkVariant, tag: str, citation: str) -> str:
        if getattr(c, "kind", "") == "table":
            units_decl = (
                c.metadata_.get("units", "units not stated")
                if getattr(c, "metadata_", None)
                else "units not stated"
            )
            return f"[{tag}] (Source: {citation}) [Table Units: {units_decl}]\n{c.header}\n\n{c.text}"
        else:
            return f"[{tag}] (Source: {citation})\n{c.header}\n\n{c.text}"

    # 1. Text chunk
    c_text = ChunkVariant(
        text="Total net sales increased by 6% or $25,126 million during 2025.",
        kind="text",
    )
    res_text = format_chunk_passage(
        c_text, tag="P1", citation="Apple Inc. FY2025 10-K, p. 23"  # pyright: ignore[reportArgumentType]
    )
    legacy_text = legacy_inline_formatter(c_text, tag="P1", citation="Apple Inc. FY2025 10-K, p. 23")
    assert res_text == legacy_text
    assert res_text == (
        "[P1] (Source: Apple Inc. FY2025 10-K, p. 23)\n"
        "AAPL | 10-K | FY2025 | Item 7\n\n"
        "Total net sales increased by 6% or $25,126 million during 2025."
    )

    # 2. Table chunk with units
    c_table_units = ChunkVariant(
        text="iPhone | $209,586 | 4% | $201,183",
        kind="table",
        units="(dollars in millions)",
    )
    res_table_units = format_chunk_passage(
        c_table_units, tag="P2", citation="Apple Inc. FY2025 10-K, p. 23"  # pyright: ignore[reportArgumentType]
    )
    legacy_table_units = legacy_inline_formatter(
        c_table_units, tag="P2", citation="Apple Inc. FY2025 10-K, p. 23"
    )
    assert res_table_units == legacy_table_units
    assert res_table_units == (
        "[P2] (Source: Apple Inc. FY2025 10-K, p. 23) [Table Units: (dollars in millions)]\n"
        "AAPL | 10-K | FY2025 | Item 7\n\n"
        "iPhone | $209,586 | 4% | $201,183"
    )

    # 3. Table chunk without units (synthetic sample verifying units not stated fallback)
    c_table_no_units = ChunkVariant(
        text="Services | $96,169 | 13% | $85,200",  # Synthetic sample data
        kind="table",
        units=None,
    )
    res_table_no_units = format_chunk_passage(
        c_table_no_units, tag="P3", citation="Apple Inc. FY2025 10-K, p. 23"  # pyright: ignore[reportArgumentType]
    )
    legacy_table_no_units = legacy_inline_formatter(
        c_table_no_units, tag="P3", citation="Apple Inc. FY2025 10-K, p. 23"
    )
    assert res_table_no_units == legacy_table_no_units
    assert res_table_no_units == (
        "[P3] (Source: Apple Inc. FY2025 10-K, p. 23) [Table Units: units not stated]\n"
        "AAPL | 10-K | FY2025 | Item 7\n\n"
        "Services | $96,169 | 13% | $85,200"
    )
