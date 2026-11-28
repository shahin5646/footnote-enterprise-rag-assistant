# Footnote: Cited Q&A over SEC Filings

A RAG assistant over SEC 10-K and 10-Q filings that streams answers sentence by sentence after checking citations, printed page numbers, and numeric grounding against retrieved source text.

> **TODO (Confidentiality):** Confirm whether Driftwood Capital is fictional (e.g., *"Built for a fictional investment research firm, Driftwood Capital"*) or a real entity requiring permission to publish code and `docs/`.

**Stack:** FastAPI · LangGraph · PostgreSQL (`pgvector` + full-text search) · Redis · React · TypeScript

> **History:** Development history is kept private because early commits contained config and test data. This repo is a clean export of the final tree.

## Status and Demo

**Status:** In development. Offline checks and PR CI workflows exist; live deployment smoke testing, post-fix full quality evaluation, integration test re-verification on the current version, and live fallback model configuration remain pending. The last recorded full-pipeline baseline failed its faithfulness and numeric exactness gates.

![Cited NVIDIA Form 10-K answer with inline verification badge and source passage drawer](screenshots/chat-cited-answer.png)

![Safe abstention, out-of-corpus handling, investment-advice refusal, and out-of-scope redirect in Footnote](screenshots/idk-and-refusals.png)

<details>
<summary>More screenshots: sign-in gate and Langfuse trace scores</summary>

![Invite-only Driftwood Capital sign-in modal](screenshots/sign-in-modal.png)

![Langfuse trace view showing online evaluation scores for footnote-qa-stream](screenshots/langfuse-trace-scores.png)

</details>

**Live Demo:** [https://footnote-web-nr5v.onrender.com](https://footnote-web-nr5v.onrender.com) *(invite-only sign-in; free-tier API spins down after 15 min idle, so the first request takes ~1 minute — see [Deployment & Spend Guards](docs/deployment.md)).*

## Highlights

- **Hybrid retrieval + reranking:** Pairs `pgvector` dense search and Postgres FTS (RRF) with conditional subquery rewriting, Cohere `rerank-v3.5`, multi-filing merging, and table expansion.
- **Scoped SQL access & read guards:** `AccessScope` filters run inside Postgres `WHERE` clauses across retrieval, table expansion, cache hydration, and `/sources`; read paths use `footnote_reader` when `READ_DATABASE_URL` is set, falling back to `DATABASE_URL` with client-side write blocking.
- **Pre-stream grounding & conditional claim checks:** Deterministic checks validate citations, numbers/units, and fiscal-year labels before streaming; LLM claim verification runs on numeric or comparison sentences.
- **Three-tier caching:** Combines Redis exact caching, `pgvector` semantic caching with fail-closed equivalence checking, and Redis scoped chunk-ID evidence caching.
- **Offline CI replays & gate checks:** PR CI makes zero live LLM calls, running deterministic grounding replays, mocked `--replay --gate` threshold checks, security probes, and schema/refusal validation on [golden_v1.yaml](backend/evals/datasets/golden_v1.yaml) (`101` items: `71` dev / `30` heldout). Live mini-replay runs separately via a secret-guarded nightly workflow.

## My Role

Solo end-to-end project — conceived, designed, and built independently across the SEC EDGAR ingestion pipeline, partitioned Postgres/`pgvector` schema, FastAPI gateway, LangGraph retrieval and grounding workflow, evaluation harness, and React/TypeScript UI.

## Architecture

```mermaid
flowchart LR
  User["Analyst (React SPA)"] -->|Auth| SupaAuth["Supabase Auth"]
  User -->|SSE /chat/stream| API["FastAPI Gateway (Rate, Concurrency & Scope)"]
  API --> Redis[("Redis: Rate Limits, Exact & Evidence Cache")]
  API --> Graph["LangGraph RAG (Plan, Hybrid RRF, Rerank, Validate)"]
  Graph -->|Scoped Read SQL| PG[("Postgres + pgvector + FTS")]
  Graph --> Vendors["OpenAI LLM/Embeddings + Cohere Rerank"]
  Cron["30m Discovery Cron + Worker"] -->|Poll & Ingest| EDGAR["SEC EDGAR"]
  Cron --> PG
```

**Key architectural tradeoffs:**
- **Streaming latency vs. inline verification:** Waiting to verify numeric and comparison sentences before streaming protects faithfulness at the cost of delay. Earlier `n=15` dev measurements (not re-verified on current code) showed first-sentence `p95` rising from `3878.0 ms` pre-check to `5850.3 ms` post-check, already exceeding the `3 s` target beforehand.
- **Postgres FTS + `pgvector` over a separate search service:** Keeps dense vector search, full-text search, and relational data in one database to reduce operational services.
- **Partitioning and optional read-replica seam:** Chunks use `LIST (sector)` partitioning and read paths accept an optional `READ_DATABASE_URL` (`footnote_reader`), falling back to primary `DATABASE_URL` with client-side write blocking when unset.
- **Fail-closed fallback (`FALLBACK_CHAT_MODEL=None`):** No live fallback model is configured; hermetic fallback behavior is tested offline while live fallback validation remains pending.

## Results

*Measurements below come from project records across different code versions, settings, and sample sizes; not all figures are re-verified against checked-in logs.*

| Evaluation / Benchmark | Conditions & Sample Size | Measured Outcome | Status / Caveats |
|---|---|---|---|
| **Vector vs. Rerank** *(pre-current hybrid/cache)* | `25` filings (`6,591` chunks), `n=15` dev, strict matcher | Vector `26.7%` / `60.0%` / `80.0%` (R@1/3/5); `+ rerank-v3.5` `53.3%` / `80.0%` / `80.0%` | Isolated company rerank (`top_n=10`, `n=28`): `42.9%` R@5 / `57.1%` R@10 |
| **Graph baseline (`b18fd88`)** *(stale vs. current code)* | `golden_v1.1` dev (`n=29` answerable), `2` of `3` repeats | Faithfulness `0.6207`; numeric exactness `0.7069` mean (`0.6552` min); R@5 `41.38%`; `p50/p95 7905/13971 ms` | **FAIL** vs. `0.90/0.95` gates; Repeat 3 has no saved result (unconfirmed); post-change eval pending |
| **Judge calibration (`judge.v2.yaml`)** | Held-out (`n=24`: `16` err / `8` ok), `gpt-5.4-nano` | FP `1/16` (`6.2%`), FN `0/8` (`0.0%`), agree `23/24` (`95.8%`) | **Not independent** (authored alongside `judge.v2.yaml` & checks after dev review); 95% Wilson CIs `> 10%` |
| **Scale benchmark** | `240` filings (`40,800` chunks), Docker Postgres, `$0.00` | Idle top-5 query latency `p50=116.66` / `p95=179.35 ms`; concurrent ingest `p95=136.95 ms` | Used synthetic unit vectors locally, not real OpenAI embeddings |
| **Semantic cache tuning** | `1` seed (`n=5` paraphrases + `5` near-misses) | `5/5` paraphrase hits; `0/5` near-miss false hits (`$0.000361` est. list rates) | Very small check (`semantic_cache_check.py`, `0.72–0.90` + equiv check) |

> **TODO (Test counts):** Re-run backend (`ruff`, `pyright`, `pytest -m "not integration"`, `pytest -m security`, `pytest -m integration`) and frontend (`tsc --noEmit`, `lint`, `test`, `build`) suites together on one clean commit, then record the verified counts, commit SHA, and date.

## Limitations and Next Steps

- **Failed baseline gates & stale evals:** Re-run full live dev and held-out evaluations against current retrieval/grounding code (`b18fd88` predates current hybrid RRF wiring, subquery rewriting, Tier 2b evidence cache, and post-rerank expansion; `7` FTS `golden_v1.yaml` `split=heldout` items are disclosed as contaminated in [docs/decision-rag.md](docs/decision-rag.md)).
- **No live fallback model:** `FALLBACK_CHAT_MODEL` defaults to `None`; configure and validate a second model before production launch.
- **First-sentence latency:** Earlier `n=15` dev measurements (not re-verified on current code) put first-sentence `p95` at `3878.0 ms` before claim checks—already over `3 s`—and `5850.3 ms` with numeric/comparison checks enabled.
- **Scale & sync:** Recorded corpus has `25` 10-K filings (`240`-filing scale used synthetic local vectors); scheduled EDGAR discovery polls every 30 minutes.

## Quick Start

**Prerequisites:** Python `3.13+`, [`uv`](https://docs.astral.sh/uv/), Node `22+`, `pnpm`, Docker Desktop, a Supabase project (Postgres + Auth; see [supabase-setup.md](docs/guides/supabase-setup.md)), and OpenAI + Cohere API keys.

**Local Docker DB note:** [docker-compose.yml](docker-compose.yml) starts Redis (`6379`) and a `test-db` Postgres container (`5433`, `TEST_DATABASE_URL`), while app startup and migrations target `DATABASE_URL` (`ALEMBIC_DATABASE_URL`). Because [001_initial_schema.py](backend/migrations/versions/001_initial_schema.py) references Supabase `auth.users` and API auth verifies Supabase JWKS (`SUPABASE_URL`), running the full app solely against plain local Docker Postgres without a Supabase project (or the CI `auth.users` stub in [ci.yml](.github/workflows/ci.yml)) is **untested** here.

1. Start local Redis (`6379`) and test Postgres (`5433`) from the repo root, then copy `.env` templates **only if they do not exist** and fill in your Supabase, OpenAI, and Cohere settings:

```bash
# Git Bash / POSIX
docker compose up -d
[ -f backend/.env ] || cp backend/.env.example backend/.env
[ -f frontend/.env ] || cp frontend/.env.example frontend/.env
```

```powershell
# Windows PowerShell
docker compose up -d
if (!(Test-Path backend\.env)) { Copy-Item backend\.env.example backend\.env }
if (!(Test-Path frontend\.env)) { Copy-Item frontend\.env.example frontend\.env }
```

2. Install backend and frontend dependencies, verify `DATABASE_URL` / `ALEMBIC_DATABASE_URL` **before** running Alembic (it modifies the configured DB), and optionally fetch sample EDGAR filings (`$0.00`, edit `USER_AGENT` in `data/download.py` first):

```bash
uv --directory backend sync --frozen
pnpm --dir frontend install --frozen-lockfile
uv --directory backend run alembic upgrade head
uv run data/download.py   # optional sample SEC EDGAR download
```

3. Run long-lived services in **separate terminals** from the repo root:
- **Terminal 1 (API server):** `uv --directory backend run uvicorn app.main:app --reload`
- **Terminal 2 (Frontend SPA):** `pnpm --dir frontend dev`
- **Terminal 3 (Optional ingestion worker):** `uv --directory backend run python -m app.ingestion.worker`

4. Offline checks and Postgres integration tests (none rerun for this draft; integration tests require Postgres + `pgvector` on `TEST_DATABASE_URL`):

```bash
uv --directory backend run ruff check .
uv --directory backend run pyright
uv --directory backend run python scripts/ci_tier1_summary.py
uv --directory backend run pytest -m "not integration"
uv --directory backend run pytest -m security
uv --directory backend run pytest -m integration
pnpm --dir frontend exec tsc --noEmit
pnpm --dir frontend lint
pnpm --dir frontend test
pnpm --dir frontend build
```

**API costs:** Offline tests, CI scripts, and SEC downloads (`data/download.py`) cost `$0.00`. Live runs spend provider credits: `DAILY_SPEND_CAP_USD` (`$0.05`/day default) limits only non-cached `/chat/stream` OpenAI estimates, `SPEND_CEILING_USD` (`$0.10`/process) limits Cohere rerank, `--max-spend` limits OpenAI token tracking in `evals.run` (excluding embeddings/Cohere) and `--live` cache scripts, and ingestion has no built-in cap.

## Docs, Contact, and License

**Docs:** [Architecture](docs/architecture.md) · [Benchmarks & Caching](docs/benchmarks.md) · [Deployment & Spend Guards](docs/deployment.md) · [Runbooks](docs/runbooks/README.md) · [Backend Setup](docs/guides/backend-setup.md) · [Frontend Setup](docs/guides/frontend-setup.md) · [Supabase Setup](docs/guides/supabase-setup.md)

> **TODO (Contact):** Add preferred contact links (email, GitHub, LinkedIn).

> **TODO (License):** Add a root `LICENSE` only if you have rights to publish all code and `docs/` ([docs/LICENSE](docs/LICENSE) currently contains MIT; verify rights and placement before publishing).
