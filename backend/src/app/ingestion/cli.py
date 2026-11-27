"""CLI entry point for filing ingestion."""

from __future__ import annotations

import asyncio
import sys

from app.db.engine import async_session_maker
from app.ingestion.pipeline import KNOWN_FILINGS, ingest_known_filing


async def main() -> None:
    if len(sys.argv) < 3 or sys.argv[1] != "ingest":
        print("Usage: python -m app.ingestion.cli ingest <accession_or_key>")
        print(f"Known filings: {', '.join(KNOWN_FILINGS.keys())}")
        sys.exit(1)

    target = sys.argv[2]
    print(f"Starting ingestion for target: {target}...")
    async with async_session_maker() as session:
        report = await ingest_known_filing(session, target)

    print("\n=== Ingestion Report ===")
    print(f"Filing ID:       {report.filing_id}")
    print(f"Accession:       {report.accession}")
    print(f"Company:         {report.company_ticker} (FY{report.fiscal_year})")
    print(f"Status:          {report.status}")
    print(f"Page Count:      {report.page_count}")
    print(f"Chunk Count:     {report.chunk_count}")
    print(f"Embedding Count: {report.embedding_count}")
    print(f"Tokens Used:     {report.total_tokens_used}")
    print(f"Estimated Cost:  ${report.estimated_cost_usd:.6f}")
    print(f"Parser Commit:   {report.parser_commit}")


if __name__ == "__main__":
    asyncio.run(main())
