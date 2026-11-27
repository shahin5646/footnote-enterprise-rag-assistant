"""M11 #14 local Docker Postgres backup/restore & side-by-side re-index rehearsal ($0.00).

Strictly targets local Docker Postgres (`settings.TEST_DATABASE_URL` on localhost/127.0.0.1)
and synthetic unit vectors (`$0.00` OpenAI spend). Leaves `footnote_test` truncated cleanly
so integration tests pass immediately afterward.
"""

from __future__ import annotations

import argparse
import subprocess
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import psycopg2

from app.core.config import settings
from scripts.run_m5_scale_bench import (
    _assert_local_endpoints,
    _compute_embedding_cost_estimate,
    _deterministic_vec_str,
    _seed_corpus_sync,
)

CONTAINER_NAME = "footnote-test-postgres"
RESTORE_DB_NAME = "footnote_restore_probe"
DUMP_PATH_IN_CONTAINER = "/tmp/footnote_m11_drill.dump"


def _sync_url() -> str:
    url = settings.TEST_DATABASE_URL
    if url.startswith("postgresql+asyncpg://"):
        return url.replace("postgresql+asyncpg://", "postgresql://", 1)
    if url.startswith("postgresql+psycopg2://"):
        return url.replace("postgresql+psycopg2://", "postgresql://", 1)
    return url


def _docker_exec(args: list[str], *, check: bool = True) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["docker", "exec", CONTAINER_NAME, *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=check,
    )


def _table_index_summary(cur: Any) -> dict[str, int]:
    cur.execute(
        """
        SELECT
            (SELECT count(*) FROM filings),
            (SELECT count(*) FROM chunks),
            pg_indexes_size('chunks_technology')
              + pg_indexes_size('chunks_consumer_cyclical')
              + pg_indexes_size('chunks_communication_services')
              + pg_indexes_size('chunks_default')
        """
    )
    row = cur.fetchone()
    return {
        "filings": int(row[0]),
        "chunks": int(row[1]),
        "partition_indexes_bytes": int(row[2]),
    }


def _run_side_by_side_reindex(sync_url: str) -> dict[str, Any]:
    """Build vnext HNSW + GIN indexes alongside live indexes, verify query, and swap atomically."""
    conn = psycopg2.connect(sync_url)
    conn.autocommit = True
    try:
        with conn.cursor() as cur:
            before = _table_index_summary(cur)

            # 1. Build replacement HNSW and GIN indexes alongside active ones.
            t0 = time.perf_counter()
            cur.execute("DROP INDEX IF EXISTS ix_chunks_embedding_hnsw_vnext;")
            cur.execute(
                "CREATE INDEX ix_chunks_embedding_hnsw_vnext "
                "ON chunks USING hnsw (embedding vector_cosine_ops);"
            )
            hnsw_build_s = round(time.perf_counter() - t0, 3)

            t1 = time.perf_counter()
            cur.execute("DROP INDEX IF EXISTS ix_chunks_tsv_gin_vnext;")
            cur.execute("CREATE INDEX ix_chunks_tsv_gin_vnext ON chunks USING gin (tsv);")
            gin_build_s = round(time.perf_counter() - t1, 3)

            # Confirm live vector + FTS queries succeed while both sets exist.
            q_vec = _deterministic_vec_str("topic-0")
            cur.execute(
                "SELECT id FROM chunks WHERE company_ticker = 'AAPL' "
                "ORDER BY embedding <=> %s::vector LIMIT 3;",
                (q_vec,),
            )
            side_by_side_vec_hits = len(cur.fetchall())

            # 2. Atomic rename cutover inside a single DDL transaction.
            t_swap = time.perf_counter()
            conn.autocommit = False
            try:
                cur.execute("DROP INDEX ix_chunks_embedding_hnsw;")
                cur.execute(
                    "ALTER INDEX ix_chunks_embedding_hnsw_vnext RENAME TO ix_chunks_embedding_hnsw;"
                )
                cur.execute("DROP INDEX ix_chunks_tsv_gin;")
                cur.execute("ALTER INDEX ix_chunks_tsv_gin_vnext RENAME TO ix_chunks_tsv_gin;")
                conn.commit()
            finally:
                conn.autocommit = True
            swap_ms = round((time.perf_counter() - t_swap) * 1000.0, 2)

            cur.execute("ANALYZE chunks;")
            cur.execute(
                "SELECT id FROM chunks WHERE company_ticker = 'AAPL' "
                "AND tsv @@ websearch_to_tsquery('english', 'net sales') LIMIT 3;"
            )
            post_swap_fts_hits = len(cur.fetchall())
            after = _table_index_summary(cur)

        return {
            "before": before,
            "after": after,
            "hnsw_build_s": hnsw_build_s,
            "gin_build_s": gin_build_s,
            "total_build_s": round(hnsw_build_s + gin_build_s, 3),
            "atomic_swap_ms": swap_ms,
            "side_by_side_vec_hits": side_by_side_vec_hits,
            "post_swap_fts_hits": post_swap_fts_hits,
        }
    finally:
        conn.close()


def _run_backup_and_restore(sync_url: str) -> dict[str, Any]:
    """Dump footnote_test via pg_dump -Fc, restore into a throwaway DB, verify, and clean up."""
    q_vec = _deterministic_vec_str("topic-0")
    t_dump = time.perf_counter()
    _docker_exec(
        [
            "pg_dump",
            "-Fc",
            "-U",
            "footnote_test",
            "-d",
            "footnote_test",
            "-f",
            DUMP_PATH_IN_CONTAINER,
        ]
    )
    dump_s = round(time.perf_counter() - t_dump, 3)

    sz_proc = _docker_exec(["stat", "-c", "%s", DUMP_PATH_IN_CONTAINER])
    dump_bytes = int(sz_proc.stdout.strip())

    # Recreate clean throwaway restore target.
    _docker_exec(
        [
            "psql",
            "-U",
            "footnote_test",
            "-d",
            "postgres",
            "-c",
            f"DROP DATABASE IF EXISTS {RESTORE_DB_NAME};",
        ]
    )
    _docker_exec(
        [
            "psql",
            "-U",
            "footnote_test",
            "-d",
            "postgres",
            "-c",
            f"CREATE DATABASE {RESTORE_DB_NAME} OWNER footnote_test;",
        ]
    )

    try:
        t_restore = time.perf_counter()
        _docker_exec(
            [
                "pg_restore",
                "--exit-on-error",
                "-U",
                "footnote_test",
                "-d",
                RESTORE_DB_NAME,
                "--no-owner",
                DUMP_PATH_IN_CONTAINER,
            ]
        )
        restore_s = round(time.perf_counter() - t_restore, 3)

        restore_url = sync_url.rsplit("/", 1)[0] + f"/{RESTORE_DB_NAME}"
        r_conn = psycopg2.connect(restore_url)
        try:
            with r_conn.cursor() as cur:
                restored_counts = _table_index_summary(cur)
                cur.execute(
                    "SELECT count(*) FROM pg_roles WHERE rolname IN ('footnote_api', 'footnote_reader');"
                )
                role_row = cur.fetchone()
                role_count = int(role_row[0]) if role_row is not None else 0
                cur.execute(
                    "SELECT id FROM chunks WHERE company_ticker = 'AAPL' "
                    "ORDER BY embedding <=> %s::vector LIMIT 3;",
                    (q_vec,),
                )
                restored_vec_hits = len(cur.fetchall())
        finally:
            r_conn.close()

        return {
            "dump_s": dump_s,
            "dump_bytes": dump_bytes,
            "dump_mb": round(dump_bytes / (1024 * 1024), 2),
            "restore_s": restore_s,
            "restored_filings": restored_counts["filings"],
            "restored_chunks": restored_counts["chunks"],
            "role_count": role_count,
            "restored_vec_hits": restored_vec_hits,
        }
    finally:
        _docker_exec(
            [
                "psql",
                "-U",
                "footnote_test",
                "-d",
                "postgres",
                "-c",
                f"DROP DATABASE IF EXISTS {RESTORE_DB_NAME};",
            ],
            check=False,
        )
        _docker_exec(["rm", "-f", DUMP_PATH_IN_CONTAINER], check=False)


def main() -> int:
    parser = argparse.ArgumentParser(description="Run M11 #14 backup/restore and re-index drill.")
    parser.add_argument("--filings", type=int, default=25, help="Synthetic filings to seed (default: 25)")
    parser.add_argument("--chunks-per-filing", type=int, default=264, help="Chunks per filing (default: 264 -> 6600 total)")
    parser.add_argument("--log-out", type=str, default=None, help="Optional evidence log output path")
    args = parser.parse_args()

    sync_url = _sync_url()
    _assert_local_endpoints(sync_url, settings.REDIS_URL)

    t0 = time.perf_counter()
    seed_stats = _seed_corpus_sync(
        sync_url, num_filings=args.filings, chunks_per_filing=args.chunks_per_filing
    )
    seed_s = round(time.perf_counter() - t0, 3)

    try:
        reindex_stats = _run_side_by_side_reindex(sync_url)
        backup_stats = _run_backup_and_restore(sync_url)
        cost_est = _compute_embedding_cost_estimate(
            num_filings=args.filings,
            chunks_target=args.filings * args.chunks_per_filing,
        )
    finally:
        conn = psycopg2.connect(sync_url)
        conn.autocommit = True
        try:
            with conn.cursor() as cur:
                cur.execute(
                    "TRUNCATE TABLE answer_cache, ingestion_jobs, chunks, filings, "
                    "analyst_coverage, profiles, companies CASCADE;"
                )
        finally:
            conn.close()

    lines = [
        f"M11 #14 Local Docker Postgres Backup/Restore & Side-by-Side Re-Index Drill ({datetime.now(UTC).strftime('%Y-%m-%d %H:%M:%SZ')})",
        f"Target: container={CONTAINER_NAME}, host=localhost:5433/footnote_test (Supabase untouched; OpenAI spend=$0.00)",
        f"Seeded synthetic corpus ({seed_s}s): {seed_stats}",
        f"Side-by-side re-index (HNSW + GIN build -> atomic DDL swap): {reindex_stats}",
        f"Backup & restore (pg_dump -Fc -> pg_restore --exit-on-error -> verification): {backup_stats}",
        f"Modeled full re-embed cost if changing embedding model (@ $0.02/1M text-embedding-3-small): {cost_est}",
    ]
    report = "\n".join(lines) + "\n"
    print(report)
    if args.log_out:
        out_path = Path(args.log_out)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(report, encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
