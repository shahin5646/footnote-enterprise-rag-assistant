"""Export frozen query embeddings for hermetic Tier 1 Recall CI tests.

Generates pre-computed vectors for 3 golden queries:
- G01: "How did Apple's iPhone net sales change in fiscal 2025?"
- G03: "What was AWS operating income in 2024, and what was it in 2023?"
- G04: "What were AWS net sales in 2024?"

Cost Calculation:
- Model: text-embedding-3-small (1536 dims)
- Price: $0.02 / 1,000,000 tokens
- Total tokens: ~45-51 tokens across 3 queries
- Total spend: $0.000001 (0.0001 cents)

SAFETY GUARD:
Do NOT execute this script until the project owner explicitly confirms gateway top-up in chat.
"""

import asyncio
import gzip
import json
import struct
import sys
from pathlib import Path

# Add backend/src to path
repo_root = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(repo_root / "backend" / "src"))

from app.ingestion.embed import EmbeddingClient

TARGET_QUERIES = [
    {
        "id": "G01",
        "ticker": "AAPL",
        "query": "How did Apple's iPhone net sales change in fiscal 2025?",
        "gold_chunk_id": "c_v1_2315280563476afbdee9ff47",
        "approx_tokens": 15,
    },
    {
        "id": "G03",
        "ticker": "AMZN",
        "query": "What was AWS operating income in 2024, and what was it in 2023?",
        "gold_chunk_id": "c_v1_6eb6fa3c9b3fa327737097ae",
        "approx_tokens": 19,
    },
    {
        "id": "G04",
        "ticker": "AMZN",
        "query": "What were AWS net sales in 2024?",
        "gold_chunk_id": "c_v1_e47c8ef32dab7f0a939079d4",
        "approx_tokens": 11,
    },
]

PRICE_PER_MILLION_TOKENS = 0.02


async def export_query_vectors():
    # Strict safety check
    if "--confirm-top-up" not in sys.argv:
        total_tokens = sum(q["approx_tokens"] for q in TARGET_QUERIES)
        est_cost = (total_tokens / 1_000_000.0) * PRICE_PER_MILLION_TOKENS
        print("=" * 60)
        print("SAFETY GUARD ACTIVE: Gateway top-up not confirmed by owner.")
        print("This script will NOT make live API calls until approved.")
        print(f"Target queries to embed: {len(TARGET_QUERIES)}")
        print(f"Total tokens: ~{total_tokens} tokens")
        print(f"Estimated API Spend: ${est_cost:.6f} (~$0.000001)")
        print("Run with '--confirm-top-up' only after owner confirmation in chat.")
        print("=" * 60)
        return

    fixtures_dir = repo_root / "backend" / "tests" / "fixtures"
    fixtures_dir.mkdir(parents=True, exist_ok=True)

    client = EmbeddingClient()
    vectors_bytes = bytearray()
    metadata = []

    print(f"Generating query embeddings for {len(TARGET_QUERIES)} queries...")
    try:
        for item in TARGET_QUERIES:
            # EmbeddingClient.embed_query enforces assert_egress_allowed
            vec = await client.embed_query(item["query"], is_public_data=True)
            assert len(vec) == 1536, f"Expected 1536 dims, got {len(vec)}"
            
            # Pack as float16 via Python stdlib struct ('e' format)
            packed = struct.pack(f"<{len(vec)}e", *vec)
            vectors_bytes.extend(packed)
            
            metadata.append({
                "id": item["id"],
                "ticker": item["ticker"],
                "query": item["query"],
                "gold_chunk_id": item["gold_chunk_id"],
                "dimensions": len(vec),
            })
            print(f"  [OK] {item['id']}: '{item['query']}'")
    except Exception as exc:  # noqa: BLE001
        import re
        match = re.search(r"failed \((\d+)\)", str(exc))
        status_str = match.group(1) if match else "UNKNOWN"
        print(f"API CALL FAILED: HTTP Status {status_str}")
        sys.exit(1)

    # Save gzipped float16 binary array
    vec_path = fixtures_dir / "ci_query_vectors.bin.gz"
    with gzip.open(vec_path, "wb") as f:
        f.write(vectors_bytes)

    # Save metadata JSON
    meta_path = fixtures_dir / "ci_query_vectors.json"
    with open(meta_path, "w", encoding="utf-8") as f:  # noqa: ASYNC230
        json.dump(metadata, f, indent=2)

    total_tokens = client.total_tokens_used
    actual_cost = (total_tokens / 1_000_000.0) * PRICE_PER_MILLION_TOKENS
    print(f"Successfully saved query vectors to: {vec_path} ({vec_path.stat().st_size:,} bytes)")
    print(f"Metadata saved to: {meta_path}")
    print(f"Exact Tokens Used: {total_tokens}")
    print(f"Exact Reported Spend: ${actual_cost:.8f}")


if __name__ == "__main__":
    asyncio.run(export_query_vectors())
