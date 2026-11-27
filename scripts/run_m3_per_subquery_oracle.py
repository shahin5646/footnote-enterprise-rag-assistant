"""M3 Step 1: Per-Sub-Query Oracle Diagnostic (DB only, $0.00 API spend).

Uses pre-computed frozen dev query vectors (ci_dev_query_vectors.bin.gz) and reads
only metadata + cosine distance from ready filings in the database (zero chunk text logged).
Compares:
1. Oracle v2 (single search over set of all gold accessions)
2. Per-Sub-Query Oracle (Primary): separate vector search per evidence slot filtered to ev["accession"]
3. Per-Sub-Query Oracle (Slot+AlsoAcceptable): separate vector search per evidence slot filtered to ev + also_acceptable accessions
"""

from __future__ import annotations

import asyncio
import gzip
import hashlib
import json
import struct
import sys
from pathlib import Path
from typing import Any

import yaml
from sqlalchemy import select

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT / "backend" / "src"))
sys.path.insert(0, str(REPO_ROOT / "backend"))

from app.db.engine import get_db
from app.db.models import Chunk, Filing
from evals.metrics import build_target_pairs, compute_recall_at_k, get_chunk_accession


class OracleChunkStub:
    """Lightweight chunk metadata stub containing zero passage text."""

    def __init__(self, cid: str, ticker: str, fy: int, page: int, acc: str, dist: float) -> None:
        self.id = cid
        self.company_ticker = ticker
        self.fiscal_year = fy
        self.printed_page = page
        self.metadata_ = {"accession": acc}
        self.distance = dist


def load_dataset_and_vectors() -> tuple[list[dict[str, Any]], set[str], dict[str, list[float]]]:
    with open(REPO_ROOT / "backend/evals/datasets/golden_v0.yaml", "r", encoding="utf-8") as f:
        gold = yaml.safe_load(f)

    dev_evaluable = [
        q
        for q in gold["questions"]
        if q.get("split") == "dev" and q.get("expected_behavior", "").startswith("answer")
    ]
    all_filings = set(gold.get("filings", {}).keys())

    fixtures_dir = REPO_ROOT / "backend/tests/fixtures"
    with open(fixtures_dir / "ci_dev_query_vectors.json", "r", encoding="utf-8") as f:
        meta = json.load(f)
    with gzip.open(fixtures_dir / "ci_dev_query_vectors.bin.gz", "rb") as f:
        raw_bytes = f.read()

    vectors: dict[str, list[float]] = {}
    floats_per_vec = 1536
    for i, item in enumerate(meta):
        offset = i * floats_per_vec * 2
        chunk_b = raw_bytes[offset : offset + floats_per_vec * 2]
        vectors[item["id"]] = list(struct.unpack(f"<{floats_per_vec}e", chunk_b))

    return dev_evaluable, all_filings, vectors


def first_gold_rank_for_slot(chunks: list[OracleChunkStub], ev: dict[str, Any]) -> int | None:
    target_ticker = ev.get("ticker", "").upper()
    target_pairs = build_target_pairs(ev)
    for rank, ch in enumerate(chunks, start=1):
        acc = get_chunk_accession(ch)
        if ch.company_ticker.upper() == target_ticker and acc and (acc, ch.printed_page) in target_pairs:
            return rank
    return None


def interleave_round_robin(slot_lists: list[list[OracleChunkStub]], limit: int = 20) -> list[OracleChunkStub]:
    merged: list[OracleChunkStub] = []
    seen_ids: set[str] = set()
    max_len = max((len(lst) for lst in slot_lists), default=0)
    for idx in range(max_len):
        for lst in slot_lists:
            if idx < len(lst):
                ch = lst[idx]
                if ch.id not in seen_ids:
                    seen_ids.add(ch.id)
                    merged.append(ch)
                    if len(merged) >= limit:
                        return merged
    return merged


async def query_scoped_chunks(
    session: Any,
    q_vec: list[float],
    accessions: set[str],
    limit: int = 20,
) -> list[OracleChunkStub]:
    stmt = (
        select(
            Chunk.id,
            Chunk.company_ticker,
            Chunk.fiscal_year,
            Chunk.printed_page,
            Filing.accession,
            Chunk.embedding.cosine_distance(q_vec).label("distance"),
        )
        .join(Filing, Filing.id == Chunk.filing_id)
        .where(Filing.status == "ready")
        .where(Filing.accession.in_(accessions))
        .order_by("distance")
        .limit(limit)
    )
    rows = (await session.execute(stmt)).all()
    return [OracleChunkStub(r[0], r[1], r[2], r[3], r[4], float(r[5])) for r in rows]


async def run_per_subquery_oracle() -> str:
    dev_questions, all_filings, vectors = load_dataset_and_vectors()
    lines: list[str] = []

    def out(s: str = "") -> None:
        lines.append(s)
        print(s)

    out("=" * 124)
    out("M3 STEP 1: PER-SUB-QUERY ORACLE DIAGNOSTIC (DB ONLY, FROZEN QUERY VECTORS, $0.00 SPEND)")
    out("=" * 124)
    out(
        f"{'ID':<5} | {'Slots':<5} | {'Oracle v2 (1/3/5)':<17} | {'SubQ Primary (1/3/5)':<20} | "
        f"{'SubQ +Alt (1/3/5)':<17} | {'Per-Slot Primary Gold Ranks'}"
    )
    out("-" * 124)

    v2_totals = {1: 0, 3: 0, 5: 0, 20: 0}
    sq_prim_totals = {1: 0, 3: 0, 5: 0, 20: 0}
    sq_alt_totals = {1: 0, 3: 0, 5: 0, 20: 0}

    multi_slot_details: list[str] = []

    async for session in get_db():
        for q in dev_questions:
            qid = q["id"]
            q_vec = vectors[qid]
            evidence = q["evidence"]

            # 1. Oracle v2: union of all gold accessions in one query
            all_gold_accs: set[str] = set()
            for ev in evidence:
                all_gold_accs.add(ev["accession"])
                for aa in ev.get("also_acceptable", []):
                    all_gold_accs.add(aa["accession"])

            v2_chunks = await query_scoped_chunks(session, q_vec, all_gold_accs, limit=20)
            _, v2_rec = compute_recall_at_k(v2_chunks, evidence, all_filings, k_values=(1, 3, 5, 20))
            assert v2_rec is not None

            # 2. Per-Sub-Query Primary & Slot+Alt
            prim_slot_lists: list[list[OracleChunkStub]] = []
            alt_slot_lists: list[list[OracleChunkStub]] = []
            slot_rank_strs: list[str] = []

            for slot_idx, ev in enumerate(evidence, start=1):
                prim_acc = {ev["accession"]}
                prim_chunks = await query_scoped_chunks(session, q_vec, prim_acc, limit=20)
                prim_slot_lists.append(prim_chunks)
                prim_rank = first_gold_rank_for_slot(prim_chunks, ev)

                alt_accs = {ev["accession"]}
                for aa in ev.get("also_acceptable", []):
                    alt_accs.add(aa["accession"])
                if alt_accs == prim_acc:
                    alt_chunks = prim_chunks
                else:
                    alt_chunks = await query_scoped_chunks(session, q_vec, alt_accs, limit=20)
                alt_slot_lists.append(alt_chunks)
                alt_rank = first_gold_rank_for_slot(alt_chunks, ev)

                slot_rank_strs.append(f"{ev['filing']}:@{prim_rank if prim_rank else '>20'}")

                if len(evidence) > 1:
                    top_p = (
                        f"{prim_chunks[0].company_ticker} FY{prim_chunks[0].fiscal_year} p.{prim_chunks[0].printed_page}"
                        if prim_chunks
                        else "NONE"
                    )
                    top_a = (
                        f"{alt_chunks[0].company_ticker} FY{alt_chunks[0].fiscal_year} p.{alt_chunks[0].printed_page}"
                        if alt_chunks
                        else "NONE"
                    )
                    multi_slot_details.append(
                        f"  {qid} Slot {slot_idx} ({ev['filing']}, gold p.{ev.get('primary_page')}): "
                        f"Primary rank={prim_rank if prim_rank else '>20'} (top1={top_p}) | "
                        f"Slot+Alt rank={alt_rank if alt_rank else '>20'} (top1={top_a})"
                    )

            merged_prim = interleave_round_robin(prim_slot_lists, limit=20)
            merged_alt = interleave_round_robin(alt_slot_lists, limit=20)

            _, sq_prim_rec = compute_recall_at_k(merged_prim, evidence, all_filings, k_values=(1, 3, 5, 20))
            _, sq_alt_rec = compute_recall_at_k(merged_alt, evidence, all_filings, k_values=(1, 3, 5, 20))
            assert sq_prim_rec is not None and sq_alt_rec is not None

            for k in (1, 3, 5, 20):
                v2_totals[k] += int(v2_rec[k] == 1.0)
                sq_prim_totals[k] += int(sq_prim_rec[k] == 1.0)
                sq_alt_totals[k] += int(sq_alt_rec[k] == 1.0)

            v2_str = f"{v2_rec[1]:.0f} / {v2_rec[3]:.0f} / {v2_rec[5]:.0f}"
            sqp_str = f"{sq_prim_rec[1]:.0f} / {sq_prim_rec[3]:.0f} / {sq_prim_rec[5]:.0f}"
            sqa_str = f"{sq_alt_rec[1]:.0f} / {sq_alt_rec[3]:.0f} / {sq_alt_rec[5]:.0f}"
            out(
                f"{qid:<5} | {len(evidence):<5} | {v2_str:<17} | {sqp_str:<20} | "
                f"{sqa_str:<17} | {', '.join(slot_rank_strs)}"
            )
        break

    n = len(dev_questions)
    out("-" * 124)
    out(f"SUMMARY (n={n} Evaluable Dev Questions, Strict Pair Matcher):")
    out(
        f"  Oracle v2 (Set of Gold Accessions):        "
        f"R@1={v2_totals[1]}/{n} ({v2_totals[1]/n*100:.1f}%) | "
        f"R@3={v2_totals[3]}/{n} ({v2_totals[3]/n*100:.1f}%) | "
        f"R@5={v2_totals[5]}/{n} ({v2_totals[5]/n*100:.1f}%) | "
        f"Pool@20={v2_totals[20]}/{n} ({v2_totals[20]/n*100:.1f}%)"
    )
    out(
        f"  Per-Sub-Query Oracle (Primary Accession):  "
        f"R@1={sq_prim_totals[1]}/{n} ({sq_prim_totals[1]/n*100:.1f}%) | "
        f"R@3={sq_prim_totals[3]}/{n} ({sq_prim_totals[3]/n*100:.1f}%) | "
        f"R@5={sq_prim_totals[5]}/{n} ({sq_prim_totals[5]/n*100:.1f}%) | "
        f"Pool@20={sq_prim_totals[20]}/{n} ({sq_prim_totals[20]/n*100:.1f}%)"
    )
    out(
        f"  Per-Sub-Query Oracle (Slot+AlsoAcceptable):"
        f"R@1={sq_alt_totals[1]}/{n} ({sq_alt_totals[1]/n*100:.1f}%) | "
        f"R@3={sq_alt_totals[3]}/{n} ({sq_alt_totals[3]/n*100:.1f}%) | "
        f"R@5={sq_alt_totals[5]}/{n} ({sq_alt_totals[5]/n*100:.1f}%) | "
        f"Pool@20={sq_alt_totals[20]}/{n} ({sq_alt_totals[20]/n*100:.1f}%)"
    )
    out()
    out("MULTI-FILING / MULTI-ENTITY SLOT BREAKDOWN (G16, G18, G19):")
    for detail in multi_slot_details:
        out(detail)
    out()
    out("NOTE: For 2-evidence questions (G16, G18, G19), R@1 requires >=2 distinct filings in 1 slot (always 0),")
    out("while R@3 and R@5 measure whether BOTH required evidence slots hit inside the merged top-3 / top-5.")
    return "\n".join(lines) + "\n"


if __name__ == "__main__":
    log_text = asyncio.run(run_per_subquery_oracle())
    out_path = REPO_ROOT / "docs/evidence/m3_per_subquery_oracle.log"
    out_path.write_text(log_text, encoding="utf-8")
    digest = hashlib.sha256(out_path.read_bytes()).hexdigest()
    print(f"\nSaved to {out_path} | sha256: {digest}")
