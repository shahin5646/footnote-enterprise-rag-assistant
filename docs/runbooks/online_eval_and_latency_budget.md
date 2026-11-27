# Runbook: Online Evaluation Alerts, Latency Budgets & M8 Feedback Triage

**Owner:** Project Maintainer (`2026-11-27`)

## Triggers

- `online_quality_alert` from `check_online_score_alert` (`schema_valid = False`, `citations_present = False`, or `no_sensitive_leak = False`).
- `stage_budget_exceeded` from `StageLatencyTracker` (`DEFAULT_STAGE_BUDGETS_MS`: `analyze <= 50ms`, `cache <= 120ms`, `retrieve <= 800ms`, `rerank <= 600ms`, `generate <= 5000ms`, `claim_check <= 2000ms`, `first_token <= 3000ms`, `generation_tail <= 4000ms`).
- Weekly review of `5%` sampled online judge traces (`ONLINE_JUDGE_SAMPLE_RATE = 0.05` in production, `0.0` default in tests/CI).
- Analyst thumbs-down submissions (`rating = -1`) in `/admin` (`GET /admin/feedback`).

## Immediate Triage (5 Minutes)

1. **`no_sensitive_leak = False`:** Treat as a **P0 security/egress incident**. Activate `KILL_SWITCH_SAFE_MODE=true`, inspect the trace in Langfuse by `trace_id`, purge affected `AnswerCache` / Redis keys (`invalidate_cache_for_answer`), and verify `AccessScope` SQL filters before resuming.
2. **`schema_valid` / `citations_present = False`:** Inspect `validation_trace` (`stream_validator` / `claim_check`) and SSE stream logs by `trace_id` to see whether a provider timeout, truncation (`MAX_COMPLETION_TOKENS`), or grounding rejection occurred.
3. **`stage_budget_exceeded`:** Check `StageLatencyTracker.slowest_stage()` (`retrieve` -> check Postgres pool saturation & read role `footnote_reader`; `first_token` / `claim_check` -> inspect upstream OpenAI latency and `REQUEST_DEADLINE_SECONDS`).

## Root-Cause & Golden Promotion Loop (§15a, M8)

1. Open `/admin` as a partner/admin account to review recent thumbs-down items (note that `POST /feedback` already auto-invalidated the exact/semantic cache for negative ratings).
2. Classify the failure using §15a: `data`, `retrieval`, `re-rank/context`, `generation`, `permission`, `guardrail`, or `infrastructure`.
3. Click **Promote to golden candidate** (`POST /admin/feedback/{id}/promote`) to append an immutable `golden_candidate_promoted` entry to `audit_log` and copy the YAML snippet into `backend/evals/datasets/golden_v1.yaml` (keeping dev vs held-out split rules intact).
4. Write a failing reproduction test, apply one targeted fix, and verify `.github/workflows/ci.yml` + `evals/run.py --gate` pass before merge.
