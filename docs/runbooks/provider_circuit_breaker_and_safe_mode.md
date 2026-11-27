# Runbook: Provider Circuit Breaker, Kill Switch & Prompt/Cache Rollback

**Owner:** Project Maintainer (`2026-11-27`)

## Triggers

- `CircuitBreakerOpenError` (`CIRCUIT_BREAKER_FAILURE_THRESHOLD = 5`, `CIRCUIT_BREAKER_COOLDOWN_SECONDS = 30.0`).
- Repeated `RetryableProviderError` (`429`, `5xx`, timeout, connect) hitting `REQUEST_DEADLINE_SECONDS = 9.0` across `GuardedOpenAIEmbeddings` or `rerank_chunks`.
- Elevated `DoneEvent(mode="fallback")` / `reranker_fallback` notices from Cohere degradation.
- Quality regression detected by CI (`evals/run.py --gate`) or M8 `/admin` feedback queue.

## Immediate Triage (5 Minutes)

1. Hit `GET /health/ready` to verify Postgres and Redis connectivity first so upstream outages aren't misattributed to local DB/Redis timeouts.
2. Inspect structured error counts by `status_code` (`402`/`429`/`5xx`): remember `400`, `401`, `402`, `403`, and `429` on embeddings/rerank stop immediately without retry storms.
3. Confirm `ENVIRONMENT=production` config has valid upstream `OPENAI_API_KEY` / `COHERE_API_KEY` / `OPENAI_BASE_URL`.

## Containment & Recovery

- **Provider instability or unverified answers:** Set `KILL_SWITCH_SAFE_MODE=true` in Render environment settings (`footnote-api`). The API stops all LLM generation calls immediately and serves keyword-only `NoticeEvent(kind="safe_mode")` passages with `DoneEvent(mode="safe")`.
- **Cohere Rerank down:** No manual intervention needed for availability — `rerank_chunks_with_fallback` stays inside `AccessScope`, falls back to vector order, and emits `NoticeEvent(kind="degraded")`. Watch `p95` latency and wrong-FY rates until Cohere recovers.
- **Prompt or index regression rollback:**
  1. Revert `CACHE_PROMPT_VERSION` (e.g., `v3` -> `v2`) or bump `CACHE_INDEX_VERSION` (e.g., `idx_v2` -> `idx_v3`) in config so stale `AnswerCache` entries isolate immediately with zero false cache hits.
  2. Roll back Render deployment to the previous green SHA.
  3. Re-run `python -m evals.run --replay <last_good_json> --gate` (`$0.00`) or Tier 1 verification before re-enabling traffic.
