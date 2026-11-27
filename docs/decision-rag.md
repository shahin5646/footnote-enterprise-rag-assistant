# Decision: Is RAG Needed? (M0.12)

**Status:** Completed  
**Author:** Project Engineering  
**Date:** 2026-11-23  
**Context:** Milestone M0.12 requirement in `docs/industry-plan.md`.  
**Scope:** Evaluated over $n=12$ single-filing dev questions from `golden_v0.yaml` (`G01, G03, G04, G06, G07, G09, G11, G12, G14, G15, G28, G30`).  
**Model:** `gpt-5.4-mini-2026-03-17` (single run; cross-run variance unknown).  
**Pricing Basis:** Configured rate estimates ($0.75 per 1,000,000 prompt tokens; $4.50 per 1,000,000 completion tokens; cached token discount rate not modeled).  

---

## 1. Executive Summary & Balanced Verdict

**Decision:** **Adopt RAG architecture for Footnote.**

On single-filing factual lookups, both architectures achieve identical accuracy (16 of 16 required facts matched). However, when evaluated against the five tests from the production checklist, RAG is adopted based on corpus scaling, multi-filing feasibility, token economics, and database-level access control.

### Summary of the Five Tests

| Test | Verdict | Core Finding |
| :--- | :---: | :--- |
| **1. Corpus Size** | **FAVOURS RAG** | Full corpus (9 filings ~610k tokens, pilot ~1.6M, production 15M–25M+) cannot fit in single context. |
| **2. Access Scope & Citations** | **FAVOURS RAG** | Deterministic SQL `AccessScope` partitioning by analyst coverage; exact printed page citations from chunk metadata. |
| **3. Query Volume & Cost** | **FAVOURS RAG** | Uncached cost is $0.00192 (RAG) vs $0.05668 (Full Context) — a 29.6x upper bound. Cached cost is UNKNOWN. |
| **4. Change Rate** | **NEUTRAL** | SEC filings are static once filed (annual 10-K, quarterly 10-Q); static documents favor prompt caching equally well. |
| **5. Speed & Latency** | **NEUTRAL** | Elapsed latency is 1.65s (RAG) vs 2.08s (Full Context). Time-to-first-token was not measured; cache effects unknown. |
| *Single-Filing Accuracy* | **PARITY** | 16/16 required facts matched across 10 numeric lookups in both modes. |

---

## 2. Empirical Baseline: Retrieval (RAG) vs Full-Context

Measured figures from the baseline retrieval run (`20261122_185640_810749d.json`) and full-context run (`backend/evals/results/m011_full_context_results.json`) over the same 12 single-filing dev questions ($n=12$, single run, variance unknown). (Note: Across the full set of 15 evaluable dev questions, retrieval baseline Recall@1/3/5 is 6/10/11 [40.0% / 66.7% / 73.3%] on the 9-filing corpus [`810749d`] and 4/9/12 [26.7% / 60.0% / 80.0%] on the 25-filing corpus [`9cbe7b0`] under the strict accession matcher. The strict pair matcher removed a cross-product false hit on G16 at baseline and G14 earlier; the original 86.7% [13/15] was really 73.3% [11/15]. In Milestone 2.2, Cohere `rerank-v3.5` over vector top-20 candidates advanced Recall@1/3/5 to 8/12/12 [53.3% / 80.0% / 80.0%], file `20261124_052449_2892fab.json`, produced by a single unmerged evaluation run with 6.2s query pacing across all 20 dev questions; adopted on dev, n=15; held-out gate pending):

| Metric | Retrieval Mode (RAG Baseline) | Full-Context Mode (M0.11) | Delta / Ratio | Status / Evidence |
| :--- | :---: | :---: | :---: | :--- |
| **Sample Size ($n$)** | 12 single-filing dev questions | 12 single-filing dev questions | Identical | Single run; variance unknown |
| **Model** | `gpt-5.4-mini-2026-03-17` | `gpt-5.4-mini-2026-03-17` | Identical | Configured model snapshot |
| **Total Prompt Tokens** | 21,855 | 897,301 | **41.1x more tokens** | Measured from API `usage` |
| **Mean Prompt Tokens / Query** | 1,821.2 | 74,775.1 | +72,953.9 | Measured |
| **Total Completion Tokens** | 1,466 | 1,596 | +8.9% | Measured |
| **Mean Latency / Query** | 1.65 s | 2.08 s | +0.43 s | Total elapsed latency; TTFT not measured |
| **Total Cost (Uncached)** | **$0.02298** | **$0.68016** | **29.6x upper bound** | Configured rate estimate |
| **Mean Cost / Query (Uncached)**| **$0.00192** | **$0.05668** | +$0.05476 / query | Measured uncached equivalent |
| **Mean Cost / Query (Cached)**| **UNKNOWN** | **UNKNOWN** | Unknown | Gateway cached token discount not verified |
| **Required Facts Match (10 Numeric Qs)** | 16 / 16 (100.0%) | 16 / 16 (100.0%) | **Parity** | 10 of 10 numeric questions passed all required facts |
| **Optional Facts Match (5 Prior-Year)** | 1 / 5 (20.0%) | 1 / 5 (20.0%) | **Parity** | Both models omit unrequested prior-year comparatives |
| **Table Unit Verification Rate** | 12 / 12 (100.0%) PASS | 12 / 12 (100.0%) PASS | **Parity** | Rule 3 enforced (million/billion scaling) |
| **Numeric Grounding Pass Rate** | 12 / 12 (100.0%) PASS | 12 / 12 (100.0%) PASS | **Parity** | All extracted numbers grounded in cited passages |
| **Mean Faithfulness Score** | 1.000 | 1.000 | **Parity** | `compute_faithfulness_from_numbers` |

*Notes on Multi-Filing Questions (G16, G18, G19):*
* Multi-filing dev questions compare 2 filings (G16/G19 need 2 Apple filings, ~110k–120k tokens; G18 needs Amazon FY24 and Alphabet FY24, ~160k tokens).
* Multi-filing full-context prompting was left **untested** in M0.11 because the gateway's upper token limit is unverified (empirically confirmed up to 86,150 tokens; 160k+ tokens unverified).
* In retrieval mode, cross-filing queries assemble relevant chunks across filings into a single compact context (~2,500 tokens), though cross-filing retrieval requires the planned M6 multi-query planner to eliminate false refusals.

---

## 3. The Five Tests Detailed Analysis

### Test 1: Corpus Size — **FAVOURS RAG**
* **Criterion:** Skip RAG if the corpus fits in the model's context window with room for the answer; use RAG if it doesn't or keeps growing.
* **Evidence:**
  * A single 10-K filing ranges from ~54,800 tokens (`aapl_fy2023`) to ~86,150 tokens (`nvda_fy2025`).
  * The 9-filing dev corpus contains ~610,000 tokens.
  * The 25-filing pilot corpus contains ~1,600,000 tokens.
  * The planned 200–300 filing production corpus contains 15,000,000 to 25,000,000+ tokens.
* **Assessment:** While single filings fit in the context window, the enterprise corpus cannot fit in any available context window. RAG is necessary for corpus-wide scaling.

### Test 2: Change Rate — **NEUTRAL**
* **Criterion:** Skip RAG if data rarely changes; use RAG if data changes daily or must be deletable on demand.
* **Evidence:**
  * SEC filings are published on fixed schedules (Form 10-K annually, Form 10-Q quarterly, Form 8-K periodically).
  * Once filed with the SEC, historical filings are legally immutable documents. Amendments (10-K/A) are filed as separate documents rather than in-place overwrites.
* **Assessment:** Because filings are largely static, long-context prompt caching works very effectively. Neither architecture has an inherent operational advantage regarding document change rate.

### Test 3: Query Volume & Cost — **FAVOURS RAG**
* **Criterion:** Skip RAG if volume is low so full-context cost is negligible; use RAG if volume is high so tokens per query dominate.
* **Evidence:**
  * Measured uncached full-context cost: **$0.05668 per query**.
  * Measured uncached retrieval cost: **$0.00192 per query**.
  * Uncached cost multiplier: **29.6x upper bound**.
  * *Cached Cost Status:* UNKNOWN. Because prompt prefixes can be cached by the gateway, steady-state cached full-context costs could be lower than $0.05668, but the gateway's cached pricing table is unverified.
* **Assessment:** At enterprise research volume (e.g. 100,000 analyst queries/year), uncached full-context spend would be ~$5,668 versus ~$192 with RAG. Even with aggressive 50%–75% prompt caching discounts, retrieval maintains an order-of-magnitude cost advantage.

### Test 4: Access Control and Citations — **FAVOURS RAG**
* **Criterion:** Skip RAG if one audience sees everything and citations are informal; use RAG if per-user access control or verifiable citations are mandatory.
* **Evidence:**
  * Driftwood analyst coverage is strictly partitioned (e.g. `analyst_semis` is restricted to NVDA; `analyst_cloud` to AMZN, GOOGL, MSFT).
  * Rule 1 non-negotiable requirement: coverage must be enforced in the database query (`Chunk.ticker.in(...)` via `AccessScope`), never post-retrieval or via prompt instructions. Full-context prompting cannot provide database-level data isolation.
  * Footnote citations must identify the official Form, fiscal year, Item section, and printed page number. RAG retrieves discrete chunk objects carrying immutable metadata; full-context prompting forces the model to locate page markers scattered across 80,000+ tokens of raw text.
* **Assessment:** Compliance and auditability requirements strictly mandate database-level access control and verifiable metadata citations.

### Test 5: Speed & Latency — **NEUTRAL**
* **Criterion:** Skip RAG if several seconds is fine; use RAG if fast answers are needed.
* **Evidence:**
  * Measured total elapsed latency: Retrieval mean = **1.65 seconds**; Full-Context mean = **2.08 seconds** (+0.43s delta).
  * Time-to-first-token (TTFT) and streaming sentence latencies were not instrumented or measured in this run.
  * Gateway prompt-caching effects on latency were not isolated (all 12 calls were likely warm, unproven, because cached_tokens was not saved in the results JSON).
* **Assessment:** Both architectures delivered total responses within ~1.5 to 2.5 seconds on single-filing lookups. Without granular TTFT instrumentation, speed is neutral between the two approaches on single filings.

---

## 4. Empirical Refusal Finding: Policy Routing (Dev G21–G27)

During full-mode evaluation across the refusal and out-of-scope dev questions:
* **Result:** Prompt-only instructions in `qa.v1.yaml` failed in **2 of 5** refusal/out-of-scope questions:
  * **G25 (Stock recommendation):** The prompt instructed refusal on buy/sell advice. When provided filing context, the model failed to emit the fixed refusal string; instead, it produced a balanced financial analysis of NVIDIA with an investment disclaimer.
  * **G27 (Report generation):** The prompt instructed refusal on writing research memos. The model failed to emit the fixed refusal; instead, it generated a full research memo citing Apple's revenue and gross margins.
  * **G21, G22, G23 (Absence / Coverage):** When chunks lacked the requested metric or were blocked by SQL `AccessScope`, the model correctly emitted the fixed absence refusal (*"I couldn't find that in the filings I can access"*).
* **Architectural Consequence:** Prompt instructions alone cannot be trusted to enforce refusal policies when relevant text passages are present in context. This provides direct empirical proof for the deterministic **input-side policy router** planned in `docs/todo.md` (M3 / query analysis node), ensuring that policy-violating questions are intercepted before retrieval or generation runs.

---

## 5. Explicit Assumptions & Open Items

| Item | Status | Detail |
| :--- | :--- | :--- |
| **Pricing Table** | `ASSUMED (confirm)` | Assumed rates ($0.75 / 1M prompt, $4.50 / 1M completion). Cached token discount rate is not modeled. |
| **Account Balance Telemetry** | `N/A` | Balance checks are not exposed via `/v1` chat completions; pre-flight spend checks are tracked locally during eval runs. |
| **Gateway Context Window** | `ASSUMED (confirm)` | Gateway context window empirically verified up to 86,150 tokens. Context limit for multi-filing prompts (120k–160k tokens) is UNKNOWN; owner to confirm vendor specifications. |
| **Gateway Context Window** | `ASSUMED (confirm)` | Gateway context window empirically verified up to 86,150 tokens. Context limit for multi-filing prompts (120k–160k tokens) is UNKNOWN; owner to confirm vendor specifications. |
| **Multi-Filing Full-Context** | `UNKNOWN` | Multi-filing full-context latency and accuracy remain unmeasured; multi-filing questions (G16, G18, G19) require multi-query retrieval under M6. |
| **Cross-Run Variance** | `UNKNOWN` | Baseline measured on a single run ($n=12$); variance across temperature settings or repeat runs is not measured. |

---

## 6. Held-Out Contamination & Calibration Disclosure (2026-11-25)

* **CONTAMINATED `golden_v1` `split=heldout` runs (7 items):** Two M6 scripts evaluated rows from `backend/evals/datasets/golden_v1.yaml` `split=heldout` (`G17, G69, G70, G72, G76, G80, G82` — `$0.00` Postgres FTS / deterministic planner only):
  * `backend/scripts/run_m6_retrieval_comparison.py` -> `docs/evidence/m6_retrieval_comparison.log`
  * `backend/evals/trajectory.py` -> `docs/evidence/m6_trajectory_report.log`
  These 7 `heldout` items are marked **CONTAMINATED** and are no longer blind held-out data.
* **What `judge_calibration_heldout_v2_*.json` is:** `evals/results/judge_calibration_heldout_v2_20261124_220112.json` and `evals/results/judge_calibration_heldout_v2_20261124_220217.json` do **not** touch `golden_v1.yaml` `split=heldout`; they run on `backend/evals/judge_planted_heldout.jsonl` (`JPH01`–`JPH24`, synthetic planted-error judge calibration items authored after dev judge analysis).
* **Other eval artifacts:** All saved JSON files in `backend/evals/results/202611*.json` and `m4_dev_baseline_*.json` recorded `0` `golden_v1` held-out questions (`evaluable_questions=0` / `heldout_touched=0`).
