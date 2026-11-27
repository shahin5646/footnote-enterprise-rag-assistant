"""Integration test verifying zero v2 chunks in database (M1 Item 3)."""

from __future__ import annotations

import pytest
from sqlalchemy import text


@pytest.mark.integration
@pytest.mark.asyncio
async def test_no_v2_chunks_in_database(test_db_session) -> None:
    """Database must contain strictly zero c_v2_ chunks."""
    session = test_db_session
    result = await session.execute(text("SELECT count(*) FROM chunks WHERE id LIKE 'c_v2_%'"))
    v2_count = result.scalar()
    assert v2_count == 0, f"Database contains {v2_count} v2 chunks; expected 0"
