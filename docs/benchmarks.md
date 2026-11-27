# Benchmarks, Evaluation Methodology, and Caching

Detailed retrieval, chunking, latency, judge calibration, load-test, and cache tuning records moved out of the top-level `README.md`.

> **Important caveats:** Measurements below span different commits, sample sizes, and configurations; not all figures are re-verified against checked-in logs or re-run after recent pipeline updates (`b18fd88` predates current hybrid RRF wiring, conditional subquery rewriting, Tier 2b evidence caching, and post-rerank table expansion). Known log discrepancies are noted inline.

---

## 1. Retrieval & Hosted Re-Ranker (`25` Filings / `6,591` Chunks, `n=15` Evaluable Dev)

Evaluated under the canonical strict accession+printed-page matcher (`evals/metrics.py`):

| Strategy | Settings | Recall@1 | Recall@3 | Recall@5 | Wrong-FY | Mean / p95 Latency | Decision |
|---|---|---|---|---:|---:|---|---|
| **Vector baseline (`9cbe7b0`)** | `text-embedding-3-small` (`1536d`), top-`5` | `4/15` (`26.7%`) | `9/15` (`60.0%`) | `12/15` (`80.0%`) | `13/15` | `122.5 ms` warm SQL avg | Baseline |
| **Hybrid RRF (`6997b8f`)** | Vector top-`5` + Postgres FTS top-`5`, `k=60` | `5/15` (`33.3%`) | `7/15` (`46.7%`) | `12/15` (`80.0%`) | `11/15` | — | Not adopted (`R@3` regressed) |
| **Vector + Cohere `rerank-v3.5` (`2892fab`)** | Vector top-`20` w/ breadcrumb header (`FYxxxx`) | **`8/15` (`53.3%`)** | **`12/15` (`80.0%`)** | **`12/15` (`80.0%`)** | **`6/15`** | `587.0 ms` / `838.4 ms` | **Adopted** (`$0.084` est. list at `$0.002/call`) |
| **Controlled company-isolated rerank `top_n=10` (`n=28`)** | Company-isolated vector top-`20` -> `rerank-v3.5` | `9/28` (`32.1%`) | `11/28` (`39.3%`) | `12/28` (`42.9%`) | — | `R@10 = 16/28 (57.1%)` | **Adopted** over `top_n=5` (`R@10 42.9%`) |

- `text-embedding-3-small` (`1536`-dim) achieved `14/15` (`93.3%`) candidate pool recall@20; multi-model comparison against `text-embedding-3-large` and Cohere embeddings remains deferred per [`todo.md`](todo.md).

---

## 2. Chunk Size (`v1` vs. `v2`) & Local Docker Scale (`240` Filings)

| Experiment | Settings | Chunks | Outcome |
|---|---|---|---|
| **Chunker v1 (Adopted default)** | `500–800` tokens (`3,200` chars max), table-aware + breadcrumb headers, `25` filings | `6,591` | Median `787` chars (~`197` tok), p90 `2,340` chars, `100.0%` page continuity (`25/25`) |
| **Chunker v2 (Aborted experiment)** | `300–500` tokens (`2,000` chars max), `9` pilot filings, omitted breadcrumb headers | `2,912` *(deleted)* | **Inconclusive** (header omission confounded size; `v1` retained; `$0.010505` est. list rate at `$0.02/1M` across `525,231` tokens) |
| **Local Docker Scale ([m5_docker_scale_bench.log](evidence/m5_docker_scale_bench.log))** | `240` filings (`12` companies, `4` partitions), synthetic unit vectors, `$0.00` | `40,800` (`485.99 MB`) | Idle top-5 query latency `p50=116.66 ms` / `p95=179.35 ms`; concurrent 3-filing ingest `p95=136.95 ms`; canary `32/32 (100%)` |

---

## 3. Claim-Check Latency (`n=15` Dev, `K=5`) & Fallback Status

| Check / Layer | Configuration | Measured Result | Status |
|---|---|---|---|
| **Pre-claim first sentence** | Vector + stream generator without `verify_claim_support` | `p50=1622.0 ms`, `p95=3878.0 ms` | Exceeded `3 s` target even before claim checks |
| **Post-claim first sentence** | `verify_claim_support` (`claim_check.v1.yaml`) on numeric/comparison sentences | `p50=3218.4 ms`, `p95=5850.3 ms`, `claim_support=15/16 (93.8%)` | Latency stays above `3 s` (`D1` in [`industry-plan.md`](industry-plan.md)); `K=10` paired reached `6/6 (100%)` |
| **Fallback ladder** | Primary -> `FALLBACK_CHAT_MODEL` -> `safe_mode` | Hermetic fallback (`test_fallback_passes_golden_set`): `1.0` faith / `1.0` num | Live `FALLBACK_CHAT_MODEL=None` (fail closed; live fallback validation pending) |

---

## 4. Evaluation & Judge Calibration Methodology

- **Fixed gates (never relaxed):** Judge calibration requires `false_pass_rate <= 10.0%`, `false_fail_rate <= 10.0%`, and `agreement_rate >= 80.0%` on **Judge-only** (pure LLM judge + verbatim quote check), verified separately from **Pipeline** (LLM judge + deterministic checks combined offline via `--cache-only` at `$0.00`).
- **Tuned dev vs. non-independent held-out disclosure:** Because `judge.v2.yaml` was revised from failure analysis on the 50-item dev set (`backend/evals/judge_planted.jsonl`), any `v2` dev score is reported as **dev set, tuned**. The **24-item** held-out set (`backend/evals/judge_planted_heldout.jsonl`: `8` valid / `16` planted errors) was authored in the same pass after reviewing dev failures, so it is **not independent**.
- **Wilson confidence intervals:** Every rate carries raw fractions and 95% Wilson CIs because small denominators (`n=16` valid dev / `n=8` valid held-out) create wide intervals exceeding `10%`.
- **Deterministic grounding fix (`numbers.py`):** Analysis on `JP20` (`"up 25%"` vs. `"2025"`) removed substring fallback (`norm in combined_passages`), restricting numeric matching strictly to extracted full numeric tokens (`normalized_passage_nums`).
- **Disk judge cache:** Raw judge outputs are cached under `backend/evals/results/judge_cache/` (gitignored) keyed by `(model_id, prompt_version, item_hash)`. Spend tracking uses list-price estimates in `backend/evals/judge.py`.

### Judge Calibration Results (`gpt-5.4-nano-2026-03-17`, `judge.v2.yaml`)

| Split | Mode | False Pass (`<=10%`) | False Fail (`<=10%`) | Agreement (`>=80%`) | Quote Verified |
|---|---|---|---|---|---|
| `dev` (`n=53`, `JP01–JP53`, **tuned**) | **Judge-only** | `2/34 = 5.9%` (`1.6%–19.1%` CI) — *CI > 10%* | `0/19 = 0.0%` (`0.0%–16.8%` CI) — *CI > 10%* | `51/53 = 96.2%` (`87.2%–99.0%` CI) | `100.0%` |
| `dev` (`n=53`, `JP01–JP53`, **tuned**) | **Pipeline** | `0/34 = 0.0%` (`0.0%–10.2%` CI) — *CI > 10%* | `0/19 = 0.0%` (`0.0%–16.8%` CI) — *CI > 10%* | `53/53 = 100.0%` (`93.2%–100.0%` CI) | `100.0%` |
| `heldout` (`n=24`, **non-independent**) | **Judge-only** | `1/16 = 6.2%` (`1.1%–28.3%` CI) — *CI > 10%* | `0/8 = 0.0%` (`0.0%–32.4%` CI) — *CI > 10%* | `23/24 = 95.8%` (`79.8%–99.3%` CI) | `100.0%` |
| `heldout` (`n=24`, **non-independent**) | **Pipeline** | `0/16 = 0.0%` (`0.0%–19.4%` CI) — *CI > 10%* | `0/8 = 0.0%` (`0.0%–32.4%` CI) — *CI > 10%* | `24/24 = 100.0%` (`86.2%–100.0%` CI) | `100.0%` |

*(50 dev + 24 held-out run estimated `$0.0193` at OpenAI list rates via `SpendTracker`; adding `JP51–JP53` added `$0.001159` est. across `3` live calls with `50` cache hits.)*

---

## 5. Graph-Wired `dev` Re-Baseline (`golden_v1.1`, `b18fd88`, `dirty=False`)

Measured via `evals/run.py --dataset golden_v1 --split dev --mode full --retrieval-method graph --prompt-version v3 --judge --only-answerable` (`n=29` answerable dev questions, `0` held-out touched). **2 of 3 planned repeats completed (Repeat 3 has no saved result or completed log; available project records conflict / do not establish what happened).**

| Run | R@1 | R@3 | R@5 | Faith (all) | Faith (non-IDK) | Num Exact | Golden Facts | Withheld | IDK | WrongFY | Est. Cost USD | p50 / p95 ms |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| **Repeat 1** | `0.3103` | `0.3793` | `0.4138` | `0.6207` | `0.7826` (`23/29`) | `0.6552` | `0.4074` (`11/27`) | `4/29` (`13.8%`) | `6/29` (`20.7%`) | `4` | `$0.175260` | `7893` / `14480` |
| **Repeat 2** | `0.3103` | `0.3793` | `0.4138` | `0.6207` | `0.6800` (`25/29`) | `0.7586` | `0.4444` (`12/27`) | `4/29` (`13.8%`) | `4/29` (`13.8%`) | `4` | `$0.182888` | `7917` / `13462` |
| **Mean (`n=2`)** | `0.3103` | `0.3793` | `0.4138` | `0.6207` | `0.7313` | `0.7069` | `0.4259` | `13.8%` | `17.2%` | `4.0` | `$0.179074` | `7905` / `13971` |
| **Min..Max** | `0.3103..0.3103` | `0.3793..0.3793` | `0.4138..0.4138` | `0.6207..0.6207` | `0.6800..0.7826` | `0.6552..0.7586` | `0.4074..0.4444` | `13.8%..13.8%` | `13.8%..20.7%` | `4..4` | `$0.175260..$0.182888` | `7893..7917` / `13462..14480` |

- **Gate status vs. `GATE_THRESHOLDS`:** `faithfulness` (`0.6207 < 0.90` -> **FAIL**), `numeric_exactness` (`worst 0.6552 < 0.95` -> **FAIL**).
- **Deterministic out-of-scope refusal (`golden_v1.1`):** `26/26` (`100.0%`) `dev` `out_of_scope` queries refused at `analyze` (`$0.00`).
- **Live CI gate negative control (`broken_live_test` prompt):** Running `evals.run --dataset golden_v1 --split dev --mode full --limit 3 --prompt-version broken_live_test --gate` (`G01, G03, G04`) failed cleanly with `exit_code=1` on both pre-migration (`faithfulness 0.889 < 0.900; numeric_exactness 0.667 < 0.950`, [`m4_broken_prompt_gate.log`](evidence/m4_broken_prompt_gate.log)) and migrated LangChain code (`faithfulness 0.750 < 0.900; numeric_exactness 0.333 < 0.950`, [`m4_migrated_broken_prompt_gate.log`](evidence/m4_migrated_broken_prompt_gate.log)).
- *Pre-wiring M4 standalone runs (`0.737` / `0.526` faithfulness) and all `_dirty` result JSONs are superseded / provisional.*

---

## 6. Load, Partitioning, Optimization & Resilience Benchmarks (`$0.00` Local Docker)

> **Reconciliation conflicts carried from prior records:** Prior README summaries differ from the checked-in logs: e2e `p95` was reported as `584.78 ms` vs. `544.53 ms` in [`m7_load_and_partition_bench.log`](evidence/m7_load_and_partition_bench.log), and resilience exercise timestamps read `01:35:51Z` vs. `01:41:55Z` in [`m7_resilience_exercises.log`](evidence/m7_resilience_exercises.log). Treat un-reconciled figures cautiously until re-run on one clean commit.

- **Partitioning (`6,000` seeded chunks across 4 sector partitions):** `LIST (sector='Technology')` FTS `p50=0.56 ms` / `p95=0.79 ms` vs. unpartitioned mirror `p50=0.60 ms` / `p95=0.86 ms`; primary `p50=3.40 ms` / `p95=4.60 ms` vs. `get_read_db` `p50=3.48 ms` / `p95=4.11 ms` (`READ_DATABASE_URL` not enabled).
- **20-User simulated load test (`n=200` reqs, preset `40.0%` repeat rate, simulated `15 ms` LLM, Docker Postgres + Redis):** `3.82 s` wall (`52.39 req/s`), `0` errors, `72/200` (`36.00%`) exact cache hits, modeled `$0.6940 -> $0.4442` (`36.00%` modeled LLM reduction assuming `$0.00347/req`), e2e `p50=400.03 ms` / `p95=584.78 ms` / `p99=656.20 ms` (see log conflict above), slowest stage `retrieve` (`p95=122.75 ms`).
- **Stage optimizations:**
  - Exact Redis cache (`AnswerCacheService`): `0%` -> `36.00%` hit rate on simulated `40%` repeat workload.
  - Strict SQL ticker narrowing (`narrow_scope_for_subquery`): single-search FTS `19.0% @10` (`4/21`) -> planner FTS `33.3% @10` (`7/21`, overlapping CIs).
  - Deterministic zero-LLM `analyze_question` router: `p50=0.11 ms`, `p95=0.21 ms` (`$0.00`, `21/23` exact `multi_filing` plans).
- **Resilience exercises ([m7_resilience_exercises.log](evidence/m7_resilience_exercises.log)):** Kill switch (`KILL_SWITCH_SAFE_MODE`) blocked LLM calls and streamed `NoticeEvent(safe_mode)` + `DoneEvent(mode="safe")`; prompt/cache rollback (`CACHE_PROMPT_VERSION=v1`) immediately bypassed `v2` cache entries.

---

## 7. Three-Tier Caching & Semantic Cache Tuning

1. **Tier 1 — Exact cache (`lookup_exact`, Redis, `EXACT_CACHE_TTL_SECONDS = 3600`):** Runs first (`0` `embed_query` calls on hit) and serves validated cached responses even when `DailySpendLimiter` (`DAILY_SPEND_CAP_USD`) is exhausted; misses still fail closed with HTTP `429`.
2. **Tier 2 — 2-Stage Semantic cache (`lookup_semantic`, pgvector HNSW `answer_cache`, `SEMANTIC_CACHE_TTL_SECONDS = 86400`, `CACHE_INDEX_VERSION = "idx_v3"`):** Queries top-`3` candidates filtered in SQL by `is_valid`, `coverage_hash`, `resolved_companies`, `resolved_fiscal_years`, `resolved_filing_types`, `index_version`, `prompt_version`, `model_version`, and TTL under Postgres RLS (`008_semantic_cache_forms_ttl`):
   - `sim >= 0.90`: direct cache hit.
   - `0.72 <= sim < 0.90` (`SEMANTIC_CACHE_EQUIV_ENABLED = True`): fail-closed `check_question_equivalence` (`cache_equiv.v1.yaml`) sends only `(incoming_question, cached_question)` — zero filing text — rejecting broad/adjacent misses.
3. **Tier 2b — Scoped Evidence Cache (`lookup_evidence`, Redis, `TIER2B_EVIDENCE_CACHE_TTL_SECONDS = 3600`):** Keyed by `coverage_hash`, `ticker`, `fiscal_year`, `filing_types`, `index_version`, and pre-rewrite `SubQuery`. On hit, skips `subquery_rewrite`, vector/FTS search, and Cohere reranking, re-fetching `Chunk` rows through `chunks_by_ids_scoped` (`Filing.status == 'ready'`, `withdrawn_at IS NULL`). On miss, runs conditional `subquery_rewrite` -> Hybrid RRF (`k=60`, top-`20`/target) -> per-sub-query Cohere rerank -> per-target balance (`max_chunks=10`) -> post-rerank `expand_table_parts` -> post-rerank `4,000`-token `assemble_context` budget.
4. **Corpus-aware filing-type resolution:** Explicit `annual`/`10-K` or `quarterly`/`10-Q` hints restrict forms deterministically; unspecified prompts resolve to the sole ready form when only one exists (`("10-K",)` on the current 25-filing corpus), staying strictly isolated once mixed `10-K`/`10-Q` filings coexist.

### Semantic Cache Tuning (`backend/scripts/semantic_cache_check.py`)

Evaluated live against OpenAI `text-embedding-3-small`, `gpt-5.4-nano-2026-03-17`, Docker Postgres pgvector HNSW, and Redis (`--live --with-equiv --max-spend 0.05`, `11` embed calls + `6` gray-zone equivalence checks = `$0.000361` est. OpenAI list rates). Achieved **`5/5` (`100%`)** paraphrase hits and **`0/5` (`0%`)** near-miss false hits on `1` seed question:

| Query Label | Outcome | Layer | Cosine Sim | Scope | Latency (ms) | Est. Embed Cost |
|---|---|---|---:|---|---:|---:|
| Baseline (`NVDA FY2024 export controls`) | MISS (seed) | store | `1.0000` | seed | `1462.15` | `$0.000001` |
| Exact repeat | HIT | exact | `1.0000` | exact | `2.60` | `$0.000000` |
| Paraphrase 1 | HIT | semantic | `0.8787` | match | `2699.45` | `$0.000000` |
| Paraphrase 2 | HIT | semantic | `0.8407` | match | `2119.36` | `$0.000000` |
| Paraphrase 3 | HIT | semantic | `0.8970` | match | `1961.44` | `$0.000000` |
| Paraphrase 4 (unspecified form) | HIT | semantic | `0.7501` | match | `2005.44` | `$0.000001` |
| Paraphrase 5 | HIT | semantic | `0.9245` | match | `1288.71` | `$0.000000` |
| Near-miss 1 (FY2023) | MISS | - | `0.9704` | `fy:(2023,)!=(2024,)` | `1739.50` | `$0.000000` |
| Near-miss 2 (Amazon) | MISS | - | `0.7534` | `ticker:('AMZN',)!=('NVDA',)` | `764.29` | `$0.000000` |
| Near-miss 3 (Supply chain) | MISS | - | `0.7959` | match | `2019.34` | `$0.000000` |
| Near-miss 4 (China rev %) | MISS | - | `0.6766` | match | `798.75` | `$0.000000` |
| Near-miss 5 (Geopolitics) | MISS | - | `0.8794` | match | `2120.76` | `$0.000000` |

Single-threshold sweep without the 2-stage equivalence gate (`Geopolitics` at `0.8794` forces a precision/recall tradeoff):

| Threshold | Same-Scope Paraphrase Hits | Same-Scope Near-Miss False Hits |
|---:|---:|---:|
| `0.82`–`0.84` | `4/5` | `1/3` |
| `0.85` | `3/5` | `1/3` |
| `0.88` | `2/5` | `0/3` |
| `0.90`–`0.92` | `1/5` | `0/3` |
| `0.93`–`0.96` | `0/5` | `0/3` |

*(Free offline smoke check: `uv --directory backend run python scripts/semantic_cache_check.py --offline --with-equiv`.)*
