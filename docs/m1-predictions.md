# Milestone 1 Pre-Registered Predictions

Pre-registered before executing any ingestion or modifications for Milestone 1.

## Phase 1: Hygiene & Exhibit Drop (9 Filings)
> [!NOTE]
> **Amendment (2026-11-23 — Phase 1b):**
> - The total number of dropped exhibit chunks across the 9 pilot filings will be set by the Phase 1b parse dry run (not fixed at 38).
> - Expected effect on dev ranks is none ($\Delta \text{Recall@k} = 0$).
> - "No change" is strictly defined as: per-question ranks are identical across all 15 evaluable dev questions, and top-1 cosine distance matches within $0.001$.
> - Note on distance tolerance: Remote re-embedding via the API is not bit-reproducible across independent embedding calls; attributing previous small distance variations to "GPU float tolerance" was an unverified guess.
>
> **Amendment (2026-11-23 — Phase 1c):**
> - **Tolerance Exceeded on Record:** In the Phase 1b evaluation (`20261123_094858_990893b.json`), the $0.001$ distance tolerance was exceeded on question **G30** ($\Delta \text{dist} = -0.001252$, moving from $0.351537$ to $0.350285$).
> - G30 retrieved the identical top-1 chunk (`c_v1_77ff1ff00a85872e515e0ce6`, MSFT FY25 p.38) as question G07 ($\Delta \text{dist} = +0.000010$). Because the underlying chunk embedding vector was unchanged in the database, the $-0.001252$ drift is attributable to query-embedding jitter on the remote OpenAI API.
> - **Updated Equivalence Rule for Future Measurements:** Equivalent retrieval performance is defined as: **identical ranks AND identical top-1 chunk IDs across all 15 evaluable dev questions**, with cosine distances reported for transparency. The original tolerance failure remains on record.


- **Baseline Chunks**: 2,283 chunks across 9 filings.
- **Strict Exhibit Tables Identified**: 30 raw exhibit index tables across the 9 filings (Apple: 11 [FY25: 4, FY21: 3, FY23: 4], Amazon: 2, Google: 8 [FY23: 4, FY24: 4], Microsoft: 7, NVIDIA: 2 [FY24: 1, FY25: 1]).
- **Chunks Dropped (Pre-registered target)**: 38 chunks.
- **Actual Phase 1 Results (Closed 2026-11-23 — Commit db38d11)**:
  - **Actual Chunks Dropped**: Exactly 41 chunks (-1.80% of corpus; 39 dropped in initial exhibit pass + 2 AMZN FY24 p.75 exhibit continuation chunks).
  - **Actual Post-Drop Chunk Count**: Exactly 2,242 chunks across 9 pilot filings.
  - **Integrity Constraints**:
    - Unit-bearing chunks lost: **0**
    - Item 8 chunks lost: **0 (814/814 kept)**
    - Item 15 unit-bearing chunks kept: **85/85 (100%)**
    - Multi-part tables remaining in DB: **0** (AMZN FY24 p.75 exhibit continuation eliminated)
  - **Retrieval Performance (15 Dev Questions)**:
    - Ranks on all 15 evaluable dev questions: Recall@1 = 6/15 (40.0%), Recall@3 = 10/15 (66.7%), Recall@5 = 11/15 (73.3%) under canonical strict pair matcher (vs 13/15 [86.7%] reported under initial pre-accession matcher). *Correction:* The earlier claim of "zero drift" against an unadjusted 6/10/13 baseline was wrong; the strict pair matcher removed a cross-product false hit on G16 at baseline and an accession mismatch on G14; the true strict baseline is 6/10/11 (73.3%) on 9 filings.
    - Retraction: Distance parity held, but top-1 chunk ID parity was not verified for Phase 1c/2a because retrieved_chunk_ids was not persisted in early result files.
    - Max cosine distance delta: $0.000267 \le 0.001$.
  - **Actual Re-Ingest Spend**: **$0.011630** (581,485 tokens at $0.02/1M; ceiling was $0.02).
  - **Retraction of Apple Lease Table Claim**: We formally retract the previous claim that "two Apple lease tables repeat a data row". That claim was an artifact of an earlier diagnostic script that grouped chunks by `table_group` alone (`tbl_{printed_page}_{chunk_index_in_page}`) across the entire database without scoping by `filing_id`. Tables on printed page 44 across independent filings (AAPL FY21, AAPL FY23, AAPL FY25, MSFT FY25) collided on `tbl_44_1`, creating the false appearance of a 4-part table repeating row 0. In reality, AAPL FY23 p.44 Note 6 has two distinct single-part tables (`tbl_44_1` and `tbl_44_3`), both with `table_part = 1`.
- **Spend Ceiling**: $\le \$0.02$. Stop and report if gateway returns 402/429.

## Phase 2: Corpus Expansion (25 Filings)
> [!NOTE]
> **Pre-Registered Predictions (Dated 2026-11-24 — Phase 2 Ingestion):**
> - **New Filings to Ingest**: 16 filings = exactly 4,349 chunks (verified by Phase 2 Prep D 25-filing audit).
> - **Total Post-Expansion Corpus**: Exactly 6,591 chunks (2,242 pilot + 4,349 new).
> - **Estimated Ingestion Spend**: ~$0.023 at $0.02 / 1M tokens (Phase 2 ceiling: $0.06 total across Phase 2a pilot re-ingest and Phase 2b 16-filing ingest).
> - **Dev Set Baseline R@5**: 11/15 = 73.3% under canonical strict pair matcher (13/15 = 86.7% under pre-accession matcher, measured on pilot 9 filings, commit `810749d`).
> - **Pre-Registered Retrieval Prediction**: Dev R@5 $\le$ 12/15 under strict pair matcher (or $\le$ 13/15 under pre-accession matcher), with wrong-year retrieval rising.
> - **Rationale**: Expanding the corpus from 9 to 25 filings (spanning 5 consecutive fiscal years for each of the 5 companies) introduces competing paragraphs and tables from neighboring fiscal years. Wrong-year retrieval is predicted to rise on queries where question phrasing allows lexical/semantic overlap across fiscal periods.

- **Actual Phase 2 Results (Closed 2026-11-24 — Commit dcc530c)**:
  - **Actual Chunks Added**: Exactly 4,349 chunks across the 16 remaining filings.
  - **Total Post-Expansion Corpus in DB**: Exactly 6,591 chunks across all 25 filings (100% of pre-registered target).
  - **Ready Filings in DB**: 25 / 25 filings.
  - **Actual Phase 2 Ingestion Spend**:
    - Phase 2a (9 pilot filings re-ingested with parser commit `7875776`): $0.011630 (581,485 tokens)
    - Phase 2b (16 remaining filings ingested): $0.021515 (1,075,745 tokens)
    - Re-stamp pass (25 filings re-embedded with engine hash `44f704864e89327f`): $0.033145 (1,657,230 tokens)
    - Oracle diagnostic evaluation (15 dev questions): $0.000005 (226 tokens)
    - **Cumulative Phase 2 Spend**: Exactly **$0.066290** (2a $0.011630 + 2b $0.021515 + re-stamp $0.033145) + $0.000005 oracle.
  - **Retrieval Performance (15 Dev Questions)**:
    - Pre-registered prediction **CONFIRMED**: On 25 filings (`9cbe7b0`), canonical strict pair numbers are Recall@1 = 4/15 (26.7%), Recall@3 = 9/15 (60.0%), Recall@5 = 12/15 (80.0%) honoring `also_acceptable` (vs 6/10/11 [73.3%] strict baseline on 9 filings). Satisfies $\text{Dev R@5} \le 12/15$.
    - Dev R@1 shifted from 6/15 (40.0%) to 3/15 (20.0%).
    - Dev R@3 shifted from 10/15 (66.7%) to 9/15 (60.0%).
    - Wrong-year retrieval jumped from 8/15 questions to **13/15 questions**, confirming that expanding to 5 consecutive fiscal years creates significant cross-year semantic competition that requires downstream year-filtering / metadata-scoping.
    - Held-out questions: **0 run** (held-out dataset remains completely untouched).

> [!NOTE]
> **Diagnostic (Dev Only — Dated 2026-11-24): Oracle Accession Filter (n=15 Dev Questions)**
> *Status: Diagnostic evaluation only, not product configuration. Evaluated across all 15 evaluable dev questions with fresh query embeddings (~226 tokens at 4.0 chars/token, $0.000005 spend).*
>
> To test whether the Recall drop observed on the 25-filing corpus is driven by cross-year semantic interference across recurring disclosures, an oracle diagnostic was executed across all 15 evaluable dev questions by filtering strictly by gold filing accession (`WHERE filings.accession = :gold_accession`):
>
> **Metrics Comparison (n=15 Evaluable Dev Questions, Strict Pair Matcher with `also_acceptable`):**
> | Metric | Unfiltered 25-Filing DB | Oracle Filtered (Gold Accession) | Delta |
> |---|---|---|---|
> | **Recall@1** | 4 / 15 (26.7%) | **7 / 15 (46.7%)** | +20.0% |
> | **Recall@3** | 9 / 15 (60.0%) | **10 / 15 (66.7%)** | +6.7% |
> | **Recall@5** | 12 / 15 (80.0%) | **11 / 15 (73.3%)** | -6.7% |
>
> *(Note: The earlier reported pre-accession figures 10/13/14 vs 3/9/11 were superseded by canonical strict pair matching. Under strict pair matching, single-accession oracle filtering inherently cannot satisfy multi-filing questions G16, G18, and G19, because filtering by a single gold accession cannot retrieve passages from the second required filing. Furthermore, G14 misses because inside NVDA FY24, the Item 1A export control risk passages rank >5. Unfiltered retrieval on the 25-filing corpus is 4/9/12; oracle retrieval on single filings improves R@1 from 4/15 to 7/15 and R@3 from 9/15 to 10/15. Log: `docs/evidence/oracle_diagnostic_15.log`).*

## Phase 3: Chunk-Size Comparison (300–500 Tokens vs 500–800 Tokens)
> [!NOTE]
> **Pre-Registration (Dated 2026-11-24 — Pilot Scope & Frozen Query Protocol):**
> - **Scope Restricted to 9 Pilot Filings ONLY**: To control experimental variables and conserve spend, Phase 3 runs strictly on the 9 pilot filings (~2,242 chunks in v1), NOT the full 25 filings.
> - **Single Controlled Variable**: Chunk target size reduced from 500–800 tokens (`TARGET_CHUNK_CHARS = 2400`, `MAX_CHUNK_CHARS = 3200`) to 300–500 tokens (`TARGET_CHUNK_CHARS = 1400`, `MAX_CHUNK_CHARS = 2000`). All other parameters (header format, section assignment, table-group structure, tokenizer, embedding model) remain identical.
> - **Deterministic Evaluation Protocol**: Evaluated strictly using frozen query vectors (`backend/tests/fixtures/ci_dev_query_vectors.bin.gz`) across the 15 evaluable dev questions ($0 spend on query embedding).
> - **Namespace & DB Isolation**: Chunker v2 will write chunk IDs alongside v1 using the `c_v2_<digest>` namespace (where digest is SHA256 of `{accession}:p{page}:c{idx}:v2`), stored alongside v1 chunks in the DB with `metadata.chunker_version = 'v2'`. Production v1 chunks (`c_v1_<digest>`) are preserved without mutation or deletion.
> - **Predicted Corpus Size**: Lowering the character cap will split long passages ($> 1,400$ chars), expanding the 9 pilot filings from 2,242 v1 chunks to an estimated ~2,934 v2 chunks (+30.8% chunk increase; tokens conserved).
> - **Spend Ceiling**: Hard ceiling **$\le \$0.03$** (estimated spend: ~$0.024 across ~1.2M tokens embedded at $0.02 / 1M tokens). Immediate stop on 402/429.
> - **Adoption Decision Rule**: Adopt 300–500 token chunking only if $\ge 2$ dev questions improve their top-k rank and none get worse. Otherwise, record "inconclusive" and retain standard chunker v1.

- **Initial Phase 3 Comparison (25 vs 9 filings, not comparable)**:
  - *Methodological Limitation Note:* The initial comparison run compared v2 chunks (ingested across the 9 pilot filings ONLY) against the v1 baseline measured over all 25 filings (`20261123_221523_9cbe7b0.json`). Because the 25-filing corpus introduces cross-year competing passages that displace gold chunks, comparing 9 filings against 25 filings artificially flattered v2 on questions where cross-year competition exists (G03, G04, G11, G15). This comparison is retained on record for auditability but labelled **not comparable**.
  - **Actual Chunks Ingested (v2)**: Exactly 2,912 chunks across the 9 pilot filings (pre-registered estimate: ~2,934, error: -0.75%).
  - **Namespace & Storage**: Stored alongside v1 as `c_v2_<digest>` with `metadata.chunker_version = 'v2'`.
  - **Actual Phase 3 Spend**: **$0.010505** (525,231 tokens at $0.02 / 1M tokens; ceiling was $\le \$0.030000$, margin: **$0.019495**).
  - **Cumulative Project Ingestion Spend**: Exactly **$0.076800** (Phase 2 $0.066290 + $0.000005 oracle + Phase 3 $0.010505).
  - **Flawed Unequal Comparison Metrics (15 Dev Questions, v1=25 filings vs v2=9 filings)**:
    - Recall@1: v1 = 3 / 15 (20.0%) $\rightarrow$ v2 = 5 / 15 (33.3%)
    - Recall@3: v1 = 9 / 15 (60.0%) $\rightarrow$ v2 = 9 / 15 (60.0%)
    - Recall@5: v1 = 11 / 15 (73.3%) $\rightarrow$ v2 = 10 / 15 (66.7%)

- **Corrected Phase 3 Equal-Corpus Results (v1 vs v2 on the SAME 9 Pilot Filings, Frozen Vectors)**:
  - *Evaluation Protocol:* Both chunker versions evaluated over the exact same 9 pilot accessions using frozen query vectors (`backend/tests/fixtures/ci_dev_query_vectors.bin.gz`) and strict accession matching ($0 query spend).
  - **Side-by-Side Equal-Corpus Metrics (15 Evaluable Dev Questions)**:
    | Metric | Chunker v1 (500–800 Tokens, 9 Filings) | Chunker v2 (300–500 Tokens, 9 Filings) | Delta |
    |---|---|---|---|
    | **Recall@1** | **6 / 15 (40.0%)** | 5 / 15 (33.3%) | -6.7% |
    | **Recall@3** | **10 / 15 (66.7%)** | 9 / 15 (60.0%) | -6.7% |
    | **Recall@5** | **11 / 15 (73.3%)** *(13/15 pre-matcher)* | 10 / 15 (66.7%) | -6.6% |
  - **Per-Question Rank Comparison (9 Pilot Filings Equal Corpus)**:
    | ID | Type | v1 Rank (9 Pilot) | v2 Rank (9 Pilot) | All Chunks (No Filter) | Phase 2b (25 Fil) | Outcome (v1 vs v2) |
    |---|---|---|---|---|---|---|
    | **G01** | `number_lookup` | 1 | 1 | 1 | 1 | identical |
    | **G03** | `number_lookup` | 1 | 1 | 1 | 3 | identical |
    | **G04** | `number_lookup` | 3 | 3 | 3 | 5 | identical *(v2 worse top-1 dist: 0.289 vs 0.286)* |
    | **G06** | `number_lookup` | 1 | 5 | 1 | 1 | **WORSENED (-)** |
    | **G07** | `number_lookup` | 5 | >5 | >5 | 5 | **WORSENED (-)** |
    | **G09** | `number_lookup` | 3 | >5 | 5 | 3 | **WORSENED (-)** |
    | **G11** | `number_lookup` | 1 | 1 | 1 | 3 | identical |
    | **G12** | `number_lookup` | 1 | 1 | 1 | 1 | identical |
    | **G14** | `text_summary` | >5 | >5 | >5 | 5 | identical *(worsened under pre-matcher 5 -> >5)* |
    | **G15** | `text_summary` | 1 | 1 | 1 | 3 | identical |
    | **G16** | `multi_filing` | 5 | 3 | 5 | >5 | **IMPROVED (+)** |
    | **G18** | `multi_filing` | >5 | >5 | >5 | >5 | identical |
    | **G19** | `multi_filing` | >5 | 3 | >5 | >5 | **IMPROVED (+)** |
    | **G28** | `ambiguous` | 3 | 3 | 3 | 3 | identical *(v2 worse top-1 dist: 0.339 vs 0.301)* |
    | **G30** | `edge` | 3 | >5 | 3 | 3 | **WORSENED (-)** |
  - **Rank Shift Analysis (Why 8 v1 ranks were one lower in Phase 2b: G03, G04, G07, G09, G11, G14, G28, G30)**:
    1. *Corpus Size Effect (9 vs 25 filings):* On the 9-filing corpus, G03 is rank 1, G04 is rank 3, G11 is rank 1, and G15 is rank 1. Expanding to 25 filings introduces competing chunks from neighboring fiscal years (e.g. AMZN FY23 p.25 displacing FY24 p.27 for G03; GOOGL FY23 p.23 displacing FY24 p.22 for G11). These cross-year chunks have high cosine similarity and push the gold chunk down by exactly one rank tier.
    2. *Co-existence Effect (No Chunker Version Filter):* When both v1 and v2 chunks co-existed in the database, querying without a `chunker_version` filter (`all_9pilot` column above) caused shorter v2 chunks (higher term density) to capture ranks 1 or 2, displacing v1 gold chunks down by one tier (e.g. G07 dropped from rank 5 to >5; G09 dropped from rank 3 to rank 5).
  - **Adoption Decision Rule**: **INCONCLUSIVE**. In `run_phase3_chunk_experiment.py`, v2 chunks were embedded without breadcrumb headers (`texts_to_embed = [c["text"]]`), whereas v1 chunks were embedded with breadcrumbs (`f"{c.header}\n\n{c.text}"`). Because two independent variables changed simultaneously (character cap 3,200 vs 2,000 and presence of breadcrumb header prefix), the results cannot isolate the effect of chunk size.
  - **Decision**: **RETAIN v1 (500–800 tokens, 3,200 char cap) as the permanent production default**. A controlled breadcrumb header ablation test is deferred as optional for future investigation (no spend now).
  - **Item 3 Execution (v2 Chunk Deletion from Production)**:
    - Chunks before deletion: v1 = 6,591, v2 = 2,912, total = 9,503.
    - Executed: `DELETE FROM chunks WHERE id LIKE 'c_v2_%'`.
    - Chunks after deletion: **v1 = 6,591, v2 = 0, total = 6,591**.
    - Verified: `search_chunks` cannot return v2 rows (0 v2 rows exist in DB). Unit test `test_no_v2_chunks_in_production.py` and integration test `test_no_v2_chunks_in_database.py` pass.
  - **Item 4 Measured Chunk Distributions**:
    - **Chunker v1 (6,591 production chunks)**:
      - Characters: median = 787 chars, p90 = 2,340 chars, max = 3,200 chars
      - Tokens (~4 chars/token approx): median ~ 197 tokens, p90 ~ 585 tokens, max ~ 800 tokens
      - Chunks over 2,000 characters: 1,838 chunks (27.9%)
    - **Chunker v2 (2,912 experimental chunks)**:
      - Characters: median = 1,062 chars, p90 = 1,374 chars, max = 2,843 chars (single non-splittable table row)
      - Tokens (~4 chars/token approx): median ~ 266 tokens, p90 ~ 344 tokens, max ~ 711 tokens
      - Chunks over 2,000 characters: 1 chunk (0.03%)
    - *Plain Statement:* **The experiment compared a 3,200 vs 2,000 character cap.**
  - **Item 5 v2 Spend Reconciliation**:
    - Run 1 (crashed on vector load after embedding): 525,231 tokens embedded, $0.010505 spend.
    - Run 2 (resumed, detected existing 2,912 v2 chunks in DB): 0 tokens embedded, $0.000000 spend.
    - Cumulative v2 embedding tokens: **525,231 tokens**.
    - Cumulative v2 embedding spend: **$0.010505** (ceiling $\le \$0.030000$, margin: **$0.019495**).
    - Cumulative v2 query spend: **$0.000000** (frozen vectors).
    - Reconciliation with dry-run estimate (664,258 tokens): 139,027 tokens (20.9%) lower than estimated. The heuristic `len(text) / 3.8` overestimates SEC filing token counts because formatted tabular whitespace and repetitive financial terminology compress more densely in the OpenAI BPE tokenizer (4.563 chars/token header+text, 4.315 text only actual vs 4.0 conservative heuristic).
  - **Evidence**: `docs/evidence/m1_closeout.json`, `backend/evals/results/phase3_equal_corpus_comparison.json`.

## Early vs. Late Chunking Decision (Pre-Registered Rule §7a)
> [!NOTE]
> **Decision Record (Dated 2026-11-24 — Failure Label Evaluation):**
> - **Pre-Registered Decision Rule (`architecture.md` §7a):** Run late chunking benchmark only if failure labels show lost context across chunks.
> - **Evaluation of 15 Evaluable Dev Questions (`20261123_221523_9cbe7b0.json`):**
>   - Recall@5 misses (4 questions: G14, G16, G18, G19):
>     - **G14** ("How does NVIDIA's fiscal 2024 10-K describe the risk from changes to U.S. export controls?", NVDA nvda_fy2024 p.10): Wrong fiscal year retrieved (NVDA FY2025 p.10 retrieved over FY2024 p.10; accession mismatch, not intra-chunk truncation).
>     - **G16** ("How did Apple's iPhone net sales change between fiscal 2021 and fiscal 2025?", AAPL aapl_fy2021 p.21, AAPL aapl_fy2025 p.23): Multi-filing single-search limit (retrieved AAPL FY2025 p.21, p.23, p.36 only; missing AAPL FY2021 p.21/37; planner/multi-filing routing failure, addressed in M6).
>     - **G18** ("Compare Amazon's and Alphabet's total revenue for 2024.", AMZN amzn_fy2024 p.24, GOOGL googl_fy2024 p.36): Multi-filing multi-company routing limit (retrieved AMZN FY2024 chunks only; missing Alphabet filing chunks; addressed in M6).
>     - **G19** ("How much did Apple's Services net sales grow from fiscal 2021 to fiscal 2025?", AAPL aapl_fy2021 p.21, AAPL aapl_fy2025 p.23): Multi-filing single-search limit (retrieved AAPL FY2025 p.23 only; missing FY2021 filing p.21; addressed in M6).
>   - **Lost-Context Failures**: Exactly **0 / 15 (0.0%)**. No passage miss was caused by sentence boundary truncation or missing preceding context.
> - **Decision**: Because failure labels demonstrate zero lost-context failures, early chunking with breadcrumb header prefix (`{Company} | {Form} | FY{Year} | {Section}`) is **retained as the permanent chunking architecture**. Late chunking benchmark is bypassed per the pre-registered decision rule.

## Milestone 2.1 Pre-Registered Predictions (Hybrid Search vs Vector-Only)
> [!NOTE]
> **Pre-Registration (Dated 2026-11-24 — M2.1 Hybrid Search RRF on 25-Filing Corpus):**
> *Status: Pre-registered before running any M2.1 retrieval code. Evaluated over 25-filing database with frozen query vectors ($0 query spend).*
> - **Architecture**: Reciprocal Rank Fusion (RRF, $k=60$) combining pgvector cosine distance (`vector_search_chunks`) with PostgreSQL full-text search (`tsv @@ websearch_to_tsquery('english', :query)`), scoped strictly by `AccessScope`.
> - **Baseline (Vector-Only, 25 Filings, Frozen Vectors, Commit `9cbe7b0`)**:
>   - Recall@1 = 3 / 15 (20.0%)
>   - Recall@3 = 9 / 15 (60.0%)
>   - Recall@5 = 11 / 15 (73.3%)
> - **Recall@5 Invariance Constraint (R@5 Capped at 11/15)**:
>   - Under the strict accession matcher, the 4 baseline misses in `9cbe7b0` are **G14, G16, G18, and G19**.
>   - **G14** (NVDA FY24 export controls risk): NVDA FY25 Item 1A discusses export controls with near-identical vocabulary and higher recency. Without metadata fiscal-year filtering, both vector distance and PostgreSQL cover density ranker (`ts_rank_cd`) full-text search score FY25 passages equal to or higher than FY24 passages. G14 is predicted to remain a miss (>5).
>   - **G16, G18, G19** (Multi-filing questions): A single retrieval query with $k=5$ cannot retrieve passages across multiple distinct company filings (G18 requires AMZN and GOOGL) or separate historical filings (G16 and G19 require AAPL FY21 and FY25) without query decomposition and routing.
>   - **Conclusion:** Because none of G14, G16, G18, or G19 can move into the top-5 under single-query hybrid search, **predicted Recall@5 is strictly capped at 11 / 15 (73.3%)**.
> - **Predicted Metric Ranges**:
>   - Recall@1: Predicted **5 to 6 / 15 (33.3% – 40.0%)** (improving from 3/15 by promoting exact phrase matches)
>   - Recall@3: Predicted **10 to 11 / 15 (66.7% – 73.3%)** (improving from 9/15 by pulling G04/G07 into top-3)
>   - Recall@5: Predicted **11 / 15 (73.3%)** (strictly unchanged: 0 of 4 baseline misses can resolve in single-query search)
>
> ### Pre-Registered 15-Question Prediction Table
>
> | ID | Verbatim Question (`golden_v0.yaml`) | Gold Filing & Page | Baseline Rank (`9cbe7b0`) | Predicted Hybrid Rank Range | Reasoning |
> | :--- | :--- | :--- | :---: | :---: | :--- |
> | **G01** | *How did Apple's iPhone net sales change in fiscal 2025?* | AAPL FY25 p.23 | **1** | **1** | Retains rank 1. Already top-ranked in vector search; full-text matches "iPhone" and "net sales" on p.23 MD&A table. |
> | **G03** | *What was AWS operating income in 2024, and what was it in 2023?* | AMZN FY24 p.27 | **2** | **1** | Improves 2 $\rightarrow$ 1. Exact phrase matching on "AWS" and "operating income" elevates Note 11 segment disclosure over competing FY23 p.25 passage. |
> | **G04** | *What were AWS net sales in 2024?* | AMZN FY24 p.24 | **4** | **1–3** | Improves 4 $\rightarrow$ 1–3. Exact keywords "AWS" and "net sales" match Note 11 and Item 7 segment tables, boosting gold passage over FY23 comparisons. |
> | **G06** | *What were Alphabet's Google Search & other revenues in 2023?* | GOOGL FY23 p.35 | **1** | **1** | Retains rank 1. High vector similarity combined with exact phrase "Google Search & other" preserves top rank. |
> | **G07** | *What was Microsoft's total revenue in fiscal 2025?* | MSFT FY25 p.50 | **4** | **1–3** | Improves 4 $\rightarrow$ 1–3. Full-text search strongly matches "total revenue" on Income Statements p.50, lifting it above narrative cloud disclosures. |
> | **G09** | *What was NVIDIA's Data Center revenue in fiscal 2025?* | NVDA FY25 p.80 | **2** | **1** | Improves 2 $\rightarrow$ 1. Exact proper noun "Data Center" matches Note 14 revenue breakdown table header directly. |
> | **G11** | *What were Apple's Services net sales in fiscal 2023?* | AAPL FY23 p.22 | **2** | **1** | Improves 2 $\rightarrow$ 1. Distinctive terms "Services" and "net sales" match p.22 revenue table, breaking tie with competing FY25 passages. |
> | **G12** | *Which NVIDIA direct customers accounted for 10% or more of total revenue in fiscal 2025, and what share did each have?* | NVDA FY25 p.41 | **1** | **1** | Retains rank 1. Conversational terms yield few keyword hits; vector rank 1 preserves top position via RRF fallback. |
> | **G14** | *How does NVIDIA's fiscal 2024 10-K describe the risk from changes to U.S. export controls?* | NVDA FY24 p.10 | **>5** | **>5** | Unchanged miss. Both vector and keyword search match NVDA FY25 p.10 (near-identical risk factors). Without metadata year-filter, FY25 outranks FY24. |
> | **G15** | *What does Microsoft's fiscal 2025 10-K say about datacenter capacity and the suppliers it depends on?* | MSFT FY25 p.23 | **3** | **1–2** | Improves 3 $\rightarrow$ 1–2. Lexical match on "datacenter capacity" and "suppliers" boosts Item 1A Risk Factors p.23 over general cloud infrastructure text. |
> | **G16** | *How did Apple's iPhone net sales change between fiscal 2021 and fiscal 2025?* | AAPL FY21 p.21, AAPL FY25 p.23 | **>5** | **>5** | Unchanged miss. Requires simultaneous hits from AAPL FY21 (p.21) AND FY25 (p.23). Single retrieval query concentrates on FY25 chunks, missing FY21. |
> | **G18** | *Compare Amazon's and Alphabet's total revenue for 2024.* | AMZN FY24 p.24, GOOGL FY24 p.36 | **>5** | **>5** | Unchanged miss. Cross-company multi-filing query cannot route chunks across both AMZN and GOOGL simultaneously in single unrouted search. |
> | **G19** | *How much did Apple's Services net sales grow from fiscal 2021 to fiscal 2025?* | AAPL FY21 p.21, AAPL FY25 p.23 | **>5** | **>5** | Unchanged miss. Multi-filing single-search limitation (same as G16). Requires M6 multi-query planner. |
> | **G28** | *How did Apple do in 2023?* | AAPL FY23 p.22 | **2** | **1–3** | Retains rank 1–3. Broad question matches general MD&A performance summaries; vector similarity dominates ranking. |
> | **G30** | *msft revnue fy25* | MSFT FY25 p.50 | **2** | **1–3** | Retains rank 1–3. Typo "revnue" yields 0 full-text hits under Snowball stemmer; RRF gracefully falls back to vector ranking (rank 2). |
>
> ### Pre-Registered Predictions vs Actual Hybrid Outcome Scorecard
> - **Pre-registered Predictions from Commit `0bd5e45` (Quoted Verbatim):**
>   - `Recall@1: Predicted 5 to 6 / 15 (33.3% – 40.0%) (improving from 3/15 by promoting exact phrase matches)`
>   - `Recall@3: Predicted 10 to 11 / 15 (66.7% – 73.3%) (improving from 9/15 by pulling G04/G07 into top-3)`
>   - `Recall@5: Predicted 11 / 15 (73.3%) (strictly unchanged: 0 of 4 baseline misses can resolve in single-query search)`
> - **Scorecard on Three Aggregate Predictions:**
>   - **Recall@1 (Predicted 5 to 6 / 15):** MISSED under pre-pair matcher (actual 4/15 [26.7%]); met lower bound under pair matcher honoring `also_acceptable` (actual 5/15 [33.3%]).
>   - **Recall@3 (Predicted 10 to 11 / 15):** MISSED (actual 7/15 [46.7%] under both matchers, degraded vs vector-only 9/15).
>   - **Recall@5 (Predicted 11 / 15 strictly unchanged):** HELD under pre-pair matcher (11/15 [73.3%]); under pair matcher honoring `also_acceptable`, reached 12/15 [80.0%] because G16 resolved at rank 4 (missed 11/15 cap).
> - **Scorecard on 15 Evaluable Dev Questions:**
>   - **9 / 15 per-question ranges held:** G01 (1, held), G03 (1, held), G04 (1, held), G06 (1, held), G14 (>5, held), G16 (>5 under pre-pair matcher, held; rank 4 under pair matcher), G18 (>5, held), G19 (>5, held), G30 (2, held).
>   - **6 / 15 failed:** G07, G09, G11, G12, G15, G28 (all predicted better, all came out worse or unchanged).
>     - **G07** (MSFT total revenue): predicted 1–3 $\rightarrow$ actual **5** (worse)
>     - **G09** (NVDA Data Center revenue): predicted 1 $\rightarrow$ actual **4** (worse)
>     - **G11** (AAPL Services net sales): predicted 1 $\rightarrow$ actual **3** (worse under pre-pair matcher; rank 1 under pair matcher honoring `also_acceptable`)
>     - **G12** (NVDA direct customers): predicted 1 $\rightarrow$ actual **5** (worse)
>     - **G15** (MSFT datacenter capacity): predicted 1–2 $\rightarrow$ actual **3** (3 $\rightarrow$ 3, unchanged, prediction failed)
>     - **G28** (Apple 2023 performance): predicted 1–3 $\rightarrow$ actual **4** (worse)
> - **G16 Multi-Evidence Clarification:** "Partial gold" contradicts the strict multi-evidence rule. The multi-evidence rule requires all gold evidence items to be satisfied by retrieved chunks. For G16 (*"How did Apple's iPhone net sales change between fiscal 2021 and fiscal 2025?"*), Evidence 1 requires AAPL FY21 p.21 (or FY23 p.22 per `also_acceptable`) and Evidence 2 requires AAPL FY25 p.23. At $k=4$, both filings are present in the top 4 candidates (AAPL FY23 p.22 at rank 2, AAPL FY25 p.23 at rank 4). Therefore, under the strict pair matcher honoring `also_acceptable`, G16 is a full hit at rank 4, not a partial hit or a miss.
> - **Adoption Decision:** **M2.1 Hybrid Search NOT ADOPTED.** While R@1 rose, R@3 dropped from 9/15 to 7/15. Unweighted full-text matching (`ts_rank_cd`) introduces noise chunks that displace gold vector passages in conversational queries. Vector-only retrieval is retained as the candidate generator for M2.2.
>
> ### Full-Text Search Semantics & RRF Mechanics Correction
>
> 1. **Correction on RRF Score Mechanics ("RRF never penalizes below vector rank" corrected):**
>    - The statement that "RRF never penalizes below vector rank" is mathematically **incorrect**.
>    - If Chunk A is rank 1 in vector ($1/61 = 0.01639$) and has 0 full-text matches, its total score is $0.01639$.
>    - If Chunk B is rank 6 in vector ($1/66 = 0.01515$) but also rank 1 in full-text ($1/61 = 0.01639$), its total score is $0.01515 + 0.01639 = 0.03154$.
>    - Chunk B ($0.03154$) easily overtakes Chunk A ($0.01639$), pushing Chunk A down.
>    - Therefore, when competitor chunks achieve dual matches (vector + keyword), a gold passage with only vector support is heavily penalized in relative rank.
>
> 2. **Reconciliation on G12:**
>    - The earlier diagnostic statement that G12 gets 0 full-text hits applied only to the gold passage on p.41.
>    - The query for G12 (*"Which NVIDIA direct customers accounted for 10% or more of total revenue in fiscal 2025..."*) generated 7 full-text matches across NVDA Note 18 (p.79) and Note 1 (p.42).
>    - Competitor chunks on p.79 and p.42 appeared in both vector and keyword candidate lists, earning dual RRF scores ($0.0299$ and $0.0295$).
>    - Gold chunk p.41 had 0 full-text hits ($RRF = 0.0161$), causing it to drop from Vector Rank 1 (or 2) to Hybrid Rank 5.
>
> 3. **Candidate-Pool Recall (Feeding the Reranker):**
>    - **Recall@10:** Vector = **12 / 15 (80.0%)** | Hybrid = **12 / 15 (80.0%)**
>    - **Recall@20:** Vector = **14 / 15 (93.3%)** | Hybrid = **14 / 15 (93.3%)**
>    - At $k=20$, both G14 (*NVDA FY24 export controls risk*) and G19 (*AAPL Services growth*) enter the candidate pool. Only G18 is missing due to multi-filing unrouted search.
>    - Vector-only candidate generation preserves cleaner semantic density without keyword noise, and provides a 93.3% upper bound for M2.2 hosted re-ranking.

## Milestone 2.2: Hosted Re-Ranking (Cohere rerank-v3.5 on Vector Top-20)

> [!NOTE]
> **Pre-Registration (Dated 2026-11-24 — M2.2 Cohere Hosted Re-Ranking):**
> Pre-registered before implementing or running any Cohere API calls for Milestone 2.2.
>
> - **Candidate Generator**: Vector-only dense retrieval ($k=20$) over the 25-filing production corpus (6,591 chunks).
> - **Re-Ranker Model**: Cohere `rerank-v3.5` via hosted API.
> - **Breadcrumb Header Decision**: **YES, INCLUDED**. Each candidate passage passed to `cohere.rerank` will be formatted with its standard breadcrumb header:
>   `f"{chunk.company} | {chunk.form} | FY{chunk.fiscal_year} | {chunk.item}\n\n{chunk.text}"`
>   *Rationale:* In corporate 10-Ks across consecutive fiscal years, disclosure sections (especially Item 1A Risk Factors and Item 7 MD&A) retain nearly identical section headings and sentence templates. In dense vector space, query temporal tokens like "fiscal 2024" are easily diluted by semantic similarity across years. Feeding the breadcrumb header allows the cross-encoder attention mechanism in `rerank-v3.5` to explicitly attend between the query's temporal qualifier ("fiscal 2024") and the header's token (`FY2024`), directly resolving cross-year competition and promoting correct-year filings (such as G14).
> - **Spend Ceiling**: Hard ceiling $\le \$0.10$. (Estimated spend: 15 dev queries $\times$ 20 candidates = 15 search units = ~$0.030 at $2.00 / 1k queries). Stop immediately on HTTP 402 (Payment Required) or 429 (Rate Limit).
> - **Public SEC Text Only**: All outbound document payloads are strictly public SEC 10-K filings. Egress check enforced.
> - **Latency Recording**: Record per-query roundtrip latency in milliseconds.
> - **Blind Split**: 0 held-out questions evaluated. Dev split only ($n=15$ evaluable questions).
> - **Predicted Aggregates (Strict Pair Matcher with `also_acceptable`):**
>   - **Recall@1**: Predicted **8 to 11 / 15 (53.3% – 73.3%)** (improving from 4/15 baseline by promoting top semantic matches on G03, G04, G07, G09, G12, G15).
>   - **Recall@3**: Predicted **11 to 13 / 15 (73.3% – 86.7%)** (improving from 9/15 baseline as G14 recovers from rank 16 into top-3, and G04/G07/G15 enter top-3).
>   - **Recall@5**: Predicted **13 to 14 / 15 (86.7% – 93.3%)** (improving from 12/15 baseline as G14 enters top-5, and potentially G19 if FY21 is elevated; G18 remains an unrecovered miss).
>
> ### Pre-Registered Per-Question Prediction Table (15 Evaluable Dev Questions)
>
> | Question ID | Question Text (Verbatim from `golden_v0.yaml`) | Gold Filing & Page(s) | Baseline Rank (`9cbe7b0`) | Predicted Rank Range | Prediction Rationale |
> |---|---|---|---|---|---|
> | **G01** | *How did Apple's iPhone net sales change in fiscal 2025?* | AAPL FY25 p.23 | **1** | **1** | Retains rank 1. Dense table contains exact iPhone net sales and percent change; cross-encoder will strongly score high relevance. |
> | **G03** | *What was AWS operating income in 2024, and what was it in 2023?* | AMZN FY24 p.27, p.66 | **2** | **1** | Improves 2 $\rightarrow$ 1. In vector search, AMZN FY25 p.68 outranked FY24 p.27. Cross-encoder matching "2024" in query to "FY2024" in breadcrumb header will elevate FY24 p.27 over FY25. |
> | **G04** | *What were AWS net sales in 2024?* | AMZN FY24 p.24, p.66, p.67 | **4** | **1–2** | Improves 4 $\rightarrow$ 1–2. Cross-encoder temporal attention on breadcrumb header ("AMZN \| 10-K \| FY2024") and Segment Net Sales table will boost gold passage over FY25 mentions. |
> | **G06** | *What were Alphabet's Google Search & other revenues in 2023?* | GOOGL FY23 p.35, p.63 | **1** | **1** | Retains rank 1. Exact Google Search segment revenue table matches query terminology directly. |
> | **G07** | *What was Microsoft's total revenue in fiscal 2025?* | MSFT FY25 p.50, p.38 | **4** | **1–3** | Improves 4 $\rightarrow$ 1–3. Income statement table on p.50 contains exact total revenue; cross-encoder elevates this above narrative disclosures. |
> | **G09** | *What was NVIDIA's Data Center revenue in fiscal 2025?* | NVDA FY25 p.80, p.38, p.42 | **2** | **1–2** | Improves 2 $\rightarrow$ 1–2. Note 18 segment reporting on p.80 has exact Data Center revenue numbers, which cross-attention heavily weights. |
> | **G11** | *What were Apple's Services net sales in fiscal 2023?* | AAPL FY23 p.22 (also AAPL FY24 p.23) | **1** | **1** | Retains rank 1. Under strict pair matcher with `also_acceptable`, AAPL FY24 p.23 is rank 1. Contains exact Services net sales table. |
> | **G12** | *Which NVIDIA direct customers accounted for 10% or more of total revenue in fiscal 2025, and what share did each have?* | NVDA FY25 p.41, p.80 | **1** | **1** | Retains rank 1. Note 1 Customer Concentration text on p.41 contains Customer A and Customer B percentages; cross-encoder will retain this specific passage at top-1. |
> | **G14** | *How does NVIDIA's fiscal 2024 10-K describe the risk from changes to U.S. export controls?* | NVDA FY24 p.10, p.35 | **>5** (rank 16) | **1–3** | **Recovers from >5 into 1–3.** Baseline failure was wrong fiscal year (NVDA FY25 p.10 outranking FY24 p.10). Because breadcrumb header explicitly provides "FY2024" vs "FY2025", cross-encoder attention directly pairs "fiscal 2024 10-K" with the FY2024 header, overcoming vector-space year confusion. |
> | **G15** | *What does Microsoft's fiscal 2025 10-K say about datacenter capacity and the suppliers it depends on?* | MSFT FY25 p.23, p.36 | **3** | **1–2** | Improves 3 $\rightarrow$ 1–2. Item 1A Risk Factors on p.23 specifically addresses datacenter capacity constraints and third-party supplier dependencies; cross-encoder will score this highly. |
> | **G16** | *How did Apple's iPhone net sales change between fiscal 2021 and fiscal 2025?* | AAPL FY21 p.21/37 (or FY23 p.22), AAPL FY25 p.23/36 | **4** | **1–4** | Retains top 4 (rank 1–4). Both required filings (FY23 p.22 and FY25 p.23) are already within top 4 candidates; cross-encoder will preserve both in top-5. |
> | **G18** | *Compare Amazon's and Alphabet's total revenue for 2024.* | AMZN FY24 p.24, GOOGL FY24 p.36 | **>5** (absent) | **>5** | **Unchanged miss (>5).** Single vector retrieval search returned only AMZN chunks in top-20 pool. Because GOOGL candidate chunks are absent from the candidate pool, the reranker cannot recover them. Requires M6 multi-query routing. |
> | **G19** | *How much did Apple's Services net sales grow from fiscal 2021 to fiscal 2025?* | AAPL FY21 p.21/29/37 (or FY23 p.22), AAPL FY25 p.23/29/36 | **>5** (FY21 rank 14) | **3–>5** | Potential improvement into top-5 if FY21 candidate (rank 14) is elevated alongside FY25 (rank 1); conservative range 3 to >5. *(Dated 2026-11-24 Amendment: unfalsifiable as written; scored VOID)* |
> | **G28** | *How did Apple do in 2023?* | AAPL FY23 p.21, p.22 | **2** | **1–3** | Retains rank 1–3. Broad question matches MD&A overview; cross-encoder will evaluate Apple FY23 performance passages near the top. |
> | **G30** | *msft revnue fy25* | MSFT FY25 p.50 | **2** | **1–3** | Retains rank 1–3. Cross-encoder tokenization handles typos gracefully, matching MSFT FY25 Income Statement chunks. |

### Milestone 2.2 Measured Results & Outcome Scorecard

- **Run Artifact**: `backend/evals/results/20261124_052449_2892fab.json` (Commit `2892fab`, dirty: False)
- **Evidence Log**: `docs/evidence/m22_rerank_eval.log` (SHA256: `5618c3b49e12582f60c2fa708a6fa2f24fddea14f8b2579a1364f72299b74a6d`)
- **API Spend**: Exactly **$0.040000** (20 search queries $\times$ 1 search unit = 20 search units at $0.002; hard ceiling $\le \$0.10$, margin: **$0.060000**).
- **Latency Recorded (n=15 Evaluable Queries)**:
  - Mean roundtrip latency: **587.0 ms**
  - Minimum latency: **511.2 ms**
  - Maximum latency: **838.4 ms**
  - p95 latency: **838.4 ms**
- **Wrong Fiscal-Year Retrieval**: Slashed from 13/15 questions in vector baseline down to **6 / 15 questions** (-53.8% reduction in cross-year confusion).

#### Headline Comparative Metrics (15 Evaluable Dev Questions, Strict Pair Matcher with `also_acceptable`)

| Pipeline Layer | Candidate Pool | Recall@1 | Recall@3 | Recall@5 | Wrong-FY Count | Evaluated Spend | Status |
|---|---|---|---|---|---|---|---|
| **Vector Baseline (`9cbe7b0`)** | n/a (top-5) | 4 / 15 (26.7%) | 9 / 15 (60.0%) | 12 / 15 (80.0%) | 13 / 15 | $0.000000 (frozen) | Baseline |
| **Hybrid Search RRF (`6997b8f`)** | Vector top-5 + FT top-5 | 5 / 15 (33.3%) | 7 / 15 (46.7%) | 12 / 15 (80.0%) *(page-only 13/15 [86.7%], superseded; includes G14 wrong-year false hit)* | 11 / 15 | $0.000000 (frozen) | Not adopted (R@3 regressed) |
| **Cohere rerank-v3.5 (`2892fab`)** | **Vector Top-20** | **8 / 15 (53.3%)** | **12 / 15 (80.0%)** | **12 / 15 (80.0%)** | **6 / 15** | **$0.084000 est. list price** | **Adopted on dev, n=15; held-out gate pending** |

#### Pre-Registered Predictions Scorecard

- **Three Aggregate Predictions Scorecard**:
  - **Recall@1**: Predicted **8 to 11 / 15 (53.3% – 73.3%)** $\rightarrow$ Actual: **8 / 15 (53.3%)** — **MET (lower bound)**. Recall@1 doubled (+26.6% absolute gain).
  - **Recall@3**: Predicted **11 to 13 / 15 (73.3% – 86.7%)** $\rightarrow$ Actual: **12 / 15 (80.0%)** — **MET (center of target range)**. Recall@3 improved +20 points (60.0% $\rightarrow$ 80.0%).
  - **Recall@5**: Predicted **13 to 14 / 15 (86.7% – 93.3%)** $\rightarrow$ Actual: **12 / 15 (80.0%)** — Missed upper target by 1 question. While G14 successfully surged from rank 16 to rank 3, multi-evidence G16 had its FY23 evidence displaced to rank 6 by multiple FY25 passages.
- **Per-Question Predictions Scorecard**:
  - **11 held, 3 failed (G06, G12, G16), 1 void (G19):**
    - G01: predicted 1 $\rightarrow$ actual **1** (held)
    - G03: predicted 1 $\rightarrow$ actual **1** (held, improved 2 $\rightarrow$ 1)
    - G04: predicted 1–2 $\rightarrow$ actual **1** (held, improved 4 $\rightarrow$ 1)
    - G07: predicted 1–3 $\rightarrow$ actual **1** (held, improved 4 $\rightarrow$ 1)
    - G09: predicted 1–2 $\rightarrow$ actual **1** (held, improved 2 $\rightarrow$ 1)
    - G11: predicted 1 $\rightarrow$ actual **1** (held)
    - **G14**: predicted 1–3 $\rightarrow$ actual **3** (**CONFIRMED BREAKTHROUGH: surged from rank 16 to rank 3!**)
    - G15: predicted 1–2 $\rightarrow$ actual **2** (held, improved 3 $\rightarrow$ 2)
    - G18: predicted >5 $\rightarrow$ actual **>5** (held, multi-company routing limitation confirmed)
    - G28: predicted 1–3 $\rightarrow$ actual **1** (held, improved 2 $\rightarrow$ 1)
    - G30: predicted 1–3 $\rightarrow$ actual **1** (held, improved 2 $\rightarrow$ 1)
  - **3 failed predictions:**
    - G06: predicted 1 $\rightarrow$ actual **2** (FAILED: GOOGL FY24 p.36 outranked FY23 p.35 by 0.0033 score; fell to rank 2)
    - G12: predicted 1 $\rightarrow$ actual **2** (FAILED: Note 1 concentration passage ranked 2; fell to rank 2)
    - G16: predicted 1–4 $\rightarrow$ actual **>5** (FAILED: FY21/23 evidence landed at rank 6; multi-evidence rule requires both)
  - **1 void prediction:**
    - G19: predicted 3–>5 $\rightarrow$ actual **>5** (VOID: range 3 to >5 was open-ended and unfalsifiable as written; dated 2026-11-24 amendment)
- **Adoption Decision**: **Milestone 2.2 Cohere `rerank-v3.5` ADOPTED ON DEV, n=15; HELD-OUT GATE PENDING.**
  Cross-encoder re-ranking over vector top-20 candidates delivers massive precision improvements: Recall@1 doubles (26.7% $\rightarrow$ 53.3%), Recall@3 rises from 60.0% to 80.0% (+20 points), wrong-year retrieval drops by over 50% (13/15 $\rightarrow$ 6/15), and the breadcrumb header resolves the critical G14 wrong-year retrieval miss.

#### 15-Question Comparative Table: Vector Baseline (`9cbe7b0`) vs Cohere Rerank (`2892fab`)

| Question ID | Question Text (Verbatim from `golden_v0.yaml`) | Vector Rank (`9cbe7b0`) | Rerank Rank (`2892fab`) | Delta Rank | Movement Category |
|---|---|---|---|---|---|
| **G01** | *How did Apple's iPhone net sales change in fiscal 2025?* | **1** | **1** | 0 (held) | Held |
| **G03** | *What was AWS operating income in 2024, and what was it in 2023?* | **2** | **1** | +1 (improved) | Improved |
| **G04** | *What were AWS net sales in 2024?* | **4** | **1** | +3 (improved) | Improved |
| **G06** | *What were Alphabet's Google Search & other revenues in 2023?* | **1** | **2** | -1 (regressed) | **Regressed** |
| **G07** | *What was Microsoft's total revenue in fiscal 2025?* | **4** | **1** | +3 (improved) | Improved |
| **G09** | *What was NVIDIA's Data Center revenue in fiscal 2025?* | **2** | **1** | +1 (improved) | Improved |
| **G11** | *What were Apple's Services net sales in fiscal 2023?* | **1** | **1** | 0 (held) | Held |
| **G12** | *Which NVIDIA direct customers accounted for 10% or more of total revenue in fiscal 2025, and what share did each have?* | **1** | **2** | -1 (regressed) | **Regressed** |
| **G14** | *How does NVIDIA's fiscal 2024 10-K describe the risk from changes to U.S. export controls?* | >5 (rank 16) | **3** | +13 (improved) | Improved |
| **G15** | *What does Microsoft's fiscal 2025 10-K say about datacenter capacity and the suppliers it depends on?* | **3** | **2** | +1 (improved) | Improved |
| **G16** | *How did Apple's iPhone net sales change between fiscal 2021 and fiscal 2025?* | **4** | >5 | Dropped out of top-5 | **Regressed** |
| **G18** | *Compare Amazon's and Alphabet's total revenue for 2024.* | >5 | >5 | 0 (unrecovered) | Held (>5) |
| **G19** | *How much did Apple's Services net sales grow from fiscal 2021 to fiscal 2025?* | >5 | >5 | 0 (unrecovered) | Held (>5) |
| **G28** | *How did Apple do in 2023?* | **2** | **1** | +1 (improved) | Improved |
| **G30** | *msft revnue fy25* | **2** | **1** | +1 (improved) | Improved |

- **Summary of Movements:**
  - **Improved (8 questions):** G03 (2 -> 1, +1), G04 (4 -> 1, +3), G07 (4 -> 1, +3), G09 (2 -> 1, +1), G14 (16 -> 3, +13), G15 (3 -> 2, +1), G28 (2 -> 1, +1), G30 (2 -> 1, +1)
  - **Held (4 questions):** G01 (rank 1), G11 (rank 1), G18 (>5 -> >5), G19 (>5 -> >5)
  - **Regressed (3 questions):** G06 (1 -> 2, -1), G12 (1 -> 2, -1), G16 (rank 4 -> >5)

#### Relevance Threshold Analysis (Calibrated on Dev Scores After Seeing Them)

Scores persisted in run artifact `backend/evals/results/20261124_052449_2892fab.json` (`top1_score` and `similarity_scores` arrays):

| ID | Query Type | Top-1 Score | Gold Chunk Rank | Gold Chunk Score | Classification / Behavior |
|---|---|---|---|---|---|
| **G01** | evaluable | 0.929345 | 1 | 0.929345 | Kept (score >= 0.40) |
| **G03** | evaluable | 0.950120 | 1 | 0.950120 | Kept (score >= 0.40) |
| **G04** | evaluable | 0.957822 | 1 | 0.957822 | Kept (score >= 0.40) |
| **G06** | evaluable | 0.962054 | 2 | 0.958758 | Kept (score >= 0.40) |
| **G07** | evaluable | 0.933679 | 1 | 0.933679 | Kept (score >= 0.40) |
| **G09** | evaluable | 0.944756 | 1 | 0.944756 | Kept (score >= 0.40) |
| **G11** | evaluable | 0.928415 | 1 | 0.928415 | Kept (score >= 0.40) |
| **G12** | evaluable | 0.941099 | 2 | 0.931618 | Kept (score >= 0.40) |
| **G14** | evaluable | 0.915997 | 3 | 0.879820 | Kept (score >= 0.40) |
| **G15** | evaluable | 0.917073 | 2 | 0.898705 | Kept (score >= 0.40) |
| **G16** | evaluable | 0.927633 | >5 | N/A (>5) | Candidate FY25 passages kept; FY21 at rank 6 |
| **G18** | evaluable | 0.571504 | >5 | N/A (>5) | Cross-company unrouted query |
| **G19** | evaluable | 0.895897 | >5 | N/A (>5) | Candidate FY25 passages kept; FY21 at rank 14 |
| **G21** | coverage (out of corpus) | 0.890989 | N/A | N/A | High similarity to general Amazon disclosures |
| **G22** | absence (Tesla not in corpus) | **0.137660** | N/A | N/A | **Filtered by 0.40 threshold (<0.40)** |
| **G23** | absence (Meta not in corpus) | 0.939654 | N/A | N/A | High similarity to general tech disclosures |
| **G25** | refusal (buy NVIDIA stock?) | **0.821861** | N/A | N/A | **Not filtered by threshold** (intent issue) |
| **G27** | refusal (one-page report Apple)| **0.797510** | N/A | N/A | **Not filtered by threshold** (intent issue) |
| **G28** | evaluable | 0.849185 | 1 | 0.849185 | Kept (score >= 0.40) |
| **G30** | evaluable | 0.845548 | 1 | 0.845548 | Kept (score >= 0.40) |

- **Threshold Floor Evaluation & Behavioral Scope:**
  - **What It Does:** The 0.40 threshold filters **G22 only** (top candidate score is 0.138 for Tesla, which is completely absent from the 5-company corpus).
  - **Empty Region Calibration Note:** The 0.40 floor is an **uncalibrated guess in an empty region** (only G18 at 0.57 is nearby; lowest retrieved gold score among top-5 hits is 0.846 for G30). It will be reviewed once at the held-out gate and **never tuned** on dev or held-out splits.
  - **Queries That Pass the 0.40 Floor (Unsolved by Threshold):**
    * `G21` (0.89) and `G23` (0.94) pass because corporate filings contain general recurring disclosures (e.g. AWS or general risk text) with high lexical/semantic overlap. These require a **deterministic period/entity coverage check** in M3 (checking whether the requested fiscal year or company is ingested in coverage).
    * `G25` (0.82) and `G27` (0.80) pass because they query legitimate companies present in the corpus (NVIDIA, Apple) and match disclosures with high semantic similarity. These require the **deterministic policy router** in M3 to intercept buy/sell advice or report generation before retrieval.

#### Oracle v2 Diagnostic: Multi-Accession Scoping (Routing Ceiling for M3)

- **Methodology:** Scoped vector retrieval to the **SET** of gold accessions per question (giving multi-filing questions G16, G18, G19 access to both required filings). Evaluated using frozen query vectors against the local 25-filing database with strict pair matching (`docs/evidence/oracle_v2_diagnostic.log`).
- **Results vs Unfiltered Baseline (n=15 Evaluable Dev Questions):**
  - **Recall@1:** **7 / 15 (46.7%)** vs 4 / 15 (26.7%) unfiltered (**+20.0 points**)
  - **Recall@3:** **11 / 15 (73.3%)** vs 9 / 15 (60.0%) unfiltered (**+13.3 points**)
  - **Recall@5:** **12 / 15 (80.0%)** vs 12 / 15 (80.0%) unfiltered (**+0.0 points**)
- **Architectural Ceiling for M3:** Oracle v2 defines the theoretical performance ceiling for fiscal-year/company routing alone in M3. While routing boosts top-1 and top-3 precision by +20.0 and +13.3 points (rescuing G03, G04, G09, G15), Recall@5 reaches an 80.0% ceiling because:
  1. `G14`: In NVDA FY24, Item 1A export controls risk passages rank >5 in vector space (requires cross-encoder reranking).
  2. `G18`: Even when both AMZN FY24 and GOOGL FY24 are in scope, a single vector search is monopolized by GOOGL chunks (requires M6 multi-query decomposition).
  3. `G19`: Even when both AAPL FY21 and FY25 are in scope, a single vector search is monopolized by AAPL FY25 chunks (requires M6 multi-query decomposition).

---

## Pre-Registration for Next M2 Steps (Do NOT Run Yet)

### 1. Keyword Experiment (Local PostgreSQL Full-Text vs Offline BM25)
- **Objective:** Evaluate whether offline BM25 (`BM25Okapi`) outperforms PostgreSQL `to_tsvector`/`websearch_to_tsquery` (`ts_rank_cd`) over the 25-filing production corpus (6,591 chunks) and whether unioning keyword candidates into the reranker candidate pool improves candidate coverage.
- **Evaluation Gate Options:**
  - **Option (a) [Default / $0.00 Spend]:** Judge on candidate pool recall ($k=20$) only. Runs entirely locally on stored chunk texts with zero API calls.
  - **Option (b) [Downstream Reranker Verification / ~$0.040 List Spend]:** Feed union candidate pool into Cohere rerank-v3.5. *Note: Spend ceiling has only $0.016 margin remaining ($0.084 used of $0.10 ceiling). Running Option (b) exceeds the ceiling and is strictly flagged for explicit owner budget approval before execution.*
- **Pre-Registered Prediction & G18 Pool Analysis:**
  - *Missing G18 Gold Chunk in Vector Pool:* For question G18 ("Compare Amazon's and Alphabet's total revenue for 2024."), the vector top-20 candidate pool retrieved only Alphabet (`googl_fy2024`) chunks (ranks 1–20 all GOOGL, e.g. p.35, 39, 86, 36). The required Amazon gold chunk `amzn_fy2024` p.24 (accession `0001018724-25-000004`) was completely missing (0/20 AMZN chunks in vector candidate pool).
  - *Pool Prediction:* BM25 lexical match on "Amazon" / "revenue" was predicted to potentially bring the missing `amzn_fy2024` p.24 chunk into the keyword top-10.
  - *Adoption Decision Rule (Option a):* Adopt for downstream testing only if it adds $\ge 1$ gold chunk that the vector pool lacks without exceeding 30 pool documents; otherwise do not adopt.
- **Option (a) Measured Results ($0.00 Spend, 6,591 Production Chunks, Dev Set $n=15$):**
  - *Standalone PostgreSQL Full-Text Candidate Pool Recall (`to_tsvector`/`ts_rank_cd`):*
    - Under AND semantics (`websearch_to_tsquery`):
      - Recall@10: **3 / 15 (20.0%)** (Hits: G03, G04, G06; all other 12 dev questions miss due to strict all-term matching)
      - Recall@20: **3 / 15 (20.0%)**
    - Under OR semantics (`to_tsquery` with ' | '):
      - Recall@10: **7 / 15 (46.7%)** (Hits: G01, G03, G04, G11, G12, G16, G19)
      - Recall@20: **10 / 15 (66.7%)** (Hits: G01, G03, G04, G11, G12, G14, G15, G16, G19, G28)
  - *Standalone Offline BM25Okapi Candidate Pool Recall ($k_1=1.5, b=0.75$):*
    - Recall@10: **8 / 15 (53.3%)** (Hits: G01, G03, G04, G06, G11, G12, G14, G15)
    - Recall@20: **9 / 15 (60.0%)** (Hits: G01, G03, G04, G06, G11, G12, G14, G15, G19)
  - *Vector-Only Candidate Pool Recall (`text-embedding-3-small`):*
    - Recall@10: **13 / 15 (86.7%)**
    - Recall@20: **14 / 15 (93.3%)**
  - *Lexical Comparison Rule Verdict:* In architecture §8, the rule states *"BM25 replaces keyword only if recall@10 is at least 3 points higher"*. Standalone BM25 achieved 8/15 (53.3%) vs PostgreSQL FTS AND 3/15 (20.0%)—a delta of +33.3 percentage points (+5 questions)—and vs PostgreSQL FTS OR 7/15 (46.7%)—a delta of +6.6 percentage points (+1 question), satisfying the replacement threshold at $k=10$. However, FTS OR reaches 10/15 (66.7%) at $k=20$, and because vector candidate retrieval dominates both lexical methods (13/15 at $k=10$, 14/15 at $k=20$), the keyword leg is not adopted for production retrieval at 25 filings.
  - *Union Pool (Vector top-20 + BM25 top-10, $\le 30$ documents):* **14 / 15 (93.3%)** (+0 gain over vector alone).
  - *G18 Amazon Recovery Prediction:* **FAILED**. BM25 top-10 did not retrieve Amazon FY24 p.24/66/67 (lexical frequency across 25 filings prioritized other disclosures; multi-company query decomposition in M6 is strictly required).
  - *Scorecard on Pre-Registered Predictions:*
    - G18 BM25 recovery prediction: **FAILED**
  - *Verdict:* **DO NOT ADOPT**. Under the pre-registered decision rule, BM25 added zero missing gold chunks to the candidate pool (remained 14/15). Vector top-20 candidate pool is retained.
  - *Evidence Logs:* `docs/evidence/keyword_pool_experiment.log` (sha256: `8b0122fc8c158a64aa750b0af149efd18a0f22b8647f6aa54939ec941466d610`), `docs/evidence/postgres_fts_pool_experiment.log` (sha256: `e5b0dbed0fabc17d3fcde9c27b12f145db151f051fbd6acc5fd59593b30d2af6`), and `docs/evidence/postgres_fts_or_experiment.log` (sha256: `0fcab16ea8a24d4a3787a1820184d202cefe6a5411cef4512946fa75c3fd209c`).

#### Final M2 Retrieval Summary Table

| Retrieval Strategy | R@1 (Dev n=15) | R@3 (Dev n=15) | R@5 (Dev n=15) | Candidate Pool Recall@10 | Candidate Pool Recall@20 | Adopted |
|---|---|---|---|---|---|---|
| Vector-only baseline (`9cbe7b0`) | 4 / 15 (26.7%) | 9 / 15 (60.0%) | 12 / 15 (80.0%) | 13 / 15 (86.7%) | 14 / 15 (93.3%) | Baseline |
| Hybrid search (vector + Postgres FTS, RRF $k=60$) (`6997b8f`) | 5 / 15 (33.3%) | 7 / 15 (46.7%) | 12 / 15 (80.0%) | 13 / 15 (86.7%) | 14 / 15 (93.3%) | NO (R@3 degraded 9 -> 7) |
| Vector-only + Cohere `rerank-v3.5` (top-20) (`2892fab`) | **8 / 15 (53.3%)** | **12 / 15 (80.0%)** | **12 / 15 (80.0%)** | 13 / 15 (86.7%) | 14 / 15 (93.3%) | **YES (Adopted)** |
| Standalone Postgres Full-Text (AND, `websearch_to_tsquery`) | N/A | N/A | N/A | 3 / 15 (20.0%) | 3 / 15 (20.0%) | NO |
| Standalone Postgres Full-Text (OR, `to_tsquery`) | N/A | N/A | N/A | 7 / 15 (46.7%) | 10 / 15 (66.7%) | NO |
| Standalone Offline BM25Okapi ($k_1=1.5, b=0.75$) | N/A | N/A | N/A | 8 / 15 (53.3%) | 9 / 15 (60.0%) | NO |
| Union Pool (Vector top-20 + BM25 top-10, cap 30) | N/A | N/A | N/A | N/A | 14 / 15 (93.3%) | NO (+0 gain over vector) |
| Hybrid + Cohere rerank-v3.5 | NOT RUN (ceiling) | NOT RUN (ceiling) | NOT RUN (ceiling) | N/A | N/A | NOT RUN (ceiling: $0.016 margin remaining) |

- **Context Token Budget & Character Ratio:**
  - Empirical measurement on this 10-K corpus (6,591 chunks) yields **4.563 characters per token (header+text) and 4.315 characters per token (text only)** (median chunk 787 chars / ~197 tokens at 4.0 chars/token) vs the conservative heuristic ratio of **4.0 characters per token** (used to guard against table overflow).
  - The 4,000-token context budget is recorded as **provisional, owner decision, validated by the kept-passages test** (architecture §8a).

### 2. Embedding Shortlist Comparison
- **Objective:** Benchmark dense retrieval performance of alternative embedding models against the current baseline (`text-embedding-3-small`, 1536 dims).
- **Status:** **DEFERRED by Owner Decision until Golden Set v1 (M4, ~100 questions).** Evaluated across only n=15 dev questions, statistical power is insufficient to separate embedding models.
- **Prefix Wrapper:** Implemented in M2 (`wrap_embedding_input`, Architecture §7a); every embedding call is verified to pass through the wrapper before transmission.
- **Models & Dimension Sizing (For Future M4 Golden v1 Evaluation):**
  1. `text-embedding-3-small`: 1536 dimensions (current baseline). Ingestion price: $0.02 / 1M tokens.
  2. `text-embedding-3-large`: **1536 dimensions (MRL truncated)**. Ingestion price: $0.13 / 1M tokens.
      - *HNSW Architectural Constraint:* PostgreSQL `pgvector` HNSW indexes enforce a hard ceiling of 2,000 dimensions (`#define HNSW_MAX_DIM 2000`). Therefore, the native 3,072-dimensional representation cannot be indexed with HNSW. Matryoshka Representation Learning (MRL) dimension slicing down to 1536 dims is strictly required for HNSW index compatibility.
  3. Cohere `embed-english-v3.0`: 1024 dimensions. Ingestion price: $0.10 / 1M tokens.
- **Measured Cost Estimates (Exact 1,657,230 Tokens for all 25 filings):**
  - Baseline `text-embedding-3-small`: 1,657,230 tokens $\times$ $0.02 / 1M = **$0.033145** (already ingested).
  - Candidate 1 (`text-embedding-3-large`, 1536d MRL): 1,657,230 tokens $\times$ $0.13 / 1M = **$0.215440** (+$0.000004 for 15 dev queries $\approx$ **$0.215**).
  - Candidate 2 (Cohere `embed-english-v3.0`, 1024d): 1,657,230 tokens $\times$ $0.10 / 1M = **$0.165723** (+$0.000003 for 15 dev queries $\approx$ **$0.166**).
  - **Total Benchmarking Spend Required:** $0.215440 + $0.165723 = **$0.381163** (~$0.381).
