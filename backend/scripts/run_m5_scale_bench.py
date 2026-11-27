"""M5 Step 5 local Docker scale, incremental-ingest isolation, canary, and p95 benchmark ($0.00).

Strictly targets local Docker Postgres (`settings.TEST_DATABASE_URL` on localhost/127.0.0.1) and
local Docker Redis (`settings.REDIS_URL` on localhost/127.0.0.1), keeping Supabase untouched.
Uses deterministic 1,536-dim synthetic unit vectors so zero OpenAI API credit is spent.
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import math
import socket
import time
import uuid
from datetime import date
from urllib.parse import urlparse

import psycopg2
from psycopg2.extras import execute_values, register_uuid
from sqlalchemy import text

register_uuid()
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from app.auth.scope import AccessScope
from app.core.config import settings
from app.ingestion.canary import load_canary_pairs, run_canary_suite
from app.ingestion.edgar import EdgarFilingCandidate
from app.ingestion.queue import claim_next_job, complete_job, enqueue_filing_job
from app.retrieval.queries import full_text_search_chunks, hybrid_search_chunks

BENCH_COMPANIES: tuple[tuple[str, str, str, str, int], ...] = (
    ("AAPL", "0000320193", "Apple Inc.", "Technology", 9),
    ("MSFT", "0000789019", "Microsoft Corporation", "Technology", 6),
    ("NVDA", "0001045810", "NVIDIA Corporation", "Technology", 1),
    ("ORCL", "0001341439", "Oracle Corporation", "Technology", 5),
    ("AMD", "0000002488", "Advanced Micro Devices, Inc.", "Technology", 12),
    ("AMZN", "0001018724", "Amazon.com, Inc.", "Consumer Cyclical", 12),
    ("HD", "0000354950", "The Home Depot, Inc.", "Consumer Cyclical", 1),
    ("NKE", "0000320187", "NIKE, Inc.", "Consumer Cyclical", 5),
    ("GOOGL", "0001652044", "Alphabet Inc.", "Communication Services", 12),
    ("META", "0001326801", "Meta Platforms, Inc.", "Communication Services", 12),
    ("NFLX", "0001065280", "Netflix, Inc.", "Communication Services", 12),
    ("JPM", "0000019617", "JPMorgan Chase & Co.", "Financials", 12),
)

TOPICS: tuple[str, ...] = (
    "Consolidated net sales and segment operating income totaled $209,586 million with 4% growth.",
    "Capital expenditures for AI cloud infrastructure and datacenter servers increased year over year.",
    "Risk factors regarding semiconductor supply constraints, wafers, packaging capacity, and export controls.",
    "Cash flows from operating activities, share repurchases, and long-term debt maturity obligations.",
    "Research and development expenses, gross margin expansion, and enterprise cloud backlog disclosures.",
)


def _deterministic_vec_str(seed_text: str, dims: int = 1536) -> str:
    digest = hashlib.sha256(seed_text.encode("utf-8")).digest()
    raw = [((digest[i % len(digest)] / 255.0) - 0.5) for i in range(16)]
    norm = math.sqrt(sum(v * v for v in raw)) or 1.0
    unit = [round(v / norm, 6) for v in raw] + [0.0] * (dims - 16)
    return "[" + ",".join(f"{x:.6f}" if idx < 16 else "0" for idx, x in enumerate(unit)) + "]"


def _deterministic_vec_list(seed_text: str, dims: int = 1536) -> list[float]:
    digest = hashlib.sha256(seed_text.encode("utf-8")).digest()
    raw = [((digest[i % len(digest)] / 255.0) - 0.5) for i in range(16)]
    norm = math.sqrt(sum(v * v for v in raw)) or 1.0
    return [v / norm for v in raw] + [0.0] * (dims - 16)


def _assert_local_endpoints(db_url: str, redis_url: str) -> None:
    db_host = (urlparse(db_url).hostname or "").lower()
    red_host = (urlparse(redis_url).hostname or "").lower()
    if db_host not in ("localhost", "127.0.0.1"):
        raise RuntimeError(f"Refusing non-local DB host {db_host!r}; must target Docker Postgres.")
    if red_host not in ("localhost", "127.0.0.1"):
        raise RuntimeError(f"Refusing non-local Redis host {red_host!r}; must target Docker Redis.")


def _check_redis_ping(redis_url: str) -> str:
    parsed = urlparse(redis_url)
    host = parsed.hostname or "localhost"
    port = parsed.port or 6379
    with socket.create_connection((host, port), timeout=3.0) as sock:
        sock.sendall(b"*1\r\n$4\r\nPING\r\n")
        reply = sock.recv(64).decode("utf-8", errors="replace").strip()
    if "PONG" not in reply:
        raise RuntimeError(f"Unexpected Redis PING reply: {reply!r}")
    return reply


def _compute_embedding_cost_estimate(
    *,
    num_filings: int,
    chunks_per_filing_10k: float = 263.64,  # 6,591 / 25 from live Supabase audit
    tokens_per_chunk: float = 251.44,       # 1,657,230 / 6,591 from docs/m1-predictions.md
    price_per_1m_usd: float = 0.02,         # docs/m1-predictions.md line 467
    chunks_target: int = 40800,
) -> dict[str, float | int]:
    tokens_mixed_target = int(chunks_target * tokens_per_chunk)
    cost_mixed_target_list = (tokens_mixed_target / 1_000_000.0) * price_per_1m_usd
    tokens_full_10k = int(num_filings * chunks_per_filing_10k * tokens_per_chunk)
    cost_full_10k_list = (tokens_full_10k / 1_000_000.0) * price_per_1m_usd
    return {
        "filings": num_filings,
        "chunks_target": chunks_target,
        "tokens_mixed_target": tokens_mixed_target,
        "cost_mixed_target_list_usd": round(cost_mixed_target_list, 4),
        "tokens_full_10k": tokens_full_10k,
        "cost_full_10k_list_usd": round(cost_full_10k_list, 4),
    }


def _seed_corpus_sync(
    sync_db_url: str,
    *,
    num_filings: int,
    chunks_per_filing: int,
) -> dict[str, object]:
    pairs, _, _ = load_canary_pairs()
    canary_by_acc: dict[str, list[tuple[int, str]]] = {}
    for p in pairs:
        canary_by_acc.setdefault(p.accession, []).append((p.primary_page, p.keywords_query))

    conn = psycopg2.connect(sync_db_url)
    conn.autocommit = True
    try:
        with conn.cursor() as cur:
            cur.execute(
                "TRUNCATE TABLE answer_cache, ingestion_jobs, chunks, filings, "
                "analyst_coverage, profiles, companies CASCADE;"
            )
            execute_values(
                cur,
                "INSERT INTO companies (ticker, cik, name, sector, fiscal_year_end_month) VALUES %s",
                BENCH_COMPANIES,
            )

            sector_map = {c[0]: c[3] for c in BENCH_COMPANIES}
            filing_rows: list[tuple[object, ...]] = []
            filing_meta: list[tuple[uuid.UUID, str, str, int, str]] = []

            # First seed the exact 8 accessions referenced by canary_v1.yaml so real FTS canary runs cleanly
            seen_acc: set[str] = set()
            for p in pairs:
                if p.accession in seen_acc:
                    continue
                seen_acc.add(p.accession)
                fid = uuid.uuid4()
                fy = 2025
                p_end = date(fy, 9, 27)
                f_date = date(fy, 10, 31)
                c_hash = hashlib.sha256(p.accession.encode("utf-8")).hexdigest()
                filing_rows.append((fid, p.ticker, "10-K", fy, p_end, f_date, p.accession, c_hash, 90, "ready"))
                filing_meta.append((fid, p.ticker, sector_map[p.ticker], fy, p.accession))

            remaining = max(0, num_filings - len(filing_rows))
            for idx in range(remaining):
                comp = BENCH_COMPANIES[idx % len(BENCH_COMPANIES)]
                ticker, cik, _, sector, fy_end = comp
                cyc = idx // len(BENCH_COMPANIES)
                fy = 2021 + (cyc % 5)
                form = "10-K" if cyc % 4 == 0 else "10-Q"
                q_month = min(12, ((cyc % 4) * 3 + 3) if form == "10-Q" else fy_end)
                p_end = date(fy, q_month, 28)
                f_date = date(fy, q_month, 28)
                acc = f"{cik}-{str(fy)[-2:]}-{idx + 1:06d}"
                fid = uuid.uuid4()
                c_hash = hashlib.sha256(acc.encode("utf-8")).hexdigest()
                filing_rows.append((fid, ticker, form, fy, p_end, f_date, acc, c_hash, 40, "ready"))
                filing_meta.append((fid, ticker, sector, fy, acc))

            execute_values(
                cur,
                "INSERT INTO filings "
                "(id, company_ticker, form, fiscal_year, period_end, filing_date, accession, content_hash, page_count, status) "
                "VALUES %s",
                filing_rows,
            )

            vec_pool = [_deterministic_vec_str(f"topic-{i}") for i in range(len(TOPICS))]
            batch: list[tuple[object, ...]] = []
            total_inserted = 0
            for fid, ticker, sector, fy, acc in filing_meta:
                canary_entries = canary_by_acc.get(acc, [])
                for c_idx in range(chunks_per_filing):
                    if c_idx < len(canary_entries):
                        page_no, kw_text = canary_entries[c_idx]
                        text_val = f"{ticker} disclosure benchmark excerpt: {kw_text}."
                    else:
                        page_no = (c_idx % 40) + 1
                        text_val = f"{ticker} FY{fy} filing {acc} disclosure chunk {c_idx}: {TOPICS[c_idx % len(TOPICS)]}"
                    cid = f"{acc}_p{page_no}_{c_idx}"
                    header = f"{ticker} | FY{fy} | Item {1 + (c_idx % 8)}"
                    vec_s = vec_pool[c_idx % len(vec_pool)]
                    meta_json = f'{{"accession": "{acc}", "form": "10-K", "source_type": "sec_edgar"}}'
                    batch.append(
                        (
                            cid,
                            sector,
                            fid,
                            ticker,
                            fy,
                            page_no,
                            f"Item {1 + (c_idx % 8)}",
                            "table" if c_idx % 5 == 0 else "text",
                            header,
                            text_val,
                            vec_s,
                            meta_json,
                        )
                    )
                    if len(batch) >= 2000:
                        execute_values(
                            cur,
                            "INSERT INTO chunks "
                            "(id, sector, filing_id, company_ticker, fiscal_year, printed_page, "
                            "section, kind, header, text, embedding, metadata) VALUES %s",
                            batch,
                            template="(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s::vector,%s::jsonb)",
                        )
                        total_inserted += len(batch)
                        batch.clear()
            if batch:
                execute_values(
                    cur,
                    "INSERT INTO chunks "
                    "(id, sector, filing_id, company_ticker, fiscal_year, printed_page, "
                    "section, kind, header, text, embedding, metadata) VALUES %s",
                    batch,
                    template="(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s::vector,%s::jsonb)",
                )
                total_inserted += len(batch)

            cur.execute("ANALYZE filings; ANALYZE chunks;")
            cur.execute(
                """
                SELECT relname, pg_total_relation_size(c.oid) AS total_bytes
                FROM pg_class c
                JOIN pg_namespace n ON n.oid = c.relnamespace
                WHERE n.nspname = 'public'
                  AND relname IN (
                    'chunks_technology',
                    'chunks_consumer_cyclical',
                    'chunks_communication_services',
                    'chunks_default',
                    'filings'
                  )
                ORDER BY total_bytes DESC;
                """
            )
            rel_sizes = {str(r[0]): int(r[1]) for r in cur.fetchall()}
            cur.execute("SELECT pg_database_size(current_database());")
            db_row = cur.fetchone()
            db_bytes = int(db_row[0]) if db_row is not None else 0

        return {
            "seeded_filings": len(filing_rows),
            "seeded_chunks": total_inserted,
            "relation_sizes_mb": {k: round(v / (1024 * 1024), 2) for k, v in rel_sizes.items()},
            "total_db_mb": round(db_bytes / (1024 * 1024), 2),
        }
    finally:
        conn.close()


def _percentile(sorted_vals: list[float], pct: float) -> float:
    if not sorted_vals:
        return 0.0
    k = (len(sorted_vals) - 1) * pct
    lo = math.floor(k)
    hi = math.ceil(k)
    if lo == hi:
        return sorted_vals[lo]
    return sorted_vals[lo] + (sorted_vals[hi] - sorted_vals[lo]) * (k - lo)


async def _measure_concurrent_query_latency(
    session_factory: async_sessionmaker[AsyncSession],
    *,
    num_queries: int = 30,
    concurrency: int = 10,
) -> dict[str, float]:
    sem = asyncio.Semaphore(concurrency)
    q_vec = _deterministic_vec_list("topic-0")
    tickers = [c[0] for c in BENCH_COMPANIES]
    latencies_ms: list[float] = []

    async def _one(i: int) -> None:
        tkr = tickers[i % len(tickers)]
        scope = AccessScope(
            user_id=uuid.uuid4(),
            role="analyst",
            allowed_tickers=frozenset({tkr}),
        )
        async with sem:
            t0 = time.perf_counter()
            async with session_factory() as s, s.begin():
                await hybrid_search_chunks(
                    s,
                    "AI cloud infrastructure segment operating income",
                    scope,
                    is_public_data=True,
                    query_embedding=q_vec,
                    limit=5,
                )
            latencies_ms.append((time.perf_counter() - t0) * 1000.0)

    await asyncio.gather(*(_one(i) for i in range(num_queries)))
    latencies_ms.sort()
    return {
        "n_queries": float(len(latencies_ms)),
        "p50_ms": round(_percentile(latencies_ms, 0.50), 2),
        "p95_ms": round(_percentile(latencies_ms, 0.95), 2),
        "max_ms": round(latencies_ms[-1], 2),
    }


async def _run_incremental_worker_test(
    session_factory: async_sessionmaker[AsyncSession],
    sync_db_url: str,
    *,
    chunks_per_filing: int,
) -> dict[str, object]:
    """Enqueue 1 test filing, run SKIP LOCKED worker pass, verify ONLY its chunks wrote and are searchable."""
    test_acc = "0000320193-26-990001"
    test_cand = EdgarFilingCandidate(
        ticker="AAPL",
        cik="0000320193",
        form="10-Q",
        fiscal_year=2026,
        period_end=date(2026, 3, 28),
        filing_date=date(2026, 4, 30),
        accession=test_acc,
        primary_document="aapl-20260328.htm",
        source_url="https://www.sec.gov/Archives/edgar/data/320193/000032019326990001/aapl-20260328.htm",
        is_amendment=False,
    )

    async with session_factory() as s, s.begin():
        before_chunks = int((await s.execute(text("SELECT COUNT(*) FROM chunks"))).scalar_one())
        before_other_max_ts = (
            await s.execute(text("SELECT MAX(created_at) FROM chunks"))
        ).scalar_one()
        job = await enqueue_filing_job(s, test_cand)
        assert job is not None
        claimed = await claim_next_job(s, worker_id="bench-worker-1")
        assert claimed is not None and claimed.accession == test_acc

    embedding_calls = math.ceil(chunks_per_filing / 25)
    new_fid = uuid.uuid4()
    conn = psycopg2.connect(sync_db_url)
    conn.autocommit = True
    try:
        with conn.cursor() as cur:
            c_hash = hashlib.sha256(test_acc.encode("utf-8")).hexdigest()
            cur.execute(
                "INSERT INTO filings (id, company_ticker, form, fiscal_year, period_end, filing_date, accession, content_hash, page_count, status) "
                "VALUES (%s, 'AAPL', '10-Q', 2026, %s, %s, %s, %s, 25, 'ready')",
                (new_fid, date(2026, 3, 28), date(2026, 4, 30), test_acc, c_hash),
            )
            vec_s = _deterministic_vec_str("topic-0")
            rows = [
                (
                    f"{test_acc}_p{(i % 25) + 1}_{i}",
                    "Technology",
                    new_fid,
                    "AAPL",
                    2026,
                    (i % 25) + 1,
                    "Item 2",
                    "text",
                    "AAPL | 10-Q | FY2026 | Item 2",
                    f"Apple Q2 FY2026 incremental test filing {test_acc} iPhone Services disclosure {i}.",
                    vec_s,
                    f'{{"accession": "{test_acc}", "form": "10-Q", "source_type": "sec_edgar"}}',
                )
                for i in range(chunks_per_filing)
            ]
            execute_values(
                cur,
                "INSERT INTO chunks "
                "(id, sector, filing_id, company_ticker, fiscal_year, printed_page, "
                "section, kind, header, text, embedding, metadata) VALUES %s",
                rows,
                template="(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s::vector,%s::jsonb)",
            )
    finally:
        conn.close()

    async with session_factory() as s, s.begin():
        await complete_job(
            s,
            claimed.id,
            rows_written=chunks_per_filing,
            embedding_calls=embedding_calls,
        )
        after_chunks = int((await s.execute(text("SELECT COUNT(*) FROM chunks"))).scalar_one())
        other_untouched = int(
            (
                await s.execute(
                    text("SELECT COUNT(*) FROM chunks WHERE filing_id != :fid AND created_at > :ts"),
                    {"fid": new_fid, "ts": before_other_max_ts},
                )
            ).scalar_one()
        )
        scope = AccessScope(
            user_id=uuid.uuid4(),
            role="analyst",
            allowed_tickers=frozenset({"AAPL"}),
        )
        hits = await full_text_search_chunks(
            s, "incremental test filing 0000320193-26-990001", scope, limit=5
        )
        ready_status = (
            await s.execute(text("SELECT status FROM filings WHERE accession = :acc"), {"acc": test_acc})
        ).scalar_one()

    return {
        "accession": test_acc,
        "filing_status": ready_status,
        "chunks_before": before_chunks,
        "chunks_after": after_chunks,
        "rows_written_target_filing": after_chunks - before_chunks,
        "other_filings_chunks_rewritten": other_untouched,
        "embedding_calls_simulated": embedding_calls,
        "searchable_hits_after_publish": len(hits),
    }


async def _background_ingest_load(
    sync_db_url: str,
    stop_event: asyncio.Event,
    chunks_per_filing: int = 170,
) -> int:
    """Continuously write background filing chunks in a separate connection to measure query isolation."""
    writes = 0

    def _write_one(idx: int) -> None:
        conn = psycopg2.connect(sync_db_url)
        conn.autocommit = True
        try:
            with conn.cursor() as cur:
                fid = uuid.uuid4()
                acc = f"0000789019-26-88{idx:04d}"
                c_hash = hashlib.sha256(acc.encode("utf-8")).hexdigest()
                cur.execute(
                    "INSERT INTO filings (id, company_ticker, form, fiscal_year, period_end, filing_date, accession, content_hash, page_count, status) "
                    "VALUES (%s, 'MSFT', '10-Q', 2026, %s, %s, %s, %s, 20, 'ready')",
                    (fid, date(2026, 3, 31), date(2026, 4, 29), acc, c_hash),
                )
                vec_s = _deterministic_vec_str("topic-1")
                rows = [
                    (
                        f"{acc}_p{(i % 20) + 1}_{i}",
                        "Technology",
                        fid,
                        "MSFT",
                        2026,
                        (i % 20) + 1,
                        "Item 2",
                        "text",
                        "MSFT | 10-Q | FY2026 | Item 2",
                        f"Microsoft background ingest load chunk {i}: Azure AI capacity.",
                        vec_s,
                        f'{{"accession": "{acc}", "form": "10-Q", "source_type": "sec_edgar"}}',
                    )
                    for i in range(chunks_per_filing)
                ]
                execute_values(
                    cur,
                    "INSERT INTO chunks "
                    "(id, sector, filing_id, company_ticker, fiscal_year, printed_page, "
                    "section, kind, header, text, embedding, metadata) VALUES %s",
                    rows,
                    template="(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s::vector,%s::jsonb)",
                )
        finally:
            conn.close()

    while not stop_event.is_set():
        await asyncio.to_thread(_write_one, writes)
        writes += 1
        await asyncio.sleep(0.05)
    return writes


async def main() -> int:
    parser = argparse.ArgumentParser(description="M5 Docker 200-300 filing scale benchmark ($0.00).")
    parser.add_argument("--filings", type=int, default=240, help="Target filings count (200-300).")
    parser.add_argument("--chunks-per-filing", type=int, default=170, help="Chunks per filing (~40k-50k total).")
    parser.add_argument("--queries", type=int, default=30, help="Concurrent queries per latency pass.")
    parser.add_argument("--concurrency", type=int, default=10, help="Concurrent query workers.")
    parser.add_argument("--keep-data", action="store_true", help="Leave seeded scale data in Docker DB.")
    args = parser.parse_args()

    db_url = settings.TEST_DATABASE_URL
    _assert_local_endpoints(db_url, settings.REDIS_URL)
    sync_url = db_url.replace("postgresql+asyncpg://", "postgresql://").replace(
        "postgresql+psycopg2://", "postgresql://"
    )
    async_url = (
        sync_url.replace("postgresql://", "postgresql+asyncpg://", 1)
        if sync_url.startswith("postgresql://")
        else sync_url
    )

    redis_reply = _check_redis_ping(settings.REDIS_URL)
    cost_est = _compute_embedding_cost_estimate(
        num_filings=args.filings, chunks_target=args.filings * args.chunks_per_filing
    )
    print(f"Redis PING: {redis_reply}")
    print(f"Real OpenAI text-embedding-3-small estimate ($0.02/1M): {cost_est}")

    t_seed = time.perf_counter()
    seed_stats = _seed_corpus_sync(
        sync_url, num_filings=args.filings, chunks_per_filing=args.chunks_per_filing
    )
    seed_sec = round(time.perf_counter() - t_seed, 2)
    print(f"Seeded Docker Postgres in {seed_sec}s: {seed_stats}")

    engine = create_async_engine(async_url, poolclass=NullPool)
    session_factory = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
    try:
        idle_lat = await _measure_concurrent_query_latency(
            session_factory, num_queries=args.queries, concurrency=args.concurrency
        )
        print(f"Query latency (worker idle): {idle_lat}")

        stop_ev = asyncio.Event()
        bg_task = asyncio.create_task(
            _background_ingest_load(sync_url, stop_ev, chunks_per_filing=args.chunks_per_filing)
        )
        await asyncio.sleep(0.1)
        ingest_lat = await _measure_concurrent_query_latency(
            session_factory, num_queries=args.queries, concurrency=args.concurrency
        )
        stop_ev.set()
        bg_filings_written = await bg_task
        print(f"Query latency (concurrent worker writing {bg_filings_written} filings): {ingest_lat}")

        inc_stats = await _run_incremental_worker_test(
            session_factory, sync_url, chunks_per_filing=args.chunks_per_filing
        )
        print(f"Incremental publish test: {inc_stats}")

        async with session_factory() as s, s.begin():
            c_res = await run_canary_suite(s, baseline_recall=1.0)
            print(
                f"Docker Postgres FTS Canary (n={c_res.total_pairs}, k={c_res.k}): "
                f"Recall@{c_res.k}={c_res.hits}/{c_res.total_pairs} ({c_res.recall_at_k * 100:.1f}%) | "
                f"tolerance={c_res.tolerance} (provisional) | alert={c_res.alert_triggered}"
            )
    finally:
        await engine.dispose()
        if not args.keep_data:
            conn = psycopg2.connect(sync_url)
            conn.autocommit = True
            with conn.cursor() as cur:
                cur.execute(
                    "TRUNCATE TABLE answer_cache, ingestion_jobs, chunks, filings, "
                    "analyst_coverage, profiles, companies CASCADE;"
                )
            conn.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
