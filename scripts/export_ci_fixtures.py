"""Export CI fixtures for hermetic Tier 1 CI runs.

Exports:
1. backend/tests/fixtures/ci_fixture_metadata.json (SHA-256 of ingestion files + commit)
2. backend/tests/fixtures/ci_chunks.json.gz (453 chunks: AAPL FY25 [187], AAPL FY21 [1], AMZN FY24 [265])
3. backend/tests/fixtures/ci_embeddings.bin.gz (453 x 1536 float16 vectors via stdlib struct)
4. backend/tests/fixtures/ci_replay_fixture.json (G01, G03, G04, G16 answers + chunk_ids referencing ci_chunks)
"""

import asyncio
import gzip
import hashlib
import json
import struct
import sys
from pathlib import Path

# Add backend/src to path
repo_root = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(repo_root / "backend" / "src"))

from app.db.engine import async_session_maker
from app.db.models import Chunk, Filing
from sqlalchemy import select

INGESTION_FILES = [
    "backend/src/app/ingestion/parser.py",
    "backend/src/app/ingestion/chunker.py",
    "backend/src/app/ingestion/pipeline.py",
    "backend/src/app/ingestion/embed.py",
]

def compute_file_sha256(path: Path) -> str:
    with open(path, "rb") as f:
        # Normalize CRLF to LF so hashes are invariant across Windows and Linux CI checkouts
        content = f.read().replace(b"\r\n", b"\n")
        return hashlib.sha256(content).hexdigest()

async def export_fixtures():
    fixtures_dir = repo_root / "backend" / "tests" / "fixtures"
    fixtures_dir.mkdir(parents=True, exist_ok=True)
    
    # 1. Compute file hashes
    file_hashes = {}
    for rel_path in INGESTION_FILES:
        full_path = repo_root / rel_path
        if not full_path.exists():
            raise FileNotFoundError(f"Monitored file not found: {full_path}")
        file_hashes[rel_path] = compute_file_sha256(full_path)
        
    metadata = {
        "parser_commit": "97a0656",
        "ingestion_file_hashes": file_hashes,
        "filings": [
            {"ticker": "AAPL", "fiscal_year": 2025, "accession": "0000320193-25-000079"},
            {"ticker": "AAPL", "fiscal_year": 2021, "accession": "0000320193-21-000105"},
            {"ticker": "AMZN", "fiscal_year": 2024, "accession": "0001018724-25-000004"},
        ],
    }
    
    metadata_path = fixtures_dir / "ci_fixture_metadata.json"
    with open(metadata_path, "w", encoding="utf-8") as f:  # noqa: ASYNC230
        json.dump(metadata, f, indent=2)
    print(f"Wrote metadata: {metadata_path} ({metadata_path.stat().st_size} bytes)")

    # 2. Query 453 chunks: AAPL FY25 (187), AAPL FY21 G16 chunk (1), AMZN FY24 (265)
    async with async_session_maker() as session:
        stmt = (
            select(
                Chunk.id,
                Chunk.sector,
                Chunk.company_ticker,
                Chunk.fiscal_year,
                Chunk.printed_page,
                Chunk.section,
                Chunk.kind,
                Chunk.header,
                Chunk.text,
                Chunk.metadata_,
                Chunk.embedding,
                Chunk.table_group,
            )
            .join(Filing, Filing.id == Chunk.filing_id)
            .where(
                ((Filing.company_ticker == "AAPL") & (Filing.fiscal_year == 2025))
                | ((Filing.company_ticker == "AMZN") & (Filing.fiscal_year == 2024))
                | (Chunk.id == "c_v1_9ca0cf6e64476682cf74bbc7")
            )
            .order_by(Chunk.company_ticker, Chunk.fiscal_year, Chunk.printed_page, Chunk.id)
        )
        res = await session.execute(stmt)
        rows = res.all()
        print(f"Retrieved {len(rows)} chunks from database.")
        assert len(rows) == 453, f"Expected exactly 453 chunks, got {len(rows)}"
        
        chunks_data = []
        vec_bytes = bytearray()
        
        for r in rows:
            cid, sector, ticker, fy, page, sec, kind, header, text, meta, emb, tg = r
            chunks_data.append({
                "id": cid,
                "sector": sector,
                "company_ticker": ticker,
                "fiscal_year": fy,
                "printed_page": page,
                "section": sec,
                "kind": kind,
                "table_group": tg,
                "header": header,
                "text": text,
                "metadata": meta,
            })
            if emb is not None:
                vec_bytes.extend(struct.pack(f"<{len(emb)}e", *emb))
                
        # Compress chunks metadata
        chunks_gz_path = fixtures_dir / "ci_chunks.json.gz"
        with gzip.open(chunks_gz_path, "wb") as f:
            f.write(json.dumps(chunks_data).encode("utf-8"))
        print(f"Wrote chunks: {chunks_gz_path} ({chunks_gz_path.stat().st_size:,} bytes)")
        
        # Compress embeddings
        emb_gz_path = fixtures_dir / "ci_embeddings.bin.gz"
        with gzip.open(emb_gz_path, "wb") as f:
            f.write(vec_bytes)
        print(f"Wrote embeddings: {emb_gz_path} ({emb_gz_path.stat().st_size:,} bytes)")
        
        # 3. Replay Fixture referencing chunks by chunk_ids directly from ci_chunks
        replay_items = [
            {
                "id": "G01",
                "label": "iPhone net sales",
                "question": "How did Apple's iPhone net sales change in fiscal 2025?",
                "answer": "Apple’s iPhone net sales increased to $209,586 million in fiscal 2025 from $201,183 million in fiscal 2024, a 4% increase. [P1]",
                "chunk_ids": [
                    "c_v1_2315280563476afbdee9ff47"
                ],
                "expected_verified": True,
            },
            {
                "id": "G03",
                "label": "AWS operating income",
                "question": "What was AWS operating income in 2024, and what was it in 2023?",
                "answer": "AWS operating income was $39,834 million in fiscal 2024 and $24,631 million in fiscal 2023 [P3].",
                "chunk_ids": [
                    "c_v1_6eb6fa3c9b3fa327737097ae"
                ],
                "expected_verified": True,
            },
            {
                "id": "G04",
                "label": "AWS net sales",
                "question": "What were AWS net sales in 2024?",
                "answer": "AWS net sales were $107,556 million in fiscal 2024, up from $90,757 million in fiscal 2023. [P2]",
                "chunk_ids": [
                    "c_v1_e47c8ef32dab7f0a939079d4"
                ],
                "expected_verified": True,
            },
            {
                "id": "G16",
                "label": "iPhone net sales FY21-FY25 growth",
                "question": "How did Apple's iPhone net sales change between fiscal 2021 and fiscal 2025?",
                "answer": "Apple’s iPhone net sales increased from $191,973 million in fiscal 2021 to $209,586 million in fiscal 2025, a rise of $17,613 million. [P5] [P1]",
                "chunk_ids": [
                    "c_v1_2315280563476afbdee9ff47",
                    "c_v1_9ca0cf6e64476682cf74bbc7"
                ],
                # Control 3: Fails because $17,613 is cross-chunk arithmetic.
                # Must be revisited when calculated-numbers rule is implemented in M3.
                "expected_verified": False,
                "unverified_expected": ["$17,613"],
                "comment": "Fails due to same-chunk rule; must be revisited when calculated-numbers rule is implemented (M3).",
            },
        ]
        
        replay_path = fixtures_dir / "ci_replay_fixture.json"
        with open(replay_path, "w", encoding="utf-8") as f:  # noqa: ASYNC230
            json.dump(replay_items, f, indent=2)
        print(f"Wrote replay fixture: {replay_path} ({replay_path.stat().st_size:,} bytes)")

if __name__ == "__main__":
    asyncio.run(export_fixtures())
