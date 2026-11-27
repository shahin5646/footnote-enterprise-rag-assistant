# Runbook: Spend Cap, Rate Limits, Bulk Extraction & Monthly Reconciliation

**Owner:** Project Maintainer (`2026-11-27`)

## Triggers

- HTTP `429` from `DailySpendLimiter` (`DAILY_SPEND_CAP_USD = 0.05` global all-users UTC day ceiling with configurable `spend_multiplier`; cached hits excluded).
- `RerankSpendCeilingError` (`_CUMULATIVE_RERANK_SPEND_USD` exceeds ceiling).
- HTTP `429` + `bulk_extraction_alert` written to `audit_log` by `BulkExtractionDetector` (`> 40` distinct targets in `300s`).
- Monthly vendor reconciliation cadence (1st week of each month).

## Immediate Triage (5 Minutes)

1. Check Render/Docker logs for `bulk_extraction_alert` or HTTP `429` `Retry-After` responses without printing user query prose.
2. Query `audit_log` for recent `action = 'bulk_extraction_alert'` grouped by `actor_id` to isolate a single compromised/runaway client vs organic analyst burst.
3. Check vendor dashboards (OpenAI usage dashboard vs local `logs/openai_spend_ledger.log`; Cohere usage dashboard).
4. Verify Redis availability (`/health/ready`): if Redis restarted or fell back to in-memory counters (`resilience/rate_limit.py`), remember per-process counters reset on restart while Postgres `audit_log` remains durable.

## Containment & Recovery

- **Runaway user/script:** Disable or remove user coverage/session in Supabase Auth; inspect Redis `fn:rl:*` / `fn:bulk:*` keys.
- **Legitimate spend cap reached:** Confirm remaining provider budget, update `DAILY_SPEND_CAP_USD` in Render environment variables, and trigger service restart only after confirming headroom.
- **Zero-spend emergency bypass:** Enable `KILL_SWITCH_SAFE_MODE=true` to serve keyword-only `NoticeEvent(kind="safe_mode")` excerpts at `$0.00` LLM spend.

## Monthly Reconciliation Procedure (§11b)

1. Compare vendor invoice / dashboard spend for the calendar month against local `logs/openai_spend_ledger.log` and traced `cost_usd` totals.
2. Check whether `spend_multiplier` diverges from observed invoice spend and adjust configured caps before approving next month's budget.
3. Record reconciliation completion date and variance notes in local ops logs.
