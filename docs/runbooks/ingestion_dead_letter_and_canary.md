# Runbook: Ingestion Dead-Letter Queue, Filing Withdrawal & Canary Drop

**Owner:** Project Maintainer (`2026-11-27`)

## Triggers

- `ingestion_failure_alert` logged and written to `audit_log` when `IngestionJob` exhausts `INGESTION_MAX_ATTEMPTS = 3` and transitions to `status='dead'`.
- `canary_recall_drop_alert` logged and written to `audit_log` when `run_canary_suite` (`evals/datasets/canary_v1.yaml`, `32` FTS pairs) drops more than `CANARY_DROP_TOLERANCE = 0.05` below baseline.

## Immediate Triage (5 Minutes)

1. Inspect `ingestion_jobs` filtered by `status = 'dead'` (check `accession`, `company_ticker`, `form`, `attempts`, sanitized `last_error`).
2. Verify `EDGAR_USER_AGENT` follows SEC guidelines (`Name email@domain.com`, strict `< 10 req/s` client throttle) and check `DATABASE_URL` write health.
3. For `canary_recall_drop_alert`, check returned `missed_ids`, confirm target filings have `status = 'ready'` (not `'withdrawn'` or `'processing'`), and run the FTS canary manually at `$0.00`:
   `cd backend && uv run python -m app.ingestion.canary --tolerance 0.05`

## Containment & Recovery

- **Dead-letter job:** Once root cause (EDGAR transient outage, malformed HTML fixture, or DB lock) is fixed, reset the specific `ingestion_jobs` row (`status = 'pending'`, `attempts = 0`, `run_after = now()`) or re-enqueue via the worker CLI; `FOR UPDATE SKIP LOCKED` prevents duplicate processing.
- **Superseded (`10-K/A`) or erroneous filing:** Run `withdraw_or_supersede_filing` in `app.ingestion.worker` — it marks `status = 'withdrawn'`, deletes `chunks`, invalidates affected `AnswerCache` rows and Redis exact-cache ticker sets (`invalidate_tickers`), and records an immutable `audit_log` entry.
- **Canary regression:** Do **not** relax `CANARY_DROP_TOLERANCE` or skip the canary; restore previous index/parser commit, re-ingest the single affected filing (`atomic publish` preserves prior ready chunks on failure), and re-verify `32/32` before releasing.
