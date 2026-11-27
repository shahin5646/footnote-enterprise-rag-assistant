# Footnote: Industry Edition Plan

The Industry edition is the same assistant run company-wide, "with permissions, freshness and cost under control". This plan turns each Industry criterion into a milestone with a check that can fail and a number you can put on a resume. It builds on `architecture.md`, which describes the system; this file says what to build, in what order, and how to prove it.

## 1. What "done" proves

| Industry criterion | Built in | Evidence you record |
|---|---|---|
| Live connector with incremental sync | M5 | Time from a new filing appearing on EDGAR to answerable; only that filing is re-chunked and re-embedded |
| Access control enforced at retrieval | M3 | Zero leaks across N generated probes (ticker × restricted user × retrieval path) |
| Index partitioned by department, replicas | M7 | Query latency with and without partitions at 300 filings, and with and without a read replica if one is enabled (see section 2) |
| Semantic cache and per-user rate limits | M7 | Cache hit rate, false-hit rate on near-miss pairs, spend reduction on a replayed workload |
| Multi-document (graph) retrieval | M6 | Accuracy on multi-filing questions versus the single-search baseline |
| Continuous evaluation and a weak-answer dashboard | M8 | Nightly faithfulness trend, release gate, thumbs-down dashboard |

Resume bullets the finished project can honestly support (fill in the measured values):

- Deployed a permission-aware RAG assistant over **N** SEC filings with incremental EDGAR sync; a new filing is answerable within **X** minutes and only that filing is re-processed.
- Cut p95 answer latency to **X** s at 20 concurrent users and LLM spend by **Y%** on a replayed workload with a semantic cache (repeat rate **R%**, false-hit rate **F%**).
- Ran a regression suite of **Q** questions on every change and nightly, holding faithfulness above **Z** and numeric exactness above **W**; zero coverage leaks across **P** generated probes.

## 2. Decisions made for you

These were open. Change any of them and the plan adjusts.

| Decision | Choice | Why |
|---|---|---|
| Streaming | **Sentence-by-sentence validated streaming**, built in M3. Each sentence must carry a citation and pass the number checks before it is sent; a failed later sentence withholds the rest | The spec asks for streamed answers, and nothing unverified is shown. First answer text under 3 s becomes honest. The score on the golden set counts withheld answers as failures |
| BM25 | **Keep Postgres full-text and call it keyword search**, plus a measured experiment in M2: run an offline BM25 (`rank_bm25`) against it on the golden set. Switch only if BM25's recall@10 is at least 3 points higher | Decide by measurement, and the resume claim matches what runs |
| Evaluation library | RAGAS for faithfulness and answer relevancy; programmatic checks for numbers, citations, refusals and leaks | Matches the spec's "RAGAS evaluation" and keeps judge-free checks where possible |
| Tracing | Langfuse (hosted), from M0 | Matches the spec's "Eval + traces" and costs little |
| Read replicas | Code routes read-only retrieval via `READ_DATABASE_URL` from M2. **Enable a Supabase replica for the M7 load test only if your plan allows**, and report p95 with and without it | The spec lists replicas. Claim it only if measured |
| Redis | Render Key Value for rate limits, exact cache and the concurrency guard; the semantic cache and job queue stay in Postgres | Redis is in the spec's stack and fits counters |
| Partitioning | List-partition `chunks` by sector (M7) | Cheap to build; benchmark it honestly, even if the result is "no difference" |
| PDF/Markdown upload | Replaced by an admin "ingest this accession" command | The corpus is EDGAR HTML, so upload would serve nothing |
| Coverage "sync" | Coverage is a table managed by admin script or endpoint, loaded per request | SEC has no source permissions to sync from, so don't claim sync |
| Test Asyncio Mode | **asyncio_mode = "auto"** in `pyproject.toml` | Automatically treats async test functions and fixtures as asyncio tests without requiring repetitive `@pytest.mark.asyncio` decorators on every test function, ensuring uniform event loop scoping |
| CI Enforcement | **CI is advisory until branch protection exists** | The repository is PUBLIC on the GitHub Free plan (dated 2026-11-24 amendment; previously private). Branch protection rules and required status checks can be enabled for public repositories on GitHub Free. Automated CI runs on all pushes and PRs; branch protection enforcement pending owner configuration before production traffic. | Project Maintainer |

## 3. Milestones

Sizes are rough for one person working full time: **S** about 1–2 days, **M** 3–5 days, **L** about 1–2 weeks. Re-estimate after M1. Everything through M4 is the Student edition plus the trust features.

### Foundation (Student edition and more)

**M0: Thin slice and baseline (M)**
- Repo scaffold, CI (lint, types, tests), Alembic migration, `AccessScope` plumbing from the first commit, Langfuse trace.
- One filing (Apple FY2025) end to end: simple parse, chunk, embed, scoped vector search, one-step generation, citations from metadata.
- Golden set v0 (**30 questions**) and the **vector-only baseline**, plus a **full-context baseline** on the single-filing questions (the whole filing in the prompt; record correctness, latency and cost per question) and a `docs/decision-rag.md` deliverable that records the numbers and the decision. <!-- from production checklist -->
- *Done when:* the smoke eval runs in CI and prints recall@k and a first faithfulness number.

**Checklist additions to M0** <!-- from production checklist -->
- Commit the project profile, scope statement with exact refusal texts and risk levels (`architecture.md` §1a, §1b). *Done when:* both sections exist and carry an owner and date (owner TBD: owner?). *Evidence:* the sections themselves.
- Golden set v0 uses the row template and starts the scenario matrix (`architecture.md` §11a). *Done when:* v0 is a versioned file whose rows carry `type`, `risk`, `scenario` and `dev/held-out`. *Evidence:* the file.
- Full-context baseline and `docs/decision-rag.md`. *Done when:* the file holds the baseline score and cost, the decision on whether RAG is needed, and the five tests from the checklist (corpus size, change rate, query volume, access and citations, speed). Context window and prices are TBD: owner? until checked in vendor documentation. *Evidence:* `docs/decision-rag.md`.

**M1: Parser and ingestion (L)**
- Page splitting, printed page numbers, table rows, `Item` sections, table-aware chunking, atomic publish (`processing` then `ready`), `ingest` CLI keyed by accession and content hash.
- Content-hash skip: if a filing is already ready and its `content_hash` matches the source file hash, skip re-ingestion and re-embedding entirely; re-ingestion is triggered only if content changes or forced.
- *Done when:* all 25 pilot filings ingest; printed pages rise by one on at least 95% of pages per filing; fixture tests pass for all five companies; re-running ingest changes nothing.

**Checklist additions to M1** <!-- from production checklist -->
- Deterministic chunk ids, rejection of chunks missing metadata, vector versioning in the index name (`architecture.md` §7a). *Done when:* `test_chunk_ids_deterministic`, `test_chunk_missing_metadata_rejected` and `test_vector_version_isolation` pass. *Evidence:* test results.
- Review the 20 hardest pages (one note per company layout) and 50 chunks. *Done when:* the notes file exists. *Evidence:* the file path (TBD: owner?).
- Chunk-size comparison: the default stays 500–800 tokens; measure against 300–500. *(Note: setting MAX_CHUNK_CHARS = 3200 near ~800 tokens (at 4.0 chars/token) with whitespace fallback in M0.4 keeps three natural disclosure sections whole under 800 tokens—specifically Page 5 Item 1A overview, Page 34 Note 1 accounting policies, and Page 46 Note 10 contingencies—preventing artificial fragmentation into trailing 50-token snippets)*. *Done when:* a results table shows recall@k for both on the golden set; the default changes only if the other wins. *Evidence:* the table.
- Hidden content excluded, including the inline-XBRL header. *Done when:* `test_hidden_xbrl_header_not_ingested` passes on one fixture per company. *Evidence:* test result.
- Early vs late chunking runs only if failure labels show lost context (decision rule, `architecture.md` §7a). *Done when:* either the failure labels show no lost-context failures (recorded) or the benchmark table is filled. *Evidence:* the labels or the table.

**M2: Retrieval (M)**
- Hybrid search with the single scope filter, RRF, hosted re-ranker, relevance threshold, table-part expansion, final scope re-check.
- Keyword experiment (see section 2).
- *Done when:* a results table shows recall@k for vector-only, hybrid, and hybrid plus re-ranking. Each addition stays only if it beats the previous row.

**Checklist additions to M2** <!-- from production checklist -->
- Embedding shortlist of 2–4 models (TBD: owner?) and one prefix wrapper. *Done when:* a recall table backs the model choice and every embedding call uses the wrapper. *Evidence:* the table and a test.
- Dedupe, context token budget, shuffle-stability test, threshold calibration, re-ranker latency and fallback logging (`architecture.md` §8a). *Done when:* `test_dedupe`, `test_context_within_token_budget` and `test_shuffle_stability` pass and the calibration and re-ranker tables exist. *Evidence:* test results and tables.
- Kept passages stay at 8–12; measure against 3–8. *Done when:* a table shows recall and faithfulness for both. *Evidence:* the table.
- Permission probe on the re-ranker input; access-change time limit test (limit TBD: owner?). *Done when:* `test_probe_reranker_input` and `test_acl_change_within_limit` pass. *Evidence:* test results.
- Log the original and the rewritten question per request. *Done when:* a trace shows both. *Evidence:* a trace id.

**M3: Graph, grounding and coverage (L)**
- LangGraph flow (analyze, retrieve, generate with validation), fiscal-year resolution, **sentence-by-sentence validated streaming** (sentence splitter, stream validator, one silent retry only while nothing has been shown), citation and number checks, fixed refusal and "don't know" messages.
- Auth (invite-only), coverage tables, generated leak probes per retrieval path.
- *Done when:* leak probes are green (record N), the validator rejects each of three planted errors (missing citation, number not in the cited text, wrong fiscal-year label) on the first and on a later sentence, and first answer text arrives under 3 s.

**Checklist additions to M3** <!-- from production checklist -->
- Input-side scope check before retrieval (`architecture.md` §5a) and the fixed refusal texts. *Done when:* the out-of-scope set meets the refusal threshold, the false-block threshold holds, and refusals make zero retrieval calls. *Evidence:* eval report and trace test.
- Answer contract, pinned model version, temperature and maximum output length in config, tagged prompt blocks, handling of conflicting, ambiguous and hostile-document cases (`architecture.md` §6a). *Done when:* each failure case has a passing golden question. *Evidence:* eval report.
- **Claim-support check inside the sentence loop** for numeric and comparison claims. *Done when:* `test_claim_support_rejects_wrong_claim_with_correct_number` passes and first-sentence p95 is reported with and without the check against the 3-second target; if it misses, record it as open decision D1. *Evidence:* the latency table.
- Retry policy wrapper and the three retry tests (`architecture.md` §9a). *Done when:* `test_retries_on_503_then_succeeds`, `test_no_retry_on_400` and `test_deadline_respected` pass. *Evidence:* CI run.
- Stream contract additions (`refusal`, `clarify`, `notice.kind`, `done.mode`). *Done when:* the backend and frontend types match and a contract test parses each event. *Evidence:* test result.
- Part B items B1–B4, B7–B10 (`architecture.md` §17). *Done when:* each listed test passes. *Evidence:* test results.
- Attack sets, one table of block messages, the egress function and `test_restricted_sample_never_in_outbound_payloads` (`architecture.md` §8b). *Done when:* the test passes and the attack report shows no bypass; egress table cells are TBD: owner? until decided. *Evidence:* test result and report.

**M4: Frontend, deployment, golden set v1 (L)**
- Chat UI with status steps, citation chips and source panel, "don't know" and error states, thumbs up and down.
- Deploy backend and frontend to Render, with Supabase.
- Golden set v1 (60 or more questions, including held-out and coverage cases) and the CI gate.
- *Done when:* a live URL works end to end, the gate fails a deliberately broken prompt, and the README has the first results table. **This is the Student-edition checkpoint.**

**Checklist additions to M4** <!-- from production checklist -->
- **Judge validation before the gate is trusted:** 50 human-labelled items, 30 or more planted errors, false-pass and false-fail rates, quoted-support check (`architecture.md` §11a). *Done when:* the eval command prints both error rates and the gate fails if either is above target. *Evidence:* `evals/judge_planted.jsonl` and a run.
- Scenario matrix complete (out-of-scope 20 or more, follow-ups, ambiguous, edge, dependency failure) and failure labels (data, retrieval, generation, permission). *Done when:* every scenario row has a question and the report shows labels. *Evidence:* the dataset file and report.
- Normal-operating baseline recorded (latency, tokens, cost per request, refusal rate, score spread). *Done when:* the numbers are in the README with their settings. *Evidence:* README.
- Per-request online checks (schema, citations, refusal flag, personal data) and the `attach_score` wrapper. *Done when:* scores appear on traces. *Evidence:* a trace.
- Append-only audit log (`architecture.md` §8b). *Done when:* `test_audit_log_is_append_only` passes. *Evidence:* test result.
- Frontend UI rules and their tests (`frontend/AGENTS.md`, "Checklist UI rules"). *Done when:* `pnpm test` passes. *Evidence:* CI run.
- Chat retention, history limit and delete (decision Q5 pending). *Done when:* values are decided and tested, or the delete UI is documented as not built. *Evidence:* decision recorded in section 7.

### Industry features

**M5: Live ingestion at scale (M)**
- EDGAR discovery job (Render cron every 30 minutes), a Postgres job queue claimed with `FOR UPDATE SKIP LOCKED`, a worker service, bounded retries and a dead-letter state, cache invalidation hook.
- Grow the corpus to **200–300 filings** (add 10-Qs and more companies with the download script).
- *Done when:* publishing a test filing (or deleting one and letting discovery re-find it) makes it answerable within the target, only that filing's chunks are rewritten (show row counts and embedding calls), and ingestion load doesn't change live p95 (measure both).
- Add `answer_cache`, `ingestion_jobs` and Redis to the schema and compose file here if not already present.
- *Check first:* chunk and vector storage at this size against your Supabase plan limits. A rough estimate is 40,000–50,000 chunks, which at 1,536 dimensions may exceed a free-tier database; reduced dimensions or a paid plan fixes it.

**Checklist additions to M5** <!-- from production checklist -->
- Filing withdrawal and supersession path, including 10-K/A (`architecture.md` §8b). *Done when:* `test_withdrawn_filing_returns_zero_hits` passes through index, caches and logs. *Evidence:* test result.
- Canary set (30–100 pairs) runs after every ingestion (`architecture.md` §12a). *Done when:* a canary run follows a test ingestion and its tolerance is set (TBD: owner?). *Evidence:* run record.
- Ingestion failure alert. *Done when:* a failed test job raises the alert. *Evidence:* alert record.

**M6: Multi-filing questions (M)**
- Planner splits a question into company × fiscal-year sub-queries; LangGraph `Send` runs them in parallel; a merge step checks that every requested company and year has evidence and says what is missing.
- Optional within M6: section-by-section comparison across years for "what changed" questions. Without it, such answers can miss removed language, and the eval must say so.
- Add 20 or more multi-filing questions to the golden set.
- *Done when:* accuracy on those questions beats the single-search baseline by a margin larger than the run-to-run noise.

**Checklist additions to M6** <!-- from production checklist -->
- Trajectory evaluation (B12): score whether the planner chose the right company × fiscal-year sub-queries, plus steps and cost per question. *Done when:* a scenario set includes tool-failure cases and a report exists. *Evidence:* the report.
- A partial multi-filing answer is never presented as complete (B9). *Done when:* `test_partial_multifiling_not_complete` passes. *Evidence:* test result.
- Plan size, token and time caps (B3, B4, B7). *Done when:* each cap has a test, including `test_forced_loop_stops_at_cap`. *Evidence:* test results.

**M7: Cost and load (L)**
- Exact-match cache, then a **semantic cache** keyed on scope hash, resolved companies, fiscal years and query embedding, with a strict similarity threshold and invalidation on new filings or thumbs-down.
- Per-user rate limits with `429` and `Retry-After`; a global concurrency guard on LLM and re-ranker calls.
- List partitioning by sector with per-partition indexes; benchmark before and after. If a read replica is enabled, benchmark with and without it.
- Load test with 20 concurrent users.
- *Done when:* the semantic cache's false-hit rate is measured on near-miss pairs (for example "Apple FY2023" versus "Apple FY2024") and is near zero at the chosen threshold, otherwise it stays off and the resume bullet drops it. Record hit rate, spend reduction on a replayed workload (state its repeat rate), and p95 at 20 users.

**Checklist additions to M7** <!-- from production checklist -->
- Cache key with index, prompt and model versions; eval runs bypass the cache; hit and miss rate per layer (`architecture.md` §9). *Done when:* `test_eval_bypasses_cache` and a version-change miss test pass and per-layer rates are on the dashboard. *Evidence:* test results and dashboard.
- Fallback ladder, graceful degradation, kill switch and rollback (`architecture.md` §9a). *Done when:* `test_primary_down_uses_fallback`, `test_all_models_down_gives_safe_mode` and `test_fallback_passes_golden_set` pass, the quality gap is recorded, and the kill switch and rollback were each exercised once. *Evidence:* CI run and dated README entries. Second model TBD: model?.
- Per-stage p50, p95, p99, stage budgets with alerts, first-token vs generation split, and an optimization table (`architecture.md` §11b). *Done when:* the slowest stage is named and each optimization row shows quality unchanged. *Evidence:* the table.
- Model comparison record and routing (small model for `analyze`); monthly invoice reconciliation scheduled. *Done when:* the record has at least two rows and the first reconciliation is dated (owner TBD: owner?). *Evidence:* the record.
- Bulk-extraction detection, token and result-size caps, and `test_rate_limit_returns_429_with_retry_after`. *Done when:* a scripted extraction run raises the alert. *Evidence:* alert record and test result.

**M8: Continuous evaluation and feedback (M)**
- Smoke eval on every relevant pull request; nightly full run with 3 repeats and confidence intervals; held-out and adversarial sets before release; results stored per run with the git SHA and versions.
- Partner-only dashboard of thumbs-down answers (question, answer, passages used, failure label) with a "promote to golden candidate" action.
- *Done when:* a worse prompt is blocked by the gate, the nightly trend is visible, and a thumbs-down becomes a reviewed golden-set candidate.

**Checklist additions to M8** <!-- from production checklist -->
- Release-gate runs use 5 repeats; nightly keeps 3 (`architecture.md` §11). *Done when:* the release workflow reports mean and worst case. *Evidence:* a release run.
- Sampled online judge (5%) with scores on traces; weekly review of sampled traces (reviewer TBD: owner?). *Done when:* an alert fires in a test when the online score drops. *Evidence:* alert record.
- Golden set reaches its internal target of 100+ with a held-out third. *Done when:* the dataset file shows the counts. *Evidence:* the file. The client brief keeps "about 80" (open decision D2).
- Alerts and one-page runbooks for the list in `architecture.md` §12a (owners TBD: owner?). *Done when:* each alert has a runbook. *Evidence:* runbook files.

**M9: Polish and proof (S)**
- README: architecture diagram, the results table (vector-only, hybrid, re-rank, validated, cache), demo GIF (cited answer, "don't know", coverage denial), measured cost per 1,000 questions, p95, and the three resume bullets with real numbers.
- Launch checklist from `architecture.md`, section 14.

**Checklist additions to M9** <!-- from production checklist -->
- README tables: embedding recall, chunk size, re-ranker gain and latency, claim-check latency, fallback quality gap, judge error rates. *Done when:* each number states its settings (model versions, thresholds, date). *Evidence:* README.
- Every resume claim has a test result or metric behind it. *Done when:* each bullet links to its evidence. *Evidence:* README links.

**M10: dropped.** Validated streaming moved into M3 because the spec asks for streamed answers.

**M11: Launch gate (M)** <!-- from production checklist -->
Required before the 5-analyst pilot. Every line needs evidence attached; a line with no test result, file or metric is not done. Adapted from the checklist's launch gate; the same list is in `architecture.md` §12a.

| # | Gate line | Done when | Evidence |
|---|---|---|---|
| 1 | Profile and scope statement signed off; golden set at its internal target with a held-out third | Owner (TBD: owner?) dated the profile; dataset counts shown | `architecture.md` §1a–1b; dataset file |
| 2 | Retrieval recall and re-ranked precision meet targets | Eval report at or above the recorded targets (values TBD: owner? until the M0 baseline sets them) | Eval report |
| 3 | Faithfulness, correctness and correct-refusal meet targets, stable across 5 runs | Release run shows mean and worst case above the gates | Release run |
| 4 | Judge false-pass and false-fail within target | Both at or below the starting target of 10% | `evals/judge_planted.jsonl` run |
| 5 | Permission probes pass 100% on every path, including caches and the re-ranker input | `pytest -m security` green | CI run |
| 6 | Injection, poisoned-filing and personal-data tests show no bypass; out-of-scope refusal meets target | Attack report shows no bypass; refusal rate at or above threshold | Attack report |
| 7 | Egress enforced for primary and fallback vendors; safe messages in place | Egress table has no TBD cell; `test_restricted_sample_never_in_outbound_payloads` passes | Table and test result |
| 8 | Retry, circuit-breaker and fallback tests pass; fallback passes the golden set | The six tests in `backend/AGENTS.md` pass; gap recorded | CI run |
| 9 | p95 latency and cost per query meet targets at 20 concurrent users; reconciliation scheduled | Load-test report against the brief's targets; calendar entry | Report |
| 10 | Cache isolation and invalidation pass; withdrawal tested through index, caches and logs | The four cache tests and `test_withdrawn_filing_returns_zero_hits` pass | CI run |
| 11 | Traces, dashboards, alerts, online evaluation and runbooks are live | Each exists and one test alert fired | Links and alert record |
| 12 | Kill switch, rollback and fallback each exercised once | Dated entries with outcomes | README |
| 13 | Vendor terms, data location and legal duties reviewed and recorded | The vendor table and legal note have no TBD | `architecture.md` §8b |
| 14 | Re-index and backup/restore rehearsed with measured time and cost | Recorded times | README |
| 15 | CI blocks golden-set regressions; the canary runs on a schedule | A deliberately worse prompt is blocked; canary run record | CI run |
| 16 | Owners named and on-call set | Every owner field filled (open decision D5) | `architecture.md` §12a |

*Done when:* all 16 lines carry evidence, and no `TBD: owner?` remains in a cell that a line depends on.

## 4. How the numbers are measured

| Number | Method |
|---|---|
| N documents | Count of filings with status `ready` in production |
| Freshness | Time from the filing's EDGAR publication (or the discovery run) to status `ready`, on three test filings |
| p95 latency | 200 questions from the golden set at 20 concurrent users; report first status, validated answer, p50 and p95 |
| Spend reduction | Replay one fixed workload with the cache off and on; report cost for both and the workload's repeat rate. The result depends on that rate, so always state it |
| False-hit rate | Hand-labelled paraphrase and near-miss pairs; report with a confidence interval |
| Faithfulness and the rest | Nightly golden-set run, 3 repeats, mean and confidence interval, not a single number |
| Leak probes | Generated: every ticker × restricted identity × path (vector, keyword, expansion, source endpoint) |

A gate margin smaller than the observed run-to-run variance is noise, and the eval report says so.

## 5. Order, cuts and risks

**Order:** M0 → M1 → M2 → M3 → M4, then M5, M6, M8, M7, M9. Evaluation (M8) comes before cost work (M7) so the cost changes are measured against a stable baseline.

<!-- from production checklist -->
**M11 (Launch gate) follows M9.** The fallback ladder, safe mode, kill switch, rollback and audit log are required before the pilot (`architecture.md` §1a) and are not in the cut order below. *Done when:* M11 is complete with evidence on every line.

**If you run out of time, cut in this order:**
1. The section-comparison option in M6
2. Partitioning (keep the benchmark note), then the semantic cache (keep the exact-match cache and drop that resume claim)
3. The dashboard (keep a plain SQL view of thumbs-down answers)

Never cut: M3's coverage and grounding, the golden set, or the CI gate. **Minimum credible Industry cut:** M0 to M4, M5, M6 and M8, plus rate limits and the exact-match cache.

**Risks**

| Risk | Mitigation |
|---|---|
| Parser breaks on a company's layout | Fixtures per company, the page-continuity check, flag instead of publish |
| EDGAR rate limits | Descriptive `User-Agent`, sleep between calls, retry with backoff, fixtures in tests |
| Cost surprises | Estimate embedding cost before the 300-filing ingest (roughly tens of millions of tokens; check current prices) and log cost per request from M0 |
| Eval too small to be convincing | 60 or more questions, 30 or more table questions, intervals reported, generated leak probes |
| Scope creep back into a 12,000-word design | Everything outside this plan stays in `architecture.md` section 14 as "at larger scale", not built |

## 6. Other files

`architecture.md`, both `AGENTS.md` files and the client brief were rewritten to match this plan: scope, services (API, worker, cron, Redis), validated streaming, caches, rate limits, partitioning, the replica seam, evaluation and the dashboard. If a decision in section 2 changes, update those four files together.

## 7. Open decisions
<!-- from production checklist -->

**Decisions taken from the user's instructions (all ASSUMED (confirm)):** profile in `architecture.md` §1a (ACCESS yes, VENDOR yes, AGENT yes read-only, CHAT yes, UPLOADS no, LANGUAGES English only, VISUAL out of scope for v1, HIGH-RISK yes for number lookups and comparisons, Medium for summaries); fallback model, circuit breaker, safe mode, kill switch, rollback and audit log required before pilot; golden-set internal target 100+ with a held-out third, 5 repeats at the release gate, 3 nightly.

**Conflicts with the client brief (recorded, not resolved; the non-conflicting part is implemented):**

| # | Conflict | Options | Default chosen | Who must decide |
|---|---|---|---|---|
| D1 | The checklist wants high-risk answers validated before streaming; the brief requires sentence-by-sentence streaming with first text in under 3 s | (a) keep streaming, with the claim-support check inside the per-sentence loop; (b) buffer numeric and comparison sentences until the whole answer is verified; (c) validate the whole answer before any text | (a). If the check pushes first-sentence p95 past 3 s, the latency is reported and this stays open. *(Measured M3 Step 11 on dev `n=15`, `gpt-5.4-mini-2026-03-17`, `docs/evidence/m3_live_dev_validation.log`: pre-claim `p50=1622.0ms, p95=3878.0ms`; post-claim `p50=3218.4ms, p95=5850.3ms` — exceeds `3 s`, D1 stays open while keeping strict claim verification).* | Decided: Project Maintainer (2026-11-20), choice (a) confirmed; D1 latency exception logged 2026-11-25 |
| D2 | Checklist and internal target: 100+ questions; brief: about 80 | (a) 100+ internally, brief unchanged; (b) update the brief to 100+; (c) use 80 | (a) | Decided: Project Maintainer (2026-11-20), choice (a) confirmed |
| D3 | Checklist makes RAG conditional on a no-RAG baseline; the brief prescribes the RAG design | (a) build as the brief says and record the baseline in `docs/decision-rag.md`; (b) change the design if the baseline wins | (a). If the baseline wins on single-filing questions, record it and keep RAG for multi-filing questions, coverage and the 300-filing target | Decided: Project Maintainer (2026-11-20), choice (a) confirmed |
| D4 | Checklist adds cache layers only after traces show repeated cost; the brief commits to exact and semantic caches and a 30% spend cut | (a) build exact and semantic caches in M7 after M8's traces; (b) build only what traces justify | (a). Other layers only after traces | Decided: Project Maintainer (2026-11-20), choice (a) confirmed |
| D5 | Checklist needs named platform, security and on-call owners; the brief says Driftwood has no infrastructure team | (a) a named business-hours owner at Driftwood; (b) managed monitoring with escalation to the project owner; (c) pilot on best effort, stated in writing | (c) Pilot on best effort, stated in writing | Decided: Project Maintainer (2026-11-20), choice (c) chosen |
| D6 | Rule 6 in AGENTS.md forbids committing filing text, but offline CI and parser unit tests require committed SEC excerpts (existing HTML fixtures in `backend/tests/fixtures/` and chunk text in CI fixtures) to test parsing, grounding and retrieval hermetically | (a) Allow a documented exception for small public-SEC excerpts used as test fixtures, listed in a manifest with a size limit; (b) No filing text in repo: mock all chunk text or generate synthetic texts | Decided: Project Maintainer, 2026-11-23, option A, size limit for all committed SEC excerpts: 3 MB (owner to confirm). Manifest: `docs/sec-excerpts-manifest.md` | Owner |
| D7 | Repository visibility was initially documented as private, but GitHub Free restricts branch protection on private repositories; repository is public. | (a) Maintain repository as public on GitHub Free to enable branch protection and open verification; (b) Upgrade to GitHub Team/Pro to retain private repository. | Decided: Project Maintainer (2026-11-24), choice (a) confirmed: repository is PUBLIC. | Owner |

**Audit questions and their status:**

| # | Question | Status |
|---|---|---|
| Q1 | Risk level of a wrong answer | Decided: high for number lookups and comparisons, Medium for summaries |
| Q2 | Languages | Decided: English only |
| Q3 | Charts and images in filings | Decided: out of scope for v1 |
| Q4 | Egress rules, vendor retention and training terms, second vendor for fallback | Decided: standard commercial terms acceptable for public filings/test questions; ZDR deferred; fallback `FALLBACK_CHAT_MODEL` (configured `None`, fail closed); any optional third-party `OPENAI_BASE_URL` gateway override permitted strictly for public SEC data only; no private data through third-party proxies; base URL and model names configuration-only; recommended answer model pinned to snapshot `gpt-5.4-mini-2026-03-17` (retirement date none announced); code egress guard (`assert_egress_allowed`) refuses non-public data unless base URL hostname exactly matches `api.openai.com`; every outbound path (generation, embeddings, re-ranker, Langfuse) must call the guard; zero key logging |
| Q5 | Chat retention, history limit, user delete | Decided: retain 90 days, display last 20 turns per thread; user thread deletion deletes traces and cache |
| Q6 | Filing deletion deadline; time limit for a coverage change to take effect | Decided: filing withdrawal 24 hours, coverage list change 5 minutes; tested |
| Q7 | Launch-gate items in scope | Decided: required before pilot, scaled down |
| Q8 | Vendor facts: context window, late-chunking support, prices | **Open**: verify in vendor documentation before M0.11 |
| Q9 | Owners: product, data, platform, security, on-call | Decided: Project Maintainer for all roles (pilot best-effort model c) |
| Q10 | Part B applies as a read-only subset | Decided |
| Q11 | Where the profile lives | Decided: `architecture.md` §1a |

*Done when:* every D and Q row has a decision, a named decider and a date, and no `TBD: owner?` remains in the Status or Who columns.
