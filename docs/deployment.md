# Deployment Checklist, Read-DB Fallback, and Spend Guards

Operational configuration details moved out of the top-level `README.md`.

---

## 1. Read-Only Database Routing & Fallback Mechanics

Implemented across `backend/src/app/core/config.py`, `backend/src/app/db/engine.py`, and Alembic migration `backend/migrations/versions/007_read_login_role.py`:

- **When `READ_DATABASE_URL` is configured:** `async_read_database_url` routes `get_read_db` (`read_async_session_maker`) to `READ_DATABASE_URL`. When that connection uses the `footnote_reader` role (`007_read_login_role.py`), PostgreSQL enforces `default_transaction_read_only = on` at the database role level.
- **When `READ_DATABASE_URL` is unset:** `async_read_database_url` falls back to `settings.DATABASE_URL`. `read_engine` attaches a SQLAlchemy `before_cursor_execute` listener (`_enforce_read_engine_read_only` -> `assert_read_only_sql`) that rejects statements starting with `INSERT`, `UPDATE`, `DELETE`, `TRUNCATE`, `ALTER`, `DROP`, or `CREATE` on the client side (`db/engine.py` does not emit `SET TRANSACTION READ ONLY` itself).
- **Write vs. read route split (`backend/src/app/api/routes/chat.py`):** Pre-stream rate/spend/concurrency checks, user-turn persistence, and assistant-turn persistence open write sessions via `get_db` (`DATABASE_URL`), while retrieval, `/sources`, `/threads`, and read admin routes use `get_read_db`.

---

## 2. Per-Flag API Spend Guards

| Control / Flag | Location | Default | Exact Coverage | Excluded / Uncovered Calls |
|---|---|---|---|---|
| `DAILY_SPEND_CAP_USD` | `app.resilience.rate_limit.DailySpendLimiter` (`chat.py`) | `$0.05` / UTC day | Non-cached `/chat/stream` OpenAI token usage estimates (Redis counter; in-memory fallback resets on process restart) | Tier 1 Redis exact-cache hits, ingestion workers, `evals.run`, and Cohere rerank |
| `SPEND_CEILING_USD` | `app.retrieval.rerank` | `$0.10` per Python process | Cumulative Cohere Rerank search-unit guard (`$0.002` / search unit) inside a single process | Resets per new process; does not track OpenAI LLM or embedding calls |
| `--max-spend` (`evals.run`) | `backend/evals/run.py`, `evals/judge.py` (`SpendTracker`) | `None` (uncapped unless passed) | Cumulative OpenAI token tracking for generation, subquery rewriter, claim verifier, and judge | Query embeddings (`embed_query`) and Cohere rerank (counted in reported `cost_usd`, guarded only by `SPEND_CEILING_USD`) |
| `--max-spend` (`semantic_cache_check.py`) | `backend/scripts/semantic_cache_check.py` | Script flag | Combined OpenAI query embeddings and `--with-equiv` LLM equivalence checks | N/A |
| Ingestion & EDGAR scripts | `backend/src/app/ingestion/*.py`, `data/download.py` | None | `data/download.py` fetches public SEC filings at `$0.00` | Live chunk embedding (`ingestion/embed.py`) has **no** built-in USD spend cap |

---

## 3. Local Docker Compose vs. Supabase Auth

- [`docker-compose.yml`](../docker-compose.yml) runs local Redis (`6379`) and `test-db` (`pgvector/pgvector:pg16` on `5433`, mapped to `TEST_DATABASE_URL`), while API startup and Alembic target `DATABASE_URL` / `ALEMBIC_DATABASE_URL`.
- Initial migration `001_initial_schema.py` references `auth.users` and API auth validates tokens via Supabase JWKS (`SUPABASE_URL`). Running the full app locally solely on Docker Postgres without a Supabase project (or the CI `auth.users` stub in [`.github/workflows/ci.yml`](../.github/workflows/ci.yml)) has not been tested.

---

## 4. Render Deploy Checklist (`render.yaml`)

All `sync: false` environment variables in [`render.yaml`](../render.yaml) must be configured manually in the Render dashboard before launching (never committed to Git):

- **`footnote-api`:**
  - `ALLOWED_ORIGINS` *(critical: defaults to `http://localhost:5173` in `backend/src/app/core/config.py`; if unset or left on localhost, browser requests from the deployed SPA fail CORS)*
  - `DATABASE_URL`, `READ_DATABASE_URL` *(optional read replica / `footnote_reader` connection; falls back to `DATABASE_URL`)*
  - `SUPABASE_URL`, `SUPABASE_ANON_KEY`, `SUPABASE_SERVICE_ROLE_KEY`, `SUPABASE_JWT_SECRET`, `ALLOWED_EMAIL_DOMAINS`
  - `OPENAI_API_KEY`, `OPENAI_BASE_URL` *(optional gateway override; `assert_egress_allowed` restricts non-public data strictly to `api.openai.com`)*, `COHERE_API_KEY`
  - `LANGFUSE_PUBLIC_KEY`, `LANGFUSE_SECRET_KEY`, `LANGFUSE_HOST` *(optional tracing)*
- **`footnote-worker`:** `DATABASE_URL`, `OPENAI_API_KEY`, `OPENAI_BASE_URL`, `EDGAR_USER_AGENT`
- **`footnote-discovery`:** `DATABASE_URL`, `EDGAR_USER_AGENT`
- **`footnote-web`:** `VITE_API_BASE_URL` *(deployed `footnote-api` URL)*, `VITE_SUPABASE_URL`, `VITE_SUPABASE_ANON_KEY`

---

## 5. Free Demo (`render.free.yaml`)

[`render.free.yaml`](../render.free.yaml) deploys only `footnote-api` (`plan: free`) and `footnote-web` (static site), with no background worker or discovery cron and no `preDeployCommand` (Render Free web services do not support `preDeployCommand`, so run `uv run alembic upgrade head` manually before deploying).

Operational limits of the free demo setup:

- **15-minute idle spin-down:** Render Free web services spin down after 15 minutes of inactivity; the first request after idle takes about a minute while the container cold-starts.
- **Free Key Value / Redis volatility:** Free Key Value loses all cached/rate-limit data on restart. When `REDIS_URL=""` is used without Key Value, Tier 1 exact cache and Tier 2b evidence cache degrade to misses, while Tier 2 semantic cache (`pgvector` in Postgres) and in-process concurrency guard continue working.
- **Supabase inactivity pause:** Free-tier Supabase projects pause after inactivity and must be resumed before Postgres/Auth requests succeed.
- **Daily spend cap resets on restart:** Without persistent Redis, `DailySpendLimiter` (`DAILY_SPEND_CAP_USD`) falls back to in-memory `self._daily_usd` and resets to `$0.00` on every spin-down or restart (and free Key Value also loses counters on restart).
- **Balance floor / in-process spend guards without Redis:** There is no in-app prepaid-balance floor check in code. Without Redis, both `DailySpendLimiter` (`backend/src/app/resilience/rate_limit.py`) and Cohere `SPEND_CEILING_USD` (`backend/src/app/retrieval/rerank.py`) track spend only in process memory and reset on every restart.
- **Real cost limits:** Your prepaid provider API balances (OpenAI / Cohere) plus invite-only sign-in (`ALLOWED_EMAIL_DOMAINS` and provisioned `profiles` rows in `backend/src/app/auth/service.py`) are the actual cost controls.
- **Billing verification:** Render account requirements vary by workspace and resource type (card verification may still be required depending on account status).
- **Database connection on Render:** `DATABASE_URL` must use the Supabase **session pooler** string (port `5432`), because the direct host is IPv6-only.
- **Do not use the transaction pooler (port `6543`):** The app does not disable the `asyncpg` prepared-statement cache.
- **Database password encoding:** Passwords containing special characters must be percent-encoded in the connection string.
- **Access model:** Demo sign-in uses a provisioned recruiter demo account (`profiles` table + `ALLOWED_EMAIL_DOMAINS`), while unprovisioned accounts remain blocked by invite-only enforcement.
