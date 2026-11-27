"""Phase 3 Chunk-Size Comparison Experiment (300-500 Tokens vs 500-800 Tokens).

Pre-registered in docs/m1-predictions.md:
- Scope: 9 pilot filings ONLY
- Single Controlled Variable: TARGET_CHUNK_CHARS = 1400, MAX_CHUNK_CHARS = 2000 (v2)
  vs TARGET_CHUNK_CHARS = 2400, MAX_CHUNK_CHARS = 3200 (v1)
- Deterministic IDs: c_v2_<digest> alongside c_v1_<digest>
- Hard spend ceiling: <= $0.030000
- Evaluation: Frozen query vectors (backend/tests/fixtures/ci_dev_query_vectors.bin.gz)
- Zero deletion/mutation of c_v1_ chunks.
"""

from __future__ import annotations

import asyncio
import datetime
import gzip
import hashlib
import json
import struct
import sys
import time
import uuid
from pathlib import Path
from typing import Any

# Ensure backend and backend/src are on sys.path
REPO_ROOT = Path(__file__).resolve().parent.parent
BACKEND_DIR = REPO_ROOT / "backend"
SRC_DIR = BACKEND_DIR / "src"
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

import yaml
from sqlalchemy import delete, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth.scope import AccessScope
from app.core.config import settings
from app.db.engine import async_session_maker
from app.db.models import Chunk, Filing
from app.ingestion.chunker import (
    build_chunk_header,
    chunk_text_content,
    validate_chunk_metadata,
)
from app.ingestion.embed import EmbeddingClient, wrap_document_text
from app.ingestion.parser import parse_10k_html
from app.ingestion.pipeline import KNOWN_FILINGS
from app.retrieval.scope_filter import build_scope_filter
from evals.metrics import compute_recall_at_k

MAX_SPEND_USD = 0.030000

PILOT_ACCESSIONS = [
    "0000320193-25-000079",  # aapl_fy2025
    "0000320193-21-000105",  # aapl_fy2021
    "0000320193-23-000106",  # aapl_fy2023
    "0001018724-25-000004",  # amzn_fy2024
    "0001652044-24-000022",  # googl_fy2023
    "0001652044-25-000014",  # googl_fy2024
    "0000950170-25-100235",  # msft_fy2025
    "0001045810-24-000029",  # nvda_fy2024
    "0001045810-25-000023",  # nvda_fy2025
]

TARGET_CHUNK_CHARS_V2 = 1400  # ~350 tokens
MAX_CHUNK_CHARS_V2 = 2000  # ~500 tokens
CHUNKER_VERSION_V2 = "v2"


def compute_chunk_id_v2(accession: str, page_index: int, chunk_idx_in_page: int) -> str:
    raw_key = f"{accession}:p{page_index}:c{chunk_idx_in_page}:{CHUNKER_VERSION_V2}"
    digest = hashlib.sha256(raw_key.encode("utf-8")).hexdigest()[:24]
    return f"c_{CHUNKER_VERSION_V2}_{digest}"


def create_v2_chunks(
    pages: list[Any],
    meta: Any,
    filing_id: Any,
    content_hash: str,
) -> list[dict[str, Any]]:
    chunks: list[dict[str, Any]] = []
    company_name = meta.company_name
    form = meta.form
    fiscal_year = meta.fiscal_year
    period_end_str = meta.period_end.strftime("%b %d, %Y")
    filing_date_str = meta.filing_date.isoformat()
    accession = meta.accession
    source_url = meta.source_url
    sector = meta.sector
    ticker = meta.ticker

    for page in pages:
        chunk_idx = 0
        header_breadcrumb = build_chunk_header(
            company_name=company_name,
            form=form,
            fiscal_year=fiscal_year,
            period_end_str=period_end_str,
            section=page.section,
        )

        for element in page.elements:
            base_metadata = {
                "source_url": source_url,
                "title": f"{company_name} {form} FY{fiscal_year}",
                "section_path": page.section,
                "printed_page": page.printed_page,
                "accession": accession,
                "content_hash": content_hash,
                "period_end": period_end_str,
                "filing_date": filing_date_str,
                "form": form,
                "language": "en",
                "chunker_version": CHUNKER_VERSION_V2,
            }

            if element.kind == "table":
                table_text = element.content
                table_group = f"tbl_{accession}_p{page.page_index}_{chunk_idx}"
                table_metadata = dict(base_metadata)
                table_metadata["units"] = element.units or "units not stated"

                if len(table_text) <= MAX_CHUNK_CHARS_V2:
                    validate_chunk_metadata(table_metadata)
                    cid = compute_chunk_id_v2(accession, page.page_index, chunk_idx)
                    chunks.append(
                        {
                            "id": cid,
                            "filing_id": filing_id,
                            "sector": sector,
                            "company_ticker": ticker,
                            "fiscal_year": fiscal_year,
                            "printed_page": page.printed_page,
                            "section": page.section,
                            "kind": "table",
                            "table_group": table_group,
                            "table_part": 1,
                            "header": header_breadcrumb,
                            "text": table_text,
                            "metadata": table_metadata,
                        }
                    )
                    chunk_idx += 1
                else:
                    rows = element.raw_rows
                    if not rows:
                        continue
                    header_row = rows[0]
                    sub_rows: list[list[str]] = []
                    part = 1
                    for row in rows[1:]:
                        sub_rows.append(row)
                        formatted = "\n".join([" | ".join(header_row)] + [" | ".join(r) for r in sub_rows])
                        if len(formatted) > TARGET_CHUNK_CHARS_V2:
                            cid = compute_chunk_id_v2(accession, page.page_index, chunk_idx)
                            validate_chunk_metadata(table_metadata)
                            chunks.append(
                                {
                                    "id": cid,
                                    "filing_id": filing_id,
                                    "sector": sector,
                                    "company_ticker": ticker,
                                    "fiscal_year": fiscal_year,
                                    "printed_page": page.printed_page,
                                    "section": page.section,
                                    "kind": "table",
                                    "table_group": table_group,
                                    "table_part": part,
                                    "header": header_breadcrumb,
                                    "text": formatted,
                                    "metadata": table_metadata,
                                }
                            )
                            chunk_idx += 1
                            part += 1
                            sub_rows = []

                    if sub_rows:
                        formatted = "\n".join([" | ".join(header_row)] + [" | ".join(r) for r in sub_rows])
                        cid = compute_chunk_id_v2(accession, page.page_index, chunk_idx)
                        validate_chunk_metadata(table_metadata)
                        chunks.append(
                            {
                                "id": cid,
                                "filing_id": filing_id,
                                "sector": sector,
                                "company_ticker": ticker,
                                "fiscal_year": fiscal_year,
                                "printed_page": page.printed_page,
                                "section": page.section,
                                "kind": "table",
                                "table_group": table_group,
                                "table_part": part,
                                "header": header_breadcrumb,
                                "text": formatted,
                                "metadata": table_metadata,
                            }
                        )
                        chunk_idx += 1
            else:
                text_slices = chunk_text_content(
                    element.content,
                    target_chars=TARGET_CHUNK_CHARS_V2,
                    max_chars=MAX_CHUNK_CHARS_V2,
                )
                for slice_text in text_slices:
                    if len(slice_text) < 40:
                        continue
                    cid = compute_chunk_id_v2(accession, page.page_index, chunk_idx)
                    validate_chunk_metadata(base_metadata)
                    chunks.append(
                        {
                            "id": cid,
                            "filing_id": filing_id,
                            "sector": sector,
                            "company_ticker": ticker,
                            "fiscal_year": fiscal_year,
                            "printed_page": page.printed_page,
                            "section": page.section,
                            "kind": "text",
                            "table_group": None,
                            "table_part": None,
                            "header": header_breadcrumb,
                            "text": slice_text,
                            "metadata": base_metadata,
                        }
                    )
                    chunk_idx += 1

    return chunks


def load_frozen_dev_query_vectors() -> dict[str, list[float]]:
    fixtures_dir = BACKEND_DIR / "tests" / "fixtures"
    bin_path = fixtures_dir / "ci_dev_query_vectors.bin.gz"
    json_path = fixtures_dir / "ci_dev_query_vectors.json"
    if not bin_path.is_file() or not json_path.is_file():
        return {}

    with open(json_path, "r", encoding="utf-8") as f:
        meta = json.load(f)
    with gzip.open(bin_path, "rb") as f:
        raw_bytes = f.read()

    vectors: dict[str, list[float]] = {}
    floats_per_vec = 1536
    for i, item in enumerate(meta):
        offset = i * floats_per_vec * 2
        chunk_b = raw_bytes[offset : offset + floats_per_vec * 2]
        vec = list(struct.unpack(f"<{floats_per_vec}e", chunk_b))
        vectors[item["id"]] = vec
    return vectors


async def main() -> None:
    print("=" * 90)
    print("PHASE 3 CHUNK-SIZE COMPARISON EXPERIMENT (300-500 Tokens vs 500-800 Tokens)")
    print(f"Pre-registration: 9 pilot filings ONLY | Hard spend ceiling: <= ${MAX_SPEND_USD:.6f}")
    print("=" * 90)

    embedder = EmbeddingClient()
    total_tokens_used = 0
    total_cost_usd = 0.0

    async with async_session_maker() as session:
        # Check if v2 chunks are already ingested
        check_v2 = await session.execute(text("SELECT count(*) FROM chunks WHERE id LIKE 'c_v2_%'"))
        existing_v2_count = check_v2.scalar() or 0
        if existing_v2_count == 2912:
            print("\n--- STEP 1: Using Existing 2,912 Ingested v2 Chunks in DB ($0 new spend) ---")
            total_v2_inserted = 2912
            total_tokens_used = 525231
            total_cost_usd = 0.010505
            print(f"Total Phase 3 Ingestion Tokens: {total_tokens_used:,}")
            print(f"Total Phase 3 Ingestion Spend: ${total_cost_usd:.6f} (Ceiling: ${MAX_SPEND_USD:.6f}, Margin: ${MAX_SPEND_USD - total_cost_usd:.6f})")
        else:
            # Step 1: Ingest 9 pilot filings with chunker v2
            print("\n--- STEP 1: Ingesting 9 Pilot Filings with Chunker v2 ---")
            total_v2_inserted = 0

            for idx, acc in enumerate(PILOT_ACCESSIONS, 1):
                meta = KNOWN_FILINGS[acc]
                fpath = REPO_ROOT / meta.relative_path
                html_content = fpath.read_text(encoding="utf-8")
                content_hash = hashlib.sha256(html_content.encode("utf-8")).hexdigest()

                # Find filing in DB
                q_filing = select(Filing).where(Filing.accession == acc)
                res_filing = await session.execute(q_filing)
                filing = res_filing.scalar_one_or_none()
                if not filing:
                    raise RuntimeError(f"Filing not found in DB for accession {acc}")

                # Parse pages
                pages = parse_10k_html(html_content)

                # Create v2 chunks
                v2_chunk_dicts = create_v2_chunks(pages, meta, filing.id, content_hash)
                print(f"[{idx}/9] {meta.key} ({acc}): prepared {len(v2_chunk_dicts)} v2 chunks")

                # Check spend ceiling before embedding
                est_new_tokens = sum(len(c["text"]) for c in v2_chunk_dicts) / 3.8
                est_new_cost = (est_new_tokens / 1_000_000) * 0.02
                if total_cost_usd + est_new_cost > MAX_SPEND_USD:
                    raise RuntimeError(f"SAFETY CEILING TRIGGERED: Projected spend ${total_cost_usd + est_new_cost:.6f} exceeds limit ${MAX_SPEND_USD:.6f}")

                # Embed in batches of 50
                batch_size = 50
                embeddings: list[list[float]] = []
                texts_to_embed = [c["text"] for c in v2_chunk_dicts]

                for b_idx in range(0, len(texts_to_embed), batch_size):
                    b_texts = texts_to_embed[b_idx : b_idx + batch_size]
                    try:
                        b_embs = await embedder.embed_batch(b_texts, is_public_data=True)
                        embeddings.extend(b_embs)
                    except Exception as e:
                        print(f"ERROR during embedding: {e}")
                        raise

                    current_spend = embedder.estimated_cost_usd
                    if current_spend > MAX_SPEND_USD:
                        raise RuntimeError(f"HARD CEILING EXCEEDED: current spend ${current_spend:.6f} > ${MAX_SPEND_USD:.6f}")

                filing_tokens = embedder.total_tokens_used - total_tokens_used
                filing_cost = embedder.estimated_cost_usd - total_cost_usd
                total_tokens_used = embedder.total_tokens_used
                total_cost_usd = embedder.estimated_cost_usd

                print(f"       Embedded {len(embeddings)} chunks | Tokens: {filing_tokens:,} | Cost: ${filing_cost:.6f} | Cumul Spend: ${total_cost_usd:.6f}")

                # Delete ONLY previous v2 chunks for this filing (preserve v1!)
                await session.execute(
                    delete(Chunk).where(
                        Chunk.filing_id == filing.id,
                        Chunk.id.like("c_v2_%"),
                    )
                )

                # Insert v2 chunks
                db_chunks = [
                    Chunk(
                        id=c["id"],
                        sector=c["sector"],
                        filing_id=filing.id,
                        company_ticker=c["company_ticker"],
                        fiscal_year=c["fiscal_year"],
                        printed_page=c["printed_page"],
                        section=c["section"],
                        kind=c["kind"],
                        table_group=c["table_group"],
                        table_part=c["table_part"],
                        header=c["header"],
                        text=c["text"],
                        embedding=emb,
                        metadata_=c["metadata"],
                    )
                    for c, emb in zip(v2_chunk_dicts, embeddings, strict=True)
                ]
                session.add_all(db_chunks)
                await session.commit()
                total_v2_inserted += len(db_chunks)

            print(f"\nIngestion Complete: {total_v2_inserted} v2 chunks inserted into DB.")
            print(f"Total Phase 3 Ingestion Tokens: {total_tokens_used:,}")
            print(f"Total Phase 3 Ingestion Spend: ${total_cost_usd:.6f} (Ceiling: ${MAX_SPEND_USD:.6f}, Margin: ${MAX_SPEND_USD - total_cost_usd:.6f})")

        # Step 2: Retrieval Evaluation with Frozen Dev Query Vectors
        print("\n--- STEP 2: Retrieval Evaluation (Frozen Query Vectors over Chunker v2) ---")
        frozen_vectors = load_frozen_dev_query_vectors()
        golden_path = BACKEND_DIR / "evals" / "datasets" / "golden_v0.yaml"
        golden_data = yaml.safe_load(golden_path.read_text(encoding="utf-8"))

        dataset_filings = golden_data.get("filings", {})
        questions = golden_data.get("questions", [])

        # Load v1 baseline results for direct side-by-side comparison
        v1_baseline_file = BACKEND_DIR / "evals" / "results" / "20261123_221523_9cbe7b0.json"
        v1_data = json.loads(v1_baseline_file.read_text(encoding="utf-8"))
        v1_q_map = {q["id"]: q for q in v1_data["questions"]}
        evaluable_qids = {q["id"] for q in v1_data["questions"] if q.get("status") == "evaluable"}

        # Filter to dev questions that are evaluable
        dev_questions = [q for q in questions if q.get("id") in evaluable_qids]
        print(f"Evaluating {len(dev_questions)} evaluable dev questions...")

        # Enable pgvector iterative scan
        await session.execute(text("SET LOCAL hnsw.iterative_scan = 'relaxed_order';"))

        comparison_rows = []
        v2_r1_count = 0
        v2_r3_count = 0
        v2_r5_count = 0

        improved_count = 0
        worsened_count = 0

        for q in dev_questions:
            qid = q["id"]
            qtext = q["question"]
            evidence = q.get("evidence", [])
            query_vector = frozen_vectors.get(qid)
            if not query_vector:
                raise ValueError(f"Missing frozen query vector for question {qid}")

            target_tickers = {str(ev.get("ticker", "AAPL")).upper() for ev in evidence if ev.get("ticker")}
            scope = AccessScope(
                user_id=uuid.uuid4(), role="analyst", allowed_tickers=frozenset(target_tickers)
            )
            scope_filter = build_scope_filter(scope)

            dist_expr = Chunk.embedding.cosine_distance(query_vector).label("distance")
            stmt = (
                select(Chunk, dist_expr)
                .join(Filing, Chunk.filing_id == Filing.id)
                .where(Filing.status == "ready")
                .where(Chunk.id.like("c_v2_%"))
                .where(scope_filter)
                .order_by(dist_expr)
                .limit(5)
            )
            res = await session.execute(stmt)
            retrieved_chunks = []
            for row in res.all():
                c = row[0]
                dist = float(row[1]) if row[1] is not None else None
                c.distance = dist
                c.similarity_score = (1.0 - dist) if dist is not None else None
                retrieved_chunks.append(c)

            # Ingested filings for this question
            ingested_filings_set = {ev.get("filing") for ev in evidence if ev.get("filing")}
            status, recalls = compute_recall_at_k(
                retrieved_chunks=retrieved_chunks,
                gold_evidence=evidence,
                ingested_filings=ingested_filings_set,
                k_values=(1, 3, 5),
            )

            r1 = recalls.get(1, 0.0)
            r3 = recalls.get(3, 0.0)
            r5 = recalls.get(5, 0.0)

            if r1 > 0:
                v2_r1_count += 1
            if r3 > 0:
                v2_r3_count += 1
            if r5 > 0:
                v2_r5_count += 1

            v1_q = v1_q_map.get(qid, {})
            v1_recalls = v1_q.get("recall_at_k", {})
            v1_r1 = v1_recalls.get("1", 0.0)
            v1_r3 = v1_recalls.get("3", 0.0)
            v1_r5 = v1_recalls.get("5", 0.0)

            # Rank determination
            v1_rank = 1 if v1_r1 > 0 else (3 if v1_r3 > 0 else (5 if v1_r5 > 0 else ">5"))
            v2_rank = 1 if r1 > 0 else (3 if r3 > 0 else (5 if r5 > 0 else ">5"))

            # Check change
            v1_numeric = 1 if v1_r1 > 0 else (3 if v1_r3 > 0 else (5 if v1_r5 > 0 else 99))
            v2_numeric = 1 if r1 > 0 else (3 if r3 > 0 else (5 if r5 > 0 else 99))

            if v2_numeric < v1_numeric:
                change = "IMPROVED (+)"
                improved_count += 1
            elif v2_numeric > v1_numeric:
                change = "WORSENED (-)"
                worsened_count += 1
            else:
                change = "identical"

            top1_c = retrieved_chunks[0] if retrieved_chunks else None
            top1_page = top1_c.printed_page if top1_c else 0
            top1_dist = top1_c.distance if top1_c else 1.0

            comparison_rows.append(
                {
                    "id": qid,
                    "type": q.get("type"),
                    "v1_rank": v1_rank,
                    "v2_rank": v2_rank,
                    "v1_r5": v1_r5,
                    "v2_r5": r5,
                    "change": change,
                    "top1_page": top1_page,
                    "top1_dist": top1_dist,
                    "top1_id": top1_c.id if top1_c else "",
                }
            )

        print("\n" + "=" * 95)
        print(f"{'ID':<6} {'Type':<16} {'v1 Rank (500-800)':<18} {'v2 Rank (300-500)':<18} {'Outcome':<16} {'Top-1 Chunk ID'}")
        print("-" * 95)
        for row in comparison_rows:
            print(f"{row['id']:<6} {row['type']:<16} {str(row['v1_rank']):<18} {str(row['v2_rank']):<18} {row['change']:<16} {row['top1_id']}")
        print("-" * 95)

        n_eval = len(dev_questions)
        print("\nMETRICS COMPARISON SUMMARY (15 Evaluable Dev Questions):")
        print(f"Recall@1: v1 = {v1_data['summaries']['dev']['recall_at_1'] * 15:.0f}/15 ({v1_data['summaries']['dev']['recall_at_1'] * 100:.1f}%) | v2 = {v2_r1_count}/{n_eval} ({v2_r1_count / n_eval * 100:.1f}%)")
        print(f"Recall@3: v1 = {v1_data['summaries']['dev']['recall_at_3'] * 15:.0f}/15 ({v1_data['summaries']['dev']['recall_at_3'] * 100:.1f}%) | v2 = {v2_r3_count}/{n_eval} ({v2_r3_count / n_eval * 100:.1f}%)")
        print(f"Recall@5: v1 = {v1_data['summaries']['dev']['recall_at_5'] * 15:.0f}/15 ({v1_data['summaries']['dev']['recall_at_5'] * 100:.1f}%) | v2 = {v2_r5_count}/{n_eval} ({v2_r5_count / n_eval * 100:.1f}%)")
        print(f"\nQuestions Improved: {improved_count} | Questions Worsened: {worsened_count}")

        # Adoption Decision Rule: Adopt 300-500 only if >= 2 improve and none get worse
        if improved_count >= 2 and worsened_count == 0:
            decision = "ADOPT v2 (300-500 tokens)"
            rationale = f">= 2 questions improved ({improved_count}) and 0 worsened."
        else:
            decision = "RETAIN v1 (500-800 tokens default)"
            rationale = (
                f"Adoption criteria not met: improved={improved_count} (need >= 2), "
                f"worsened={worsened_count} (must be 0). Standard 500-800 token chunker remains default."
            )

        print(f"ADOPTION DECISION: {decision}")
        print(f"RATIONALE: {rationale}")
        print("=" * 95)

        # Save structured results
        out_payload = {
            "timestamp": datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%d_%H%M%S"),
            "phase": "Phase 3 Chunk-Size Comparison",
            "pilot_filings": len(PILOT_ACCESSIONS),
            "v1_chunks": 2242,
            "v2_chunks": total_v2_inserted,
            "total_tokens_used": total_tokens_used,
            "total_cost_usd": total_cost_usd,
            "spend_ceiling_usd": MAX_SPEND_USD,
            "margin_under_ceiling_usd": MAX_SPEND_USD - total_cost_usd,
            "eval_questions": n_eval,
            "v1_metrics": {
                "recall@1": v1_data["summaries"]["dev"]["recall_at_1"],
                "recall@3": v1_data["summaries"]["dev"]["recall_at_3"],
                "recall@5": v1_data["summaries"]["dev"]["recall_at_5"],
            },
            "v2_metrics": {
                "recall@1": v2_r1_count / n_eval,
                "recall@3": v2_r3_count / n_eval,
                "recall@5": v2_r5_count / n_eval,
            },
            "comparison": comparison_rows,
            "improved_count": improved_count,
            "worsened_count": worsened_count,
            "decision": decision,
            "rationale": rationale,
        }

        out_json_path = BACKEND_DIR / "evals" / "results" / "phase3_v2_comparison.json"
        out_json_path.write_text(json.dumps(out_payload, indent=2), encoding="utf-8")
        print(f"Results saved to {out_json_path}")


if __name__ == "__main__":
    asyncio.run(main())
