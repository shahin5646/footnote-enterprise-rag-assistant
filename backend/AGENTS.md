# Backend: agent notes

This is the Python backend for Footnote: the API (auth, rate limits, caches, chat graph), the ingestion worker and the EDGAR discovery cron, all from one image. It ingests SEC filings, retrieves passages, and streams cited, checked answers. Read `../docs/architecture.md` first (and `../docs/industry-plan.md` for build order); this file adds the backend rules. It is self-contained.

A wrong number or a leaked filing is a product failure, so the correctness rules come before speed of delivery.

## Non-negotiable rules

1. **Coverage is enforced in the query.** Retrieval functions take a required `AccessScope` argument with no default, and the company filter is part of the SQL `WHERE` clause. Never retrieve first and filter after. Never add a code path that searches without a scope.
2. **One filter builder.** `retrieval/scope_filter.py` builds the filter for the vector query, the keyword query, table expansion and the source endpoint. Do not write a second one.
3. **Role and coverage come from the database**, loaded per request. Never from the JWT's `user_metadata` or from anything in the chat.
4. **Out of coverage looks like absence.** The reply for a filing the user may not see is identical to the reply for one that doesn't exist: same message, same shape. The source-passage endpoint returns `404` for both.
5. **Answers are grounded.** The model sees only retrieved, in-scope passages. Every claim has a citation, and every number must appear in a cited passage. Do not weaken `grounding/`.
6. **"I don't know" is a valid output.** Don't tune prompts or thresholds to answer more often at the cost of faithfulness.
7. **Citations are built from passage metadata**, never written by the model. Pages are the printed page numbers, and fiscal years are each company's own.
8. **Never edit the golden set, thresholds or leak tests to make a failing check pass.** If a test looks wrong, say so in the pull request.
9. **Never log filing text or secrets.** Log ids, counts, latency and cost.
10. **Caches obey scope.** Every cache key includes the coverage hash. A semantic-cache hit requires identical resolved companies and fiscal years plus the similarity threshold. Never cache failures, withheld answers or thumbs-down answers.
11. **A sentence is sent only after it passes validation.** Never emit unvalidated text on the stream, and never edit a validated sentence.
12. **Ingestion never blocks the query path.** The worker is a separate process with its own pool and limits. Don't call ingestion code from API handlers.
13. **A filing is published atomically.** Chunks are written as `processing`, and one transaction flips the filing to `ready`. Retrieval reads only `ready`.

## Detail (read before touching these areas)

The rest of the backend rules are in `../docs/backend-rules-detail.md`. Section names quoted in this file ("Layout", "Tests required per change", "Part B rules") are in that document. Read the matching section before you change:

| You are changing | Read |
|---|---|
| Any new file or folder | Layout, Layout additions |
| Schema, migrations, partitions, the job queue | Database and migrations |
| Parsing, fiscal years, tables, keyword search, EDGAR | Domain notes that cause bugs |
| Any model, embedding or re-ranker call; fallback; safe mode | Resilience rules |
| Any cache, cache key, eval entry point | Cache rules |
| Outbound payloads, logs, scope check, claim check, audit, filing withdrawal | Egress, logging and safety rules |
| Chunking, ids, metadata, vector versions | Chunk and metadata rules |
| The graph, plan node, tool allowlist | Part B rules (read-only subset) |
| Any change at all | Tests, Tests required per change |

## Commands

(Conventions for a repo that is yet to be created; add matching `Makefile` targets.)

```bash
uv sync                                  # install
uv run uvicorn app.main:app --reload     # run the API (from backend/src)
uv run pytest -m "not integration"       # fast suite: no network, no database
uv run pytest -m security                # coverage leak probes (must always pass)
uv run pytest -m integration             # real Postgres + pgvector
uv run ruff check . && uv run pyright
uv run alembic upgrade head              # apply migrations
uv run python -m app.ingestion.cli ingest <accession>   # ingest one filing (admin command)
uv run python -m app.ingestion.worker    # run the ingestion worker
uv run python -m app.ingestion.discovery # one discovery pass (the Render cron command)
uv run python -m evals.run --set smoke   # 20-question eval (--set golden full; --repeats 3 nightly)
uv run python -m evals.loadtest --users 20   # latency and cache benchmark
```

## Dependency policy

- **Prefer the standard library:** `pathlib`, `datetime`, `uuid`, `enum`, `dataclasses`, `asyncio`, `collections`, `itertools`, `json`, `urllib`.
- **Not OK without justification:** `python-dateutil`, `toolz`, `funcy`, `more-itertools`, small JSON or string micro-libraries, "ergonomic" wrappers on top of the declared SDKs.
- Dev dependencies get a looser bar but should still be widely used and low-footprint.
- Ask before adding any dependency, and say why in the commit message.

## Code style

- Type hints on public functions and module-level names. Don't annotate every local.
- `async def` for all route handlers and any function doing I/O. No blocking calls on the event loop.
- Small, obvious functions. A 15-line function with clear names beats a three-class abstraction. Extract on the third caller, not a hypothetical one.
- Validate at boundaries only: HTTP input, external API responses, database writes, untrusted parsing. Trust internal callers.
- No error handling for cases that can't happen. No backwards-compatibility shims. No speculative feature flags.
- Comments explain *why*, never *what*. Remove stale TODOs.
- Prompts live in `prompts/` as versioned files, never as inline strings.
- Provider SDKs (OpenAI, Cohere) are used only in `graph/`, `retrieval/rerank.py`, `cache/semantic.py` (query embeddings) and `ingestion/embed.py`.
- Every provider call has a timeout and goes through the concurrency guard.

## Configuration

- `app.core.config.settings` is the single source of truth. Never call `os.getenv` or `load_dotenv` in app code.
- If a third-party SDK reads `os.environ` directly, mirror the value in `config.py`. Don't sprinkle `setdefault` elsewhere.
- Fail fast at startup when a required variable is missing.
- Variables: `SUPABASE_URL`, `SUPABASE_ANON_KEY`, `SUPABASE_SERVICE_ROLE_KEY` (backend only), `DATABASE_URL`, `READ_DATABASE_URL` (optional; defaults to the primary), `REDIS_URL`, `OPENAI_API_KEY`, `COHERE_API_KEY`, `LANGFUSE_PUBLIC_KEY`, `LANGFUSE_SECRET_KEY`, `LANGFUSE_HOST`, `SEC_USER_AGENT`, `ALLOWED_ORIGINS`, `ALLOWED_EMAIL_DOMAINS`, plus model names, chunk size and overlap, retrieval sizes, relevance threshold, retry limit, semantic-cache similarity threshold and TTL, rate-limit windows and budgets, concurrency-guard size, plan sub-query cap, discovery interval and job retry limit. No model names, thresholds or keys hard-coded.

## Anti-patterns (rejected)

- `os.getenv` or `load_dotenv` in modules.
- Wrapping FastAPI responses in custom envelope classes.
- Over-catching `Exception` just to log and re-raise.
- Shared state through globals instead of FastAPI `app.state` or dependency injection.
- Silent fallbacks that hide real configuration errors.
- Applying the coverage filter in Python after retrieval.
- Letting the model write page numbers or citation text.
- Sending any answer text before it passes the stream validator.
- A cache key without the coverage hash, or a semantic hit that ignores resolved companies and fiscal years.
- Running ingestion inside the API process, or sharing its connection pool.
- A retrieval path that bypasses `READ_DATABASE_URL` logic, or a write on the read connection.
- Loosening a threshold, gate or similarity cutoff to make a number look better.

## How to work

- **Think before coding.** State assumptions. If something is unclear or there are several readings, ask instead of picking silently. Say if a simpler approach exists.
- **Simplicity first.** Write the minimum that solves the problem. No unrequested features, no abstraction for single-use code. If 200 lines could be 50, rewrite.
- **Surgical changes.** Touch only what you must and match the existing style. Mention unrelated dead code instead of deleting it, but do remove orphans your own change created. Every changed line should trace to the request.
- **Goal-driven.** Turn a task into a check you can run ("fix the bug" becomes "write a test that reproduces it, then make it pass"), and for multi-step work state a short plan with a verification for each step.
- If you cannot run a command (no network or keys), say so. Don't claim a check passed.
- Never commit `.env` files, keys, downloaded filings or generated indexes.

## Checklist working rules
<!-- from production checklist -->

Read the "Project profile" in `../docs/architecture.md` (§1a) first. Design details live in `../docs/architecture.md`; this section is what you do.

- **Evidence before PASS.** Never write PASS, "done" or "tested" without a test result, a file path or a metric. Use PASS, PARTIAL, FAIL, UNKNOWN or N/A. "The README says so" is not evidence.
- **One checklist step at a time.** Do the step, show the evidence for its "Done when", and wait for approval before the next.
- **Read-only by default.** For an audit or review, report what exists and what is missing. Change code only when the user says "build".
- **Unknown values stay unknown.** Never invent a model name, price, limit or threshold. Write `TBD: owner?` and ask. Values the user assumed are marked `ASSUMED (confirm)`.
- **No fix without a failing test.** Reproduce, make one change, re-run that test and the golden set (root-cause loop, `../docs/architecture.md` §12a).

*Done when:* a pull request that touches a checklist item lists its test names or metric, and none claims PASS without one.

## Definition of done

- [ ] `ruff`, `pyright` and `pytest -m "not integration"` pass, and `pytest -m security` passes
- [ ] New behavior has tests, and a bug fix has a regression test
- [ ] The golden set was run if the change touches prompts, parsing, chunking, retrieval, the graph or validation, with scores in the pull request
- [ ] No coverage filter, validator, cache key or "I don't know" path was weakened
- [ ] A change to caching, rate limits, partitioning or ingestion has before-and-after numbers (latency, hit and false-hit rate, or rows and embedding calls) in the pull request
- [ ] Migrations are included and reviewed
- [ ] API or SSE event changes are reflected in `../docs/architecture.md` and agreed with the frontend
- [ ] No secrets or filing text in logs, tests or commits

## Definition of done (checklist additions)
<!-- from production checklist -->

- [ ] Every checklist claim in the pull request cites a test name, file path or metric; no PASS without one
- [ ] The tests in "Tests required per change" for the touched area exist and pass
- [ ] No cache key lost a field; eval entry points still bypass the cache
- [ ] No provider call bypasses the egress function; the egress table has no new `TBD: owner?` in the path you used
- [ ] Model versions and thresholds come from config; no hard-coded or invented values

*Done when:* every box above is ticked in the pull request with a test name, file path or metric beside it.
