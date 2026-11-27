# Footnote Operational Runbooks (M8)

**Owner & On-Call:** Project Maintainer (`2026-11-27`, best-effort pilot support, Architecture §12a model `(c)`).

All structured alerts emit **IDs, metrics, and check names only** — never filing text, analyst question prose, or API secrets.

## Alert Inventory & Triage Index

| Alert / Condition | Signal / Event Name | Default Threshold | Immediate Mitigation | Runbook |
|---|---|---|---|---|
| Global daily LLM/rerank spend cap hit | HTTP `429` (`DailySpendLimiter`), `SPEND_CEILING_USD` | `$0.05` / UTC day (`DAILY_SPEND_CAP_USD`) | Inspect local spend ledger vs provider dashboard; adjust `DAILY_SPEND_CAP_USD` only after review | [spend_cap_and_reconciliation.md](./spend_cap_and_reconciliation.md) |
| Per-user rate limit or bulk scraping | HTTP `429` + `Retry-After`; `bulk_extraction_alert` (`audit_log`) | `20 req / 60s`, `200 / 24h`, `40 targets / 300s` | Review `audit_log` `actor_id`; revoke compromised invite if abusive | [spend_cap_and_reconciliation.md](./spend_cap_and_reconciliation.md) |
| Upstream LLM / rerank outage or 402/5xx storm | `CircuitBreakerOpenError`, `reranker_fallback`, `RetryableProviderError` | `5` consecutive failures -> `30s` open; `9.0s` deadline | Automatic Cohere->vector fallback; set `KILL_SWITCH_SAFE_MODE=true` if primary unsafe | [provider_circuit_breaker_and_safe_mode.md](./provider_circuit_breaker_and_safe_mode.md) |
| Bad prompt / stale semantic cache regression | `evals/run.py --gate` failure; `/admin` thumbs-down cluster | Faithfulness `< 0.90` or numeric `< 0.95` | Roll back `CACHE_PROMPT_VERSION` / `CACHE_INDEX_VERSION`; use `KILL_SWITCH_SAFE_MODE=true` | [provider_circuit_breaker_and_safe_mode.md](./provider_circuit_breaker_and_safe_mode.md) |
| EDGAR ingestion dead-letter job | `ingestion_failure_alert` (`audit_log`, `status='dead'`) | `3` failed attempts (`INGESTION_MAX_ATTEMPTS`) | Check `EDGAR_USER_AGENT`, Postgres connectivity, and failed job row; requeue or withdraw | [ingestion_dead_letter_and_canary.md](./ingestion_dead_letter_and_canary.md) |
| Post-ingest / post-deploy recall regression | `canary_recall_drop_alert` (`audit_log`, exit `1`) | Recall drop `> 0.05` (`CANARY_DROP_TOLERANCE`) | Halt promotion/cutover; verify filing status (`ready` vs `withdrawn`) and FTS index | [ingestion_dead_letter_and_canary.md](./ingestion_dead_letter_and_canary.md) |
| Stage latency budget breach | `stage_budget_exceeded` (`StageLatencyTracker`) | `DEFAULT_STAGE_BUDGETS_MS` (overall target `p95 <= 10s`) | Identify slowest stage (`first_token`, `retrieve`, `cache`); check pool/Redis latency | [online_eval_and_latency_budget.md](./online_eval_and_latency_budget.md) |
| Online output quality / leak check drop | `online_quality_alert` (`check_online_score_alert`) | `schema_valid`, `citations_present`, or `no_sensitive_leak` `False` | Inspect `trace_id` in Langfuse; promote failing turn to golden candidate in `/admin` | [online_eval_and_latency_budget.md](./online_eval_and_latency_budget.md) |
