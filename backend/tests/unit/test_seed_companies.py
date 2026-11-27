"""Unit tests for pilot companies seed logic (M0.9b)."""

from unittest.mock import AsyncMock, MagicMock

import pytest

from app.db.seed_companies import PILOT_COMPANIES, seed_pilot_companies


def test_pilot_companies_metadata_complete() -> None:
    tickers = {c["ticker"] for c in PILOT_COMPANIES}
    assert tickers == {"AAPL", "AMZN", "GOOGL", "MSFT", "NVDA"}

    expected_sectors = {
        "AAPL": "Technology",
        "MSFT": "Technology",
        "NVDA": "Technology",
        "AMZN": "Consumer Cyclical",
        "GOOGL": "Communication Services",
    }

    for c in PILOT_COMPANIES:
        assert c["sector"] == expected_sectors[c["ticker"]]
        assert len(c["cik"]) == 10
        assert 1 <= c["fiscal_year_end_month"] <= 12


@pytest.mark.asyncio
async def test_seed_pilot_companies_idempotent() -> None:
    mock_session = AsyncMock()
    mock_session.add = MagicMock()

    # First call: company exists
    mock_existing_result = MagicMock()
    mock_existing_result.scalar_one_or_none.return_value = MagicMock()
    mock_session.execute.return_value = mock_existing_result

    statuses = await seed_pilot_companies(mock_session)
    for t in ["AAPL", "AMZN", "GOOGL", "MSFT", "NVDA"]:
        assert statuses[t] == "already_exists"

    # Second call: company missing
    mock_missing_result = MagicMock()
    mock_missing_result.scalar_one_or_none.return_value = None
    mock_session.execute.return_value = mock_missing_result

    statuses_missing = await seed_pilot_companies(mock_session)
    for t in ["AAPL", "AMZN", "GOOGL", "MSFT", "NVDA"]:
        assert statuses_missing[t] == "created"
    assert mock_session.add.call_count == 5
