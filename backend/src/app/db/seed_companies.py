"""Seed pilot companies into the database (M0.9b).

Seeds AAPL, AMZN, GOOGL, MSFT, NVDA if missing and verifies sector partitions.
"""

from __future__ import annotations

import asyncio
from typing import Any

from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.engine import async_session_maker
from app.db.models import Company

PILOT_COMPANIES: list[dict[str, Any]] = [
    {
        "ticker": "AAPL",
        "cik": "0000320193",
        "name": "Apple Inc.",
        "sector": "Technology",
        "fiscal_year_end_month": 9,
    },
    {
        "ticker": "AMZN",
        "cik": "0001018724",
        "name": "Amazon.com, Inc.",
        "sector": "Consumer Cyclical",
        "fiscal_year_end_month": 12,
    },
    {
        "ticker": "GOOGL",
        "cik": "0001652044",
        "name": "Alphabet Inc.",
        "sector": "Communication Services",
        "fiscal_year_end_month": 12,
    },
    {
        "ticker": "MSFT",
        "cik": "0000789019",
        "name": "Microsoft Corporation",
        "sector": "Technology",
        "fiscal_year_end_month": 6,
    },
    {
        "ticker": "NVDA",
        "cik": "0001045810",
        "name": "NVIDIA Corporation",
        "sector": "Technology",
        "fiscal_year_end_month": 1,
    },
]

# Short display names aligned with §1b messages and planner prompts.
COMPANY_DISPLAY_NAMES: dict[str, str] = {
    "AAPL": "Apple",
    "AMZN": "Amazon",
    "GOOGL": "Alphabet",
    "MSFT": "Microsoft",
    "NVDA": "NVIDIA",
}


async def seed_pilot_companies(session: AsyncSession) -> dict[str, str]:
    """Ensure all 5 pilot companies exist in the companies table.

    Returns dict mapping ticker to 'created' or 'already_exists'.
    """
    status: dict[str, str] = {}
    for comp_data in PILOT_COMPANIES:
        ticker = comp_data["ticker"]
        stmt = select(Company).where(Company.ticker == ticker)
        res = await session.execute(stmt)
        existing = res.scalar_one_or_none()
        if existing is None:
            comp = Company(
                ticker=ticker,
                cik=comp_data["cik"],
                name=comp_data["name"],
                sector=comp_data["sector"],
                fiscal_year_end_month=comp_data["fiscal_year_end_month"],
            )
            session.add(comp)
            status[ticker] = "created"
        else:
            status[ticker] = "already_exists"
    await session.commit()
    return status


async def verify_sector_partitions(session: AsyncSession) -> list[str]:
    """Verify that chunks partitions exist for the pilot company sectors."""
    query = text(
        """
        SELECT c.relname
        FROM pg_class c
        JOIN pg_inherits i ON i.inhrelid = c.oid
        JOIN pg_class p ON p.oid = i.inhparent
        WHERE p.relname = 'chunks';
        """
    )
    res = await session.execute(query)
    partitions = [row[0] for row in res.fetchall()]
    return partitions


async def main() -> None:
    async with async_session_maker() as session:
        statuses = await seed_pilot_companies(session)
        print("Pilot companies seed status:")
        for t, st in statuses.items():
            print(f"  {t}: {st}")

        partitions = await verify_sector_partitions(session)
        print(f"\nExisting chunks partitions in DB: {partitions}")


if __name__ == "__main__":
    asyncio.run(main())
