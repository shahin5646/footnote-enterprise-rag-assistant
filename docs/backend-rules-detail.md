# Backend rules: detail

Detail behind `backend/AGENTS.md`. The hard rules and working rules stay in that file; this file holds the layout, database notes, domain gotchas, tests and the checklist-derived rules. Wording is unchanged from the earlier single file.

## Stack

- Python 3.12+, `uv` for dependencies and project management
- FastAPI + uvicorn, Pydantic v2 + pydantic-settings
- LangGraph for the chat flow, including parallel `Send` fan-out for multi-filing questions; `langchain-openai` for chat and embedding models (no separate raw OpenAI SDK)
- Supabase Postgres with `pgvector` (semantic) and Postgres full-text (keyword). Run the two searches separately and fuse the ranked lists in Python with Reciprocal Rank Fusion
- Hosted re-ranker (Cohere Rerank)
- Redis (Render Key Value) via `redis-py` asyncio: rate limits, exact cache, concurrency guard. The semantic cache and the job queue live in Postgres
- Langfuse for traces; RAGAS for faithfulness and answer relevancy (evals only, never imported by `app/`)
- SQLAlchemy (async) + Alembic for schema; the Supabase Python client only for auth calls
- `httpx` for outbound HTTP, `structlog` for logs
- `pytest`, `ruff`, `pyright`

## Layout

Keep only what the project needs. Create files when a feature needs them, not in advance.

```text
backend/
├── pyproject.toml  uv.lock  Dockerfile  alembic.ini  .env.example
├── src/app/
│   ├── main.py                  # app factory, lifespan, middleware
│   ├── api/                     # HTTP only: thin, no business logic
│   │   ├── deps.py              # current user, AccessScope, db session (primary and read)
│   │   ├── schemas.py           # request/response models, SSE event types
│   │   └── routes/              # chat.py (SSE), threads.py, sources.py, feedback.py, admin.py, health.py
│   ├── core/                    # config.py (the only place env is read), logging.py, errors.py, tracing.py
│   ├── auth/                    # user.py (token verification), scope.py (AccessScope, coverage hash)
│   ├── limits/                  # ratelimit.py (Redis sliding window), guard.py (concurrency guard)
│   ├── cache/                   # keys.py, exact.py (Redis), semantic.py (pgvector), invalidate.py
│   ├── graph/                   # LangGraph flow
│   │   ├── state.py  graph.py
│   │   └── nodes/               # analyze.py  plan.py  retrieve.py  merge.py  generate.py  terminal.py
│   ├── retrieval/               # no model imports
│   │   ├── scope_filter.py  queries.py  fusion.py  rerank.py  context.py
│   ├── grounding/               # no model imports
│   │   ├── citations.py  numbers.py  sentences.py (splitter)  stream_validator.py
│   ├── ingestion/               # background path; only worker, cron and scripts import it
│   │   ├── edgar.py  discovery.py  queue.py  worker.py
│   │   ├── pages.py  tables.py  parse.py  chunk.py  embed.py  pipeline.py  cli.py
│   ├── prompts/                 # prompts as data: qa.v1.yaml, analyze.v1.yaml, judge.v1.yaml
│   └── db/                      # engine.py, models.py, repos.py
├── migrations/                  # Alembic: env.py, versions/
├── evals/                       # treated like tests, gated in CI
│   ├── datasets/                # smoke.yaml, golden.yaml, heldout.yaml, coverage.yaml
│   ├── run.py  metrics.py  probes.py  store.py  loadtest.py  thresholds.yaml
│   └── results/                 # gitignored; per-run results also stored in eval_runs
├── tests/
│   ├── unit/                    # parsing, chunking, fusion, grounding, graph routing (fake model)
│   ├── integration/             # real Postgres + pgvector
│   ├── security/                # coverage probes per retrieval path
│   └── fixtures/                # small excerpts per company, not whole filings
└── scripts/                     # invite_user.py, set_coverage.py, promote_feedback.py
```

Dependencies point one way: `api` → `graph` → `retrieval`, `grounding`, `cache` → `db`. Nothing imports from `api`. `retrieval/` and `grounding/` never import LangGraph or chat models, so they test without an LLM. Only the worker, the cron entry point and `scripts/` import `ingestion/`. RAGAS is imported only under `evals/`.

## Database and migrations

- Alembic is the source of truth for the schema. Never change production tables by hand in the Supabase dashboard.
- Autogenerate creates candidate migrations; review every one. Write Postgres-specific parts as explicit operations: `create extension vector`, generated `tsvector` columns, HNSW and GIN indexes.
- Alembic uses the direct or session-pooler connection string, not the transaction pooler.
- Enable pgvector's iterative index scan for filtered queries, and check that Supabase's pgvector version supports it.
- `chunks` is list-partitioned by sector. Primary keys include the partition column, and each partition gets its own HNSW and GIN indexes. Benchmark with and without partitioning before claiming a gain.
- The job queue claims rows with `FOR UPDATE SKIP LOCKED`. Check the index on `ingestion_jobs(status, run_after)`.
- Read-only retrieval takes its session from `READ_DATABASE_URL`. Writes, jobs and the cache table always use the primary.
- Run migrations with `uv run alembic upgrade head`.

## Domain notes that cause bugs

- **Fiscal years differ.** Apple ends in September, Microsoft in June, NVIDIA in January, Amazon and Alphabet in December. Store the period-end date, and always label figures with the company's own fiscal year. "2023" is ambiguous across companies.
- **Printed pages.** The first pages are cover and contents, so file order isn't page order. Footers differ (Alphabet prints "10."). The parser checks that printed numbers rise by one and flags filings below 95%.
- **Tables.** Cells arrive fragmented (`$`, `%`, `)`). Merge them into labelled rows. A table is one chunk with its caption and column headings; a long table is split by rows with the header repeated.
- **Layouts change.** Microsoft's table markup differs across years. Add a fixture for any layout you fix.
- **Keyword search is not BM25.** Postgres full-text has no inverse document frequency. Test tickers and figures like `$209,586` explicitly. A BM25 swap happens only if the M2 experiment shows recall@10 at least 3 points higher.
- **Sentence splitting.** The streaming validator relies on it. Don't split on `Inc.`, `Corp.`, `p. 23`, `$209.6` or `(6)%`; keep these as tests.
- **A cached answer is a wrong answer waiting to happen.** "Apple FY2023" and "Apple FY2024" embed almost identically. Don't loosen the identical-resolution rule to raise the hit rate.
- **EDGAR has no webhooks.** Freshness means polling; the discovery job is idempotent, and a 10-K/A is a separate filing.
- **EDGAR etiquette.** Send a descriptive `User-Agent`, stay under 10 requests per second, and use stored fixtures in tests.

## Tests

- **Prefer unit over integration.** Mock at the service boundary. The fast suite (`-m "not integration"`) must stay green with no network and no database.
- Integration tests are marked `integration` and use a local Postgres with pgvector.
- Required coverage: parsing (page continuity, table rows, all 25 pilot filings), chunking (no chunk crosses a page, tables stay whole), fusion, citation and number checks, the sentence splitter and stream validator (including failure on the first and on a later sentence), graph routing and fan-out with a fake chat model, the plan's merge check, cache keys and invalidation, rate limits (`429` and `Retry-After`), and the job queue (two workers never claim one job; retries end in `dead`).
- **Security tests** (`-m security`) generate probes for every ticker × restricted identity × retrieval path (vector, keyword, table expansion, source endpoint, exact cache, semantic cache) and assert that no text, figure, title or hint leaks. They run on every change.
- **Incremental ingestion test:** ingesting one filing changes no other filing's rows and makes the recorded number of embedding calls.
- **The prompt is the product.** Don't mock the model in a test without also testing the grounding contract. Any change to prompts, retrieval, parsing, chunking, models or the graph needs a golden-set run, with before-and-after scores in the pull request.
- Tests never call paid APIs. Use fakes or recorded responses, and live calls only in the explicit eval job.

## Resilience rules
<!-- from production checklist -->

- Every call to the LLM, embeddings and re-ranker goes through **one** wrapper that applies the retry policy in `architecture.md` §9a: retry 429 (honour `Retry-After`), 500, 502, 503, 504, timeouts and connection resets; **never** retry 400, 401, 403 or a content-policy refusal; invalid structured output once.
- Retries are capped (2–3, final value in config), use exponential backoff with jitter, and stop at a **total per-request deadline**. Every retry is logged with its reason.
- A circuit breaker per provider opens after consecutive failures and stays open for a cool-down (values in config, TBD: owner?).
- **Fallback ladder:** primary model, second model, keyword-only safe mode, "I can't answer right now". A fallback may serve high-risk questions (number lookups, comparisons) only if it passed the golden-set gates; otherwise those go to safe mode. The fallback vendor must satisfy the egress table.
- **Model versions are pinned in config**, never floating aliases. Temperature, maximum output length and timeouts are config values (TBD: owner?).
- The kill switch is one flag that forces safe mode. Rollback covers prompts, models, the index alias and the chunker.

*Done when:* the retry, fallback and safe-mode tests in "Tests required per change" pass in CI.

## Cache rules
<!-- from production checklist -->

- A cache key **always** contains: coverage hash, resolved companies and fiscal years, normalized question, **index version, prompt version and model version**. A semantic hit also requires identical resolved companies and fiscal years and the similarity threshold. Never loosen a cutoff to raise the hit rate.
- **Eval runs bypass the cache.** Every eval entry point sets the bypass flag; a test fails if one doesn't.
- Never cache failures, withheld or truncated answers, refusals produced by an outage, or answers with a thumbs-down.
- Evict by company on a new, withdrawn or superseded filing, and evict an answer on thumbs-down. Log hit and miss per layer.
- Add a cache layer beyond exact and semantic only after traces show repeated cost.

*Done when:* `test_cache_not_shared_across_coverage_scopes`, `test_cache_cleared_on_filing_update`, `test_eval_bypasses_cache` and a version-change miss test pass.

## Egress, logging and safety rules
<!-- from production checklist -->

- **One outbound function** applies the egress table (`architecture.md` §8b) to every payload bound for OpenAI, Cohere, Langfuse or a fallback vendor. No provider call bypasses it. Table cells are `TBD: owner?` until decided; until then do not send anything those cells would govern beyond what the current design already sends, and say so in the pull request.
- **Log redaction:** log ids, counts, reason codes, latency and cost. No filing text, secrets or personal data. Whether question text may be logged or traced follows the egress table.
- **Scope check before retrieval.** The input-side check (`architecture.md` §5a) runs before any retrieval or generation; a refusal makes zero retrieval calls. The required `AccessScope` argument (rule 1) stays.
- **Claim-support check** runs inside the sentence loop for sentences with a figure or comparison, before the sentence is emitted. An unsupported sentence is treated as failed. Record its latency as `claim_check_ms`.
- **Guardrails fail closed** for personal-data handling and high-risk questions: if the scope check or claim check is down, return "I can't answer right now".
- **Block messages** come from one table of reason codes; they never reveal rules or confirm that restricted content exists.
- **Audit log** is insert-only for the application role and includes model and prompt versions.
- **Withdrawn or superseded filings** are removed from retrieval at once, with chunks, vectors and caches cleaned up.

*Done when:* `test_restricted_sample_never_in_outbound_payloads`, `test_scope_check_refuses_stock_pick`, `test_claim_support_rejects_wrong_claim_with_correct_number`, `test_audit_log_is_append_only` and `test_withdrawn_filing_returns_zero_hits` pass.

## Chunk and metadata rules
<!-- from production checklist -->

- **Deterministic chunk ids:** hash of filing id, position and chunker version. Re-ingesting the same input gives the same ids, zero duplicates and no re-embedding of unchanged chunks.
- **Reject a chunk missing any required metadata field** (list in `architecture.md` §7a). Never fill a missing field with a default.
- **Vector versioning:** store embedding model, version, dimension and chunker version on every vector and in the index name. A changed version means a new index and an alias switch, never an in-place overwrite.
- Embedding calls go through one wrapper that applies query and document prefixes. Chunk size defaults (500–800 tokens) and kept passages (8–12) change only when the measured comparison in M1/M2 shows a gain.
- The parser excludes hidden elements, including the inline-XBRL header.

*Done when:* `test_chunk_ids_deterministic`, `test_chunk_missing_metadata_rejected`, `test_vector_version_isolation` and `test_hidden_xbrl_header_not_ingested` pass.

## Part B rules (read-only subset)
<!-- from production checklist -->

- The graph's callable tools are the fixed allowlist in `architecture.md` §17 (B1). Add a tool only by changing the allowlist and its test.
- The API's database role is read-only for filings, chunks and jobs. Writes to those tables happen only in the worker and scripts.
- Plan size, per-request tokens and cost, and per-question time are capped; a forced loop stops at the cap.
- A failed step is never reported as success, and a partial multi-filing answer is never presented as complete.
- Retrieved filing text is untrusted; instructions inside it are ignored and logged by filing id.
- There are no state-changing tools: B5, B6, B11 and B13 are skipped (`architecture.md` §1a).

*Done when:* `test_unlisted_call_rejected`, `test_api_role_cannot_write_index_tables`, `test_forced_loop_stops_at_cap` and `test_partial_multifiling_not_complete` pass.

## Tests required per change
<!-- from production checklist -->

Test names below are the contract; the tests are written when the change is built. Run the listed tests for the kind of change you make, plus the golden set where "Tests" above requires it.

| Change touches | Tests that must exist and pass |
|---|---|
| LLM, embedding or re-ranker calls | `test_retries_on_503_then_succeeds` (503, 503, then 200: three calls), `test_no_retry_on_400` (one call), `test_deadline_respected` |
| Models, fallback, safe mode | `test_primary_down_uses_fallback`, `test_all_models_down_gives_safe_mode`, `test_fallback_passes_golden_set` |
| Caches | `test_cache_not_shared_across_coverage_scopes`, `test_cache_cleared_on_filing_update`, `test_eval_bypasses_cache`, `test_deleted_doc_not_served_from_cache` |
| Rate limits, API gateway | `test_rate_limit_returns_429_with_retry_after`, `test_bulk_extraction_alert` |
| Egress, logging | `test_restricted_sample_never_in_outbound_payloads` (every vendor, fallback included), `test_logs_contain_no_filing_text` |
| Scope, refusals | `test_scope_check_refuses_stock_pick`, `test_absent_and_restricted_replies_identical`, `test_refusal_makes_no_retrieval_call` |
| Sentence validation | `test_claim_support_rejects_wrong_claim_with_correct_number`, first-sentence and later-sentence failure tests |
| Retrieval, context | `test_dedupe`, `test_context_within_token_budget`, `test_shuffle_stability`, `test_probe_reranker_input`, `test_acl_change_within_limit` |
| Ingestion, chunking | `test_chunk_ids_deterministic`, `test_chunk_missing_metadata_rejected`, `test_vector_version_isolation`, `test_hidden_xbrl_header_not_ingested`, the incremental-ingestion test |
| Filing removal, audit | `test_withdrawn_filing_returns_zero_hits`, `test_audit_log_is_append_only` |
| Part B | the four tests in "Part B rules" |

*Done when:* CI runs each test, and a change with no matching test in its row is rejected in review.

## Layout additions
<!-- from production checklist -->

Create these only when the feature needs them (ASSUMED (confirm)): `src/app/resilience/` (retry, breaker, fallback), `src/app/safety/` (scope check, egress function, redaction, block messages), `src/app/audit/` (audit writer), `ingestion/withdraw.py` (withdrawal and supersession), `evals/judge.py` and `evals/judge_planted.jsonl`, `evals/datasets/outofscope.yaml`. Dependency direction stays as in "Layout".

*Done when:* each path is created only together with the test that needs it, and `pyright` and the import-direction rule in "Layout" still pass.
