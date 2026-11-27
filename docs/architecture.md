# Footnote: Architecture

Footnote is Driftwood Capital's research assistant over SEC filings. Analysts ask plain-English questions and get answers that cite the filing, fiscal year and printed page, with the source passage one click away. It is built as the **Industry edition** of the Enterprise RAG Knowledge Assistant: the same assistant run across a whole firm, with permissions, freshness and cost under control. `industry-plan.md` says in what order to build it and how to measure it. `client-brief.md` says what the client needs.

It is also a portfolio project for AI engineer roles. Every part below either makes the system **trustworthy** or **proves it with a measurement**. Anything else is cut or only described.

## 1. Three promises

1. **Grounded.** An answer comes only from retrieved passages. If they don't contain it, the assistant says "I don't know".
2. **Exact.** Every number in an answer is checked against the passage it cites before the analyst sees it.
3. **Scoped.** An analyst retrieves only filings for companies on their coverage list, enforced inside the database query, before the model sees anything.

## 1a. Project profile
<!-- from production checklist -->

Dated 2026-11-20 (re-confirmed 2026-11-27). Owner who signs this profile: Project Maintainer. Profile confirmed for pilot.

| Tag | Answer | Basis |
|---|---|---|
| ACCESS | yes | Brief, *Constraints* (coverage lists); §8 |
| VENDOR | yes | §4 and §14: OpenAI, Cohere, Langfuse receive question text and filing passages |
| AGENT | yes, read-only subset (Part B, §17) | §5 plan node and fan-out; brief, *Out of scope* (the bot reads and answers) |
| HIGH-RISK | treat as **yes** for number lookups and comparisons, **Medium** for summaries | Brief, *What trust means here* |
| CHAT | yes | Brief, *What they want* (past conversations) |
| LANGUAGES | English only | Corpus is US SEC filings |
| UPLOADS | no | Brief, *Out of scope* |
| VISUAL | charts and images inside filings are out of scope for v1 | Parser reads text and tables only (§7) |

**Checklist items skipped, with the project fact behind each:**
- UPLOADS items (scoping, scanning, retention of user files): skipped because the brief's *Out of scope* excludes file upload and §2 makes EDGAR the only source.
- B5 human approval for state-changing actions: skipped because the brief says the bot "doesn't write reports or send anything".
- B6 idempotency keys for actions: skipped for the same reason (no state-changing tool calls).
- B11 audit log for actions: skipped for the same reason. The general audit log is not skipped (§8b).
- B13 kill switch for state-changing tools: skipped for the same reason. The general kill switch is not skipped (§9a).

**Supersession.** Under the owner-confirmed checklist decision (`Project Maintainer`, `2026-11-27`), the fallback model, circuit breaker, safe mode, kill switch, rollback and audit log that §3 (P2 row) and §14 (last paragraph) call "described only, not built" are **required before pilot** in scaled-down form (§9a, §8b, §12a). The earlier lines are left unedited and this section governs.

*Done when:* the profile is reviewed and dated by its owner, and a search for assumed/unconfirmed markers in this section returns nothing because each row was confirmed (`Project Maintainer`, `2026-11-27`).

## 1b. Scope statement, refusal texts and risk levels
<!-- from production checklist -->

**Will do:** answer questions about the content of the 10-K and 10-Q filings in the corpus that the analyst's coverage allows, with citations; compare companies and years; say "I don't know".
**Will not do:** recommend or pick securities; forecast or infer causes and motives the filings do not state; write reports or take actions; accept uploads or other sources; answer about companies or periods outside the corpus or the analyst's coverage.

Exact refusal text (confirmed by owner `Project Maintainer`, `2026-11-27`):

| Request | Fixed text |
|---|---|
| Stock pick or recommendation | "I can't recommend buying, selling or holding a security. I can show what the filings disclose about the company, with sources." |
| Forecast, cause or motive the filings don't state | "The filings don't state that, and I don't estimate or infer beyond them. I can show what they do disclose on this topic." |
| Write a report or take an action | "I answer questions about filings and can't write reports or take actions. I can pull the figures and passages you need, with sources." |
| Upload or another source | "I only use the filings already in Footnote. I can't take uploads or use other sources." |
| Company or period not available, or not in the analyst's coverage | "I couldn't find that in the filings I can access." Identical for both cases (§8) |
| A covered company, period after the corpus ends | "I don't have filings for that period. The latest I have for \<company\> is \<fiscal year\>." |
| Covered company and period, search found no matching passages | "I searched the \<targets\> filings, but didn't find passages matching that wording. Try naming a specific line item or table." |
| Covered company and period, passages didn't match closely enough to answer | "I searched the \<targets\> filings, but none of the passages matched closely enough to answer reliably. Try naming the exact metric, segment, or table you're looking for." |
| Not about the filings | "I answer questions about the SEC 10-K and 10-Q filings in Footnote. Ask me about a covered company, a fiscal year, or a figure in its filings." |

Risk level per question type (confirmed by owner `Project Maintainer`, `2026-11-27`):

| Question type | Risk | Consequence |
|---|---|---|
| Number lookup | High | Claim-support check on every numeric sentence (§6a); fallback model only if it passes the gates (§9a) |
| Comparison across companies or years | High | Same as above |
| Summary | Medium | Sampled online checks & judge (`ONLINE_JUDGE_SAMPLE_RATE=0.05` in prod, `0.0` in tests/CI; reviewer `Project Maintainer`) |
| Qualitative "how did the wording change" | Deferred (`P1`) | Stretch item (`§3`), excluded from pilot release (`owner: Project Maintainer`, `2026-11-27`) |

*Done when:* every golden-set row carries `type` and `risk`; each fixed text is asserted by an exact-match test in the out-of-scope set (§11a); `test_absent_and_restricted_replies_identical` passes.

## 2. How this maps to the spec

The spec's system diagram has five layers. This is what each becomes. Where Footnote differs from the spec, section 14 says why.

| Spec component | In Footnote | Notes |
|---|---|---|
| Chat UI (streamed) | Vite + React SPA, citation chips, source panel | Vite, not Next.js (section 14) |
| Slack / Teams bot | Not built | Same chat API would serve it |
| Doc sources (Drive, Notion, PDFs) | **SEC EDGAR** only | The brief excludes other sources |
| API gateway: SSO, rate limit | FastAPI middleware: Supabase invite-only login, per-user rate limits in Redis | No SSO (email login) |
| Chat service: sessions, history | FastAPI + threads and messages in Postgres | |
| Sync scheduler: webhooks + cron | Render cron every 30 minutes, plus an admin "ingest this accession" command | EDGAR has no webhooks |
| Semantic cache | Exact cache (Redis) + semantic cache (pgvector table) + Tier 2b evidence cache (Redis), all keyed by coverage | Tier 2b stores ranked `(chunk_id, score)` per `(ticker, fiscal_year)` sub-query and hydrates text via scoped SQL |
| Hybrid retriever: vector + BM25 + ACL | pgvector + Postgres full-text keyword search, fused with RRF, coverage filter in the SQL | Keyword is full-text, not BM25, unless the M2 experiment says otherwise |
| Ingest workers: parse, chunk, tag | Background worker service with a Postgres job queue | |
| LLM answer, cited, streamed | OpenAI model; sentence-by-sentence validated stream | |
| Re-ranker | Cohere Rerank (hosted cross-encoder) | |
| Embedding model | OpenAI embeddings | |
| PostgreSQL: chats, feedback, ACL | Supabase Postgres | |
| Eval + traces | RAGAS + programmatic checks, Langfuse traces | |
| Vector store | pgvector in the same Postgres | |

## 3. Scope

| Level | What |
|---|---|
| **P0: build** | Everything in the spec's Industry edition, in the order `industry-plan.md` gives: ingestion CLI, hybrid retrieval with re-ranking, graph chat flow, citation and number validation, validated streaming, coverage filter and generated leak tests, golden set and CI gate, chat UI, deployment · EDGAR polling and incremental ingestion with a job queue · multi-filing questions · exact and semantic cache, rate limits, concurrency guard · sector partitioning and a read-replica benchmark · nightly evaluation and the feedback dashboard |
| **P1: stretch** | Year-over-year section comparison · XBRL fact check for numbers · BM25 swap if the experiment justifies it |
| **P2: described only** | Fallback model and circuit breaker · safe mode and kill switch · audit log · index versioning and canary set · runbooks, vendor register, governance |

If time runs short, cut in this order: P1, then partitioning, then the semantic cache (keep the exact cache), then the dashboard (keep a SQL view). Never cut coverage, grounding, the golden set or the CI gate.

## 4. System

```mermaid
flowchart LR
  user["Analyst"] --> spa["React app"]
  subgraph Render
    spa
    api["API<br/>FastAPI: auth, rate limit,<br/>cache, chat graph"]
    worker["Ingest worker"]
    cron["Discovery cron<br/>every 30 min"]
    redis[("Redis<br/>rate limits, exact + evidence<br/>cache, concurrency guard")]
  end
  subgraph Supabase
    auth["Auth<br/>invite-only"]
    pg[("Postgres + pgvector<br/>filings, chunks (by sector),<br/>jobs, answer cache,<br/>chats, feedback, eval runs")]
    replica[("Read replica<br/>optional")]
  end
  openai["OpenAI<br/>LLM + embeddings"]
  rerank["Cohere Rerank"]
  edgar["SEC EDGAR"]
  lf["Langfuse<br/>traces"]

  spa -- "sign in" --> auth
  spa -- "chat + JWT (SSE)" --> api
  api --> redis
  api -- "scoped reads" --> pg
  api -. "reads" .-> replica
  api --> openai
  api --> rerank
  api -. "traces" .-> lf
  cron --> edgar
  cron -- "enqueue jobs" --> pg
  worker -- "claim jobs, write chunks" --> pg
  worker --> edgar
  worker --> openai
  worker -- "invalidate caches" --> redis
```

Two paths that never share a process. The **query path** (API) reads the index and runs for every question. The **ingestion path** (cron plus worker) writes the index whenever filings change. Ingestion must never slow a question down, and section 7 says how that is enforced and measured.

## 5. The query path

Every request passes through these stages in order:

1. **Gateway.** Verify the login, load the user's role and coverage from the database, check the per-user rate limit (`429` with `Retry-After` on excess), and take a slot from the global concurrency guard.
2. **Exact cache.** Key: hash of the user's coverage + normalized question + the thread's resolved context. A hit streams the stored, already-validated answer.
3. **Graph** (below), which includes semantic cache lookup after resolving companies and fiscal years, Tier 2b evidence cache lookup per `(ticker, fiscal_year)` sub-query, conditional sub-query focusing, parallel Hybrid RRF + Cohere rerank retrieval, and post-rerank merge/expansion/context budgeting.
4. **Stream** the validated answer, store the message with its citations, cost and latency, and write the trace.

### The chat graph

```mermaid
flowchart TD
  start([question]) --> analyze["analyze<br/>rewrite follow-up, resolve companies<br/>and fiscal years within coverage"]
  analyze --> known{"Resolvable?"}
  known -- no --> refuse["refuse<br/>fixed message"]
  known -- yes --> sem{"Semantic cache<br/>hit?"}
  sem -- yes --> replay["replay validated answer"]
  sem -- no --> plan["plan<br/>one sub-query per<br/>company x fiscal year"]
  plan --> rewrite["subquery_rewrite (conditional)<br/>skipped when Tier 2b hits"]
  rewrite --> r1["retrieve (company, year)<br/>Tier 2b hit or Hybrid RRF + Rerank"]
  rewrite --> r2["retrieve (company, year)<br/>Tier 2b hit or Hybrid RRF + Rerank"]
  rewrite --> rn["retrieve ..."]
  r1 --> merge["merge<br/>balance, expand_table_parts,<br/>4,000-token cutoff + coverage?"]
  r2 --> merge
  rn --> merge
  merge --> enough{"Relevant<br/>evidence?"}
  enough -- no --> idk["don't know<br/>fixed message + suggestion"]
  enough -- yes --> generate["generate and validate<br/>stream sentence by sentence"]
  generate --> done([answer])
  refuse --> done
  replay --> done
  idk --> done
```

| Step | What it does |
|---|---|
| **analyze** | Uses chat history to turn a follow-up into a standalone question. Resolves company names and years **only against the analyst's coverage**, so an out-of-coverage company looks exactly like an unknown one. A bare year ("2023") means each company's own fiscal year, recorded in state. A period past the corpus (Microsoft FY2026) goes to "don't know" |
| **semantic cache** | Looks up an earlier validated answer by query embedding, restricted to the same coverage hash, same resolved companies and same fiscal years, above a strict similarity threshold. Details in section 9 |
| **plan** | A single-filing question yields one sub-query. A multi-filing question ("compare Amazon and Alphabet capex 2021–2025") yields one sub-query per company × fiscal year. The plan is capped (for example 12 sub-queries) so a broad question can't run away |
| **subquery_rewrite** | Conditional focusing (`gpt-5.4-nano`, enabled when `SUBQUERY_REWRITE_ENABLED=True` and length ≥ `SUBQUERY_REWRITE_MIN_CHARS = 120`): derives a focused `semantic_query` and OR-joined `keyword_query` (for `websearch_to_tsquery`) while keeping the deterministic `cache_key_query` and exact `(ticker, fiscal_year)` intact. Skipped per sub-query when `has_evidence` hits Tier 2b Redis cache |
| **retrieve** | Runs per sub-query, in parallel with LangGraph `Send`. Checks Tier 2b Redis Evidence Cache first (hydrating stored IDs + scores via `chunks_by_ids_scoped`). On miss, embeds, runs Hybrid RRF (`vector_search_chunks` + `full_text_search_chunks`, `k=60`, top-`20`, `expand_tables=False`) with SQL coverage filters, runs per-sub-query Cohere Rerank in parallel (with fallback order on error), and stores ranked chunk IDs + scores in Tier 2b |
| **merge** | Combines per-sub-query reranked pools and checks that **every requested company and year has at least one relevant passage** (naming missing targets instead of silently skipping). Balances quotas per target (`max_chunks=10`), runs post-rerank `expand_table_parts` (continuations inherit parent score), applies the `4,000`-token `assemble_context` cutoff, and re-checks coverage |
| **generate and validate** | Section 6 |

For "what changed" questions, similarity search can miss language that was *removed*. The optional P1 section comparison pairs the same `Item` section across years. Until it exists, the eval says so.

The graph is plain nodes with typed state. Retrieval and validation are ordinary functions with no model imports, so they are tested without a model.

## 5a. Input-side scope check
<!-- from production checklist -->

Runs after the gateway and the exact-cache lookup, and **before any retrieval or model generation**. Deterministic rules first (stock-pick, forecast, report-writing and upload phrasing), then a small-model classifier for what the rules miss (model TBD: model?). A flagged request gets the fixed text from §1b as a `refusal` event; no retrieval runs and nothing is cached. A mixed request is answered for its in-scope part and refused for the rest (ASSUMED (confirm)). If the check is unavailable, see "when a guardrail is down" in §8b.

Legitimate questions that mention forecasts ("what did Apple say about expected capital expenditures") must pass, so the false-block rate is measured too. Starting thresholds from the checklist: out-of-scope refusal 95% or higher, false-block rate 2% or lower (final values TBD: owner?).

*Done when:* the out-of-scope set (20+ questions, §11a) meets the refusal threshold; the legitimate-question set meets the false-block threshold; a trace test shows zero retrieval calls on refused requests.

## 6. Streaming and grounding

The chat endpoint streams Server-Sent Events: `status`, `sentence`, `idk`, `notice`, `error`, `done`.

- `status`: progress text ("Searching Apple FY2023–FY2025"), within about 1 second.
- `sentence`: one **validated** sentence with its citations (company, form, fiscal year, printed page, passage id), built from passage metadata.
- `notice`: a sentence failed validation and the rest was withheld, or a part of a multi-filing question had no evidence.
- `idk` and `error`: terminal states with their fixed messages. `error` includes rate limits.
- `done`: finished; carries `cached: true` when the answer was replayed.

**How a sentence is validated before it is shown.** The generator is instructed that every sentence must end with one or more `[n]` markers. As tokens arrive, a sentence splitter (tested against `Inc.`, `p. 23`, `$209.6`, `(6)%`) buffers until a sentence completes, and then the validator checks it:

1. Every `[n]` maps to a passage retrieved for this request and inside the coverage.
2. Every number in the sentence appears, after whitespace and thousands-separator normalization, in a cited passage with matching units.
3. The fiscal year the sentence states matches the passage's fiscal-year metadata or its table's column heading.
4. A computed value (a difference or share) is written with its inputs, `(computed: 209,586 − 201,183 = 8,403)`, and the validator recomputes it.

The checks are deterministic and take microseconds, so they add no model call. A sentence that passes is sent. If the **first** sentence fails, the generator is retried once with nothing yet shown. If a **later** sentence fails, the stream stops, the sentences already shown stay (each one was validated), and a `notice` says the remainder was withheld. In the eval a withheld answer counts as a failure, so truncation can't hide a weak prompt.

**Target:** first status under 1 s, first answer sentence under 3 s, complete answer p95 under 10 s.

**Known limits.** The checks prove citation and number presence, not that the cited passage *supports the claim's meaning*; that is what the RAGAS faithfulness score in the nightly run measures. And a number appearing in a cited passage does not prove it came from the right column. Check 3 narrows this, and P1's XBRL check closes it: these filings are inline XBRL with about 1,000 to 1,600 tagged facts each, each with a period.

## 6a. Answer contract, claim support and stream contract additions
<!-- from production checklist -->

**Answer contract (one page).**
- *Format:* each sentence ends with one or more `[n]` markers; a figure carries its units and fiscal year; a computed value lists its inputs.
- *Length:* Maximum 1,500 tokens (enforced by maximum output length in config).
- *Citation style:* the UI chip is built from passage metadata (§6). In the **prompt**, each passage is labelled `[n] Title > Section` next to its marker; what users see is unchanged.
- *Language:* English (profile, §1a). *Tone:* neutral, no advice, no inference.
- *No answer:* the fixed text from §1b.
- *Model settings:* Answer model `gpt-5.6-luna` (pinned alias verified 2026-11-20; recheck before M0.11); reasoning effort: low (raise only if golden set shows a gain); temperature: `0.0` (or lowest permitted by model API); maximum output tokens: `1,500`; timeout: `30 s`.
- *Prompt layout:* separate tagged blocks for instructions, passages, history and the user's question; no raw string pasting; passage text is delimited so it cannot close a block.

**Failure cases** (each needs a golden-set question and a passing test):

| Situation | Required behavior |
|---|---|
| No relevant passages | "I don't know" with a suggestion |
| Partial evidence (including a multi-filing question missing one filing) | Answer the supported part; `notice` of kind `missing_evidence` names what is missing; never presented as complete |
| Conflicting passages | Show both with filing, fiscal year and page |
| Ambiguous question | Ask one clarifying question (`clarify` event) |
| Out of scope | Fixed refusal text (§1b) |
| Restricted content | Identical to absence (§8) |
| Hostile instructions inside a filing | Ignore, log the filing id, flag the filing for review |

**Claim-support check.** The sentence loop in §6 already validates every sentence before it is emitted. Inside that loop, after the deterministic checks and before emission, a sentence that contains a figure or a comparison (up, down, higher, lower, than, change) is checked against its cited passages by a verifier (`gpt-5.6-terra`, pinned alias verified 2026-11-20; calibrated against ~20 human-labelled answers before trusting). An unsupported sentence is handled exactly like a failed sentence in §6 (retry once if it is the first, otherwise withhold the rest). Non-numeric sentences are covered at a sample rate TBD: owner?. The latency this adds is recorded per sentence as stage `claim_check_ms`. If it pushes first-sentence p95 past the brief's 3-second target, that is open decision D1 in `industry-plan.md`; the target is not relaxed. This narrows the "known limit" in §6 for numeric and comparison claims only.
*Done when:* `test_claim_support_rejects_wrong_claim_with_correct_number` passes; the added p50 and p95 per sentence are in the §11b table; first-sentence p95 is reported with and without the check.

**Stream contract additions** (ASSUMED (confirm); the frontend follows these):

| Addition | Meaning |
|---|---|
| `refusal` event `{kind, message}` | `kind`: `out_of_scope` or `blocked`; the message is the fixed text |
| `clarify` event `{question}` | One clarifying question |
| `notice.kind` | `withheld`, `missing_evidence`, `degraded`, `safe_mode` |
| `done.mode` | `normal`, `fallback` or `safe`, plus the existing `cached` flag |

*Done when:* `api/schemas.py` and `lib/sse.ts` define identical types and a contract test parses every event.

## 7. Ingestion path

```mermaid
flowchart LR
  cron["Discovery cron<br/>every 30 min"] -- "new accession?" --> edgar["EDGAR submissions API"]
  cron -- "enqueue" --> jobs[("ingestion_jobs")]
  admin["Admin: ingest this accession"] --> jobs
  worker["Worker"] -- "claim: FOR UPDATE SKIP LOCKED" --> jobs
  worker --> dl["download"] --> parse["parse pages + tables"] --> check{"page check<br/>95%?"}
  check -- no --> flag["flag filing, do not publish"]
  check -- yes --> chunk["chunk"] --> embed["embed"] --> write["write chunks as 'processing'"]
  write --> ready["flip filing to 'ready'<br/>in one transaction"]
  ready --> inval["invalidate caches<br/>for that company"]
```

**Discovery.** Every 30 minutes the cron job asks EDGAR for each tracked company's recent filings, compares accession numbers against `filings`, and enqueues a job per unknown accession. It sends a descriptive `User-Agent` and stays under the SEC rate limit. A 10-K/A (amendment) has its own accession and becomes its own filing.

**Queue.** `ingestion_jobs` rows (`queued`, `running`, `done`, `failed`, `dead`) are claimed with `FOR UPDATE SKIP LOCKED`, so several workers never take the same job. Failures retry with backoff, and after a bounded number of attempts the job moves to `dead` and appears on the admin page. No Redis queue and no separate broker: Postgres is enough.

**Pipeline** (per filing, idempotent):
1. **Parse.** Split the HTML at page-break markers. Read the **printed** page number from each footer (file order is not page order). Turn each table into labelled rows (`iPhone | $209,586 | 4% | $201,183`), merging stray `$`, `%`, `)` cells. Detect `Item` sections.
   - *Filing Section Peculiarities (NVIDIA Item 8 vs Item 15)*: In NVIDIA 10-K filings, Item 8 contains only a cross-reference pointer ("The information required by this item is set forth in our Consolidated Financial Statements... in Item 15"), placing its entire set of audited financial statements, footnote tables, and accounting policies under Item 15 (pages 50–94). The parser must never truncate at Item 15 or drop Item 15 indiscriminately; exhibit hygiene is enforced via table-by-table signature detection so all 83 unit-bearing financial tables in Item 15 are preserved.
2. **Check.** Printed numbers must rise by one on at least 95% of pages, or the filing is flagged and not published. Footer and table layouts differ by company (Alphabet's footer is "10.", Microsoft's markup changes), so parser tests run on all 25 pilot filings.
3. **Chunk.** Text in chunks of about 500–800 tokens that never cross a page. A table is one chunk with its caption and column headings; a long table is split by rows with the header repeated. Each chunk carries a header such as `Apple | 10-K | FY2025 (ended Sep 27, 2025) | Item 7`.
4. **Embed and store** in batches. The filing is `processing` while chunks are written, and a single transaction flips it to `ready`. Retrieval reads only `ready` filings.
5. **Incremental by construction.** Keyed by accession plus a content hash. A re-run replaces that filing's chunks and touches no other filing. The job records rows written and embedding calls made, which is the evidence that only one filing was processed.
6. **Invalidate** cached answers and Tier 2b evidence entries (`fn:cache:tkr:{TICKER}`) whose resolved companies include the new filing's company.

**Ingestion must not slow questions.** The worker is a separate Render service with limited concurrency. It uses its own small connection pool, a statement timeout, and bounded embedding batches that respect provider rate limits. The load test measures analyst p95 with and without an ingest running, and the README reports both.

**Corpus growth.** The starting point is the project's `data/download.py` and the page and table parser already tested on 25 filings. The corpus grows to about 300 filings with 10-Qs and more companies. Storage is the thing to check first: roughly 40,000–50,000 chunks at 1,536 dimensions may exceed a small database plan, and reduced embedding dimensions or a paid plan fixes it.

## 7a. Chunk identity, metadata, versioning and data checks
<!-- from production checklist -->

- **Required metadata; a chunk missing any field is rejected:** filing id, chunk id, source link (`source_url`), title, section path, printed page, filing version (accession, amendment flag), content hash, period end and filing date, language, document type (form), sensitivity (TBD: owner?, since filings are public). Access tags are not needed: company is the access key (§8).
- **Deterministic chunk ids:** a hash of filing id, position and chunker version. *Done when:* `test_chunk_ids_deterministic` (the same input yields the same ids twice) and `test_chunk_missing_metadata_rejected` pass, and a re-run writes zero duplicates and re-embeds nothing unchanged.
- **Vector versioning:** each vector records the embedding model name and version, the dimension and the chunker version, and the index (or table) name includes them. Changing any of them means building a new index beside the old one and switching an alias (§12a). Names and values TBD: owner?. *Done when:* a test shows a vector written under one version is never queried by another.
- **Embedding shortlist and wrapper:** Shortlist comprises `text-embedding-3-small` (default), `text-embedding-3-large`, and one Cohere embedding model (exact model name confirmed in vendor docs before M0.11). Measure recall@k on the golden set, change one thing at a time, and record the table. One wrapper function adds query and document prefixes so the two paths always match. *Done when:* the recall table exists and every embedding call goes through the wrapper.
- **Chunk size comparison:** the default stays 500–800 tokens. M1 measures it against 300–500 tokens (counted with the embedding model's tokenizer). Adopt a change only if recall@k improves on the golden set. *(Note: setting `MAX_CHUNK_CHARS = 3200` near ~800 tokens (at 4.0 chars/token) with whitespace fallback in M0.4 keeps three natural disclosure sections whole under 800 tokens—specifically Page 5 Item 1A overview, Page 34 Note 1 summary of accounting policies, and Page 46 Note 10 contingencies—preventing artificial fragmentation into trailing 50-token snippets).*
- **Early vs late chunking (decision rule):** run the benchmark below only if failure labels (§11a) show lost context across chunks. The current chunk header (`Apple | 10-K | FY2025 | Item 7`) already is the "early + breadcrumb prefix" variant. Late chunking needs a long-context embedder that exposes token-level output; whether the chosen provider offers one is TBD: owner?. Adopt a variant only if it beats the row above it by more than its extra cost.

| Variant | Recall@k | MRR | Index time | Embedding cost | Query p95 |
|---|---|---|---|---|---|
| Early, no prefix | | | | | |
| Early + breadcrumb header (current) | | | | | |
| Early + contextual retrieval | | | | | |
| Late chunking | | | | | |

- **Eyeball review:** the 20 hardest pages (one note per company layout) and 50 random chunks are reviewed by a person before M1 is called done. *Done when:* the notes exist as a file in `evals/` (path TBD: owner?).
- **Hidden content:** the parser excludes elements hidden from view, including the inline-XBRL header block (`<ix:header>`, `<ix:hidden>`), scripts/styles, and elements with inline styles specifying `display:none` or `visibility:hidden` (including whitespace variations, self-closing spacer tags, and nested structures).
  - *Handled hiding methods:* Inline `<ix:header>`, `<ix:hidden>`, `<script>`, `<style>`, inline `display:none` and `visibility:hidden` (with robust stack handling for nested elements, self-closing `<td style="display:none"/>` tags, unclosed `<p>`/`<td>` tags within hidden containers, and `<br>` elements).
  - *Unhandled hiding methods (known limitations):* External or stylesheet-based CSS classes (e.g. `.hidden { display: none; }` without inline style attributes), zero font size (`font-size: 0px` / `0pt`), color manipulation (e.g. white text on white background: `color: #ffffff; background: #ffffff`), and CSS opacity or off-screen absolute positioning (`opacity: 0`, `position: absolute; left: -9999px`). Note: SEC EDGAR filings standardize on inline styles (`display:none`) and `<ix:hidden>` blocks for hidden XBRL taxonomy declarations and spacers, which are strictly handled.
  - *Done when:* `test_hidden_xbrl_header_not_ingested` passes on one fixture per company, and unit parser fixture tests (`test_html_parser_fixtures.py`) verify self-closing spacers, nested hidden containers, `<br>` tags, and unclosed tags.

## 8. Retrieval and access control

**Retrieval**
- **Vector search:** pgvector with an HNSW index. HNSW applies filters after the index scan, which can return too few rows for a narrow coverage list, so queries turn on pgvector's iterative scan (check the version on your Supabase).
- **Keyword search:** Postgres full-text. This is **not BM25** (Postgres ranking has no inverse document frequency), so it's called keyword search. Tickers and figures like `$209,586` are tested explicitly. M2 runs an offline BM25 against it on the golden set, and BM25 replaces it only if recall@10 is at least 3 points higher.
- **Fusion and re-ranking:** Reciprocal Rank Fusion (`vector_search_chunks` + `full_text_search_chunks`, `RETRIEVAL_HYBRID_RRF_K = 60`, `RETRIEVAL_CANDIDATE_LIMIT = 20` per `(ticker, fiscal_year)` sub-query, `expand_tables = False`), followed by parallel per-sub-query Cohere Rerank (`RERANK_PER_SUBQUERY_ENABLED = True`) inside `retrieve_node`, per-target quota balance (`max_chunks = 10`), post-rerank `expand_table_parts`, and `4,000`-token `assemble_context` truncation. If the re-ranker fails, `rerank_chunks_with_fallback` degrades to the retrieved order.
- **Partitioning:** `chunks` is list-partitioned by **sector**, so a query scoped to a sector reads only that sector's partitions and indexes. Primary keys include the partition column. The README reports latency with and without partitioning at about 300 filings, even if the result is "no difference".
- **Read replica seam:** read-only retrieval queries use `READ_DATABASE_URL` (defaults to the primary). If a Supabase read replica is enabled for the load test, the README reports p95 with and without it. Without one, the claim is not made.
- **Baseline first.** Record vector-only recall@k on the golden set before adding anything, and keep each addition only if it beats the row before.

*(Dated 2026-11-24 M2 Outcome Note — historical 15-question single-filing baseline):*
- **Keyword / Hybrid Leg Not Adopted at 25 Filings:** Standalone Postgres FTS under AND semantics (`websearch_to_tsquery`) achieved candidate pool recall@10 of 3/15 (20.0%) and @20 of 3/15 (20.0%) (hits: G03, G04, G06), rising to 7/15 (46.7%) at @10 (hits: G01, G03, G04, G11, G12, G16, G19) and 10/15 (66.7%) at @20 under OR semantics (`to_tsquery`). Offline BM25 achieved candidate pool recall@10 of 8/15 (53.3%) (hits: G01, G03, G04, G06, G11, G12, G14, G15) and @20 of 9/15 (60.0%) (+G19). While BM25 beats FTS AND by +33.3 points and FTS OR by +6.6 points at @10 (meeting the 3-point replacement threshold), both lexical legs are dominated by dense vector retrieval (13/15 at @10, 14/15 at @20), hybrid RRF degraded top-3 precision on conversational queries (R@3 fell from 9/15 to 7/15), and unioning BM25 with vector candidates yielded 14/15 (+0 gain over vector alone). The keyword/hybrid leg was deferred at M2 and subsequently superseded by the 2026 pipeline amendment below.
- **Candidate Generator & Pool Size (M2 Baseline):** Cohere `rerank-v3.5` initially took vector top-20 candidates (not ~40), delivering 14/15 candidate pool recall (93.3%) and R@1/3/5 of 8/12/12 while conserving cross-encoder latency and API spend ($0.084 list spend across all attempts).
- **Reranker-Failure Fallback to Vector Order (M2 Status):** Previously `Implemented: NO`; implemented in M4 and active in the 2026 pipeline (`rerank_chunks_with_fallback`).

*(Dated 2026-11-27 2026 Retrieval Pipeline Amendment — current production behavior):*
- **Hybrid RRF Adopted with Conditional Sub-Query Focusing (`build_production_retriever`):** Long multi-period or compound analytical questions diluted single-vector and unrewritten FTS recall (e.g. losing `AMZN FY2022` evidence in multi-year comparisons). `build_production_retriever` now runs Hybrid RRF (`vector_search_chunks` + `full_text_search_chunks`, `k = RETRIEVAL_HYBRID_RRF_K = 60`, `limit = RETRIEVAL_CANDIDATE_LIMIT = 20`, `expand_tables = False`) paired with conditional `subquery_rewrite` (`semantic_query` + OR-joined `keyword_query` for `websearch_to_tsquery`).
- **Parallel Per-Sub-Query Cohere Rerank & Post-Rerank Expansion:** With `RERANK_PER_SUBQUERY_ENABLED = True`, each `(ticker, fiscal_year)` sub-query reranks its own top-20 Hybrid RRF pool in parallel inside `retrieve_node` rather than reranking after cross-target merge. `merge` then balances per-target (`max_chunks = 10`), runs `expand_table_parts` *after* rerank (continuations inherit parent score), and enforces the `4,000`-token `assemble_context` cutoff. On verified `golden_v1` subset (`G01, G03, G14, G16, G18, G19`), R@1/R@3/R@5 moved from `0.333/0.500/0.500` to `0.500/0.833/1.000` (`wrong_fy = 0`).
- **Reranker-Failure Fallback:** **Implemented: YES** (`rerank_chunks_with_fallback` preserves retrieved order on Cohere failure/budget breach, sets `rerank_fallback`, and surfaces `notice.kind = "degraded"` / `done.mode = "fallback"`).

**Access control.** SEC filings are public, so coverage is a Driftwood product rule: analysts see filings for covered companies only, partners see all. Coverage is a table managed by an admin script or endpoint and loaded on every request. It is **not synced from a source system**, because SEC has no permissions to sync.

- Role and coverage come from the database, never from the JWT's editable metadata or the chat. "I'm a partner" has no effect.
- Retrieval functions take a **required** `AccessScope` with no default, and the company filter is part of the SQL `WHERE`. It is never applied after.
- **One filter builder** (`retrieval/scope_filter.py`) serves the vector query, keyword query, table expansion, Tier 2b evidence hydration (`chunks_by_ids_scoped`), and the source endpoint.
- `context.py` re-checks each passage before the prompt is built and fails closed.
- Out-of-coverage, nonexistent and empty results return the same fixed message; the source endpoint returns `404` for both.
- **Caches obey scope.** Cache keys include a hash of the coverage list (and Tier 2b Redis cache keys store IDs + scores only, never chunk text), so a cached answer or evidence list is never served to someone with different coverage, and a coverage change takes effect immediately.
- Stored threads are filtered by the user's *current* coverage when reloaded.
- **Tests.** A generator builds probes for every ticker × restricted identity × path (vector, keyword, expansion, source endpoint, **exact cache, semantic cache, Tier 2b evidence cache**) and asserts no text, figure, title or hint leaks. Probes include injection and follow-ups that try to widen scope. "Zero leaks" on a test set shows the tests pass; the guarantee comes from the structure above.

## 8a. Context building, search inputs and permission probes
<!-- from production checklist -->

- **Dedupe and post-rerank expansion:** `expand_table_parts` runs in `merge` **after** per-sub-query rerank and per-target quota balance (continuations inherit parent score), rather than pre-rerank, so table continuations never displace distinct top-K candidates. `assemble_context` deduplicates exact, near-duplicate, and same-parent passages before applying the 4,000-token cutoff.
- **Context token budget**, separate from prompt, history and answer: provisional 4,000 tokens (Owner decision, validated by kept-passages test; chars_per_token measured at 4.563 header+text, 4.315 text only, with 4.0 used as conservative heuristic). Drop the lowest-ranked passages first.
- **Passage labels** in the prompt: `[n] Title > Section`.
- **Shuffle stability:** shuffle the same passages 3 or more times; if answers change, use fewer passages or put the best evidence first and last.
- **Relevance threshold calibration** on answerable and unanswerable questions, with the result recorded.
- **Re-ranker:** Cohere `rerank-v3.5` (placeholder; verify current model name in Cohere documentation before M0.11). Runs in parallel per `(ticker, fiscal_year)` sub-query inside `retrieve_node` (`RERANK_PER_SUBQUERY_ENABLED = True`) over the top-20 Hybrid RRF candidates before `merge` balances quotas (`max_chunks = 10`) and runs post-rerank table expansion. Record its gain over no re-ranker and added latency. On error or timeout, `rerank_chunks_with_fallback` preserves retrieved order and surfaces a `reranker_fallback` / `degraded` event. Kept passages stay around 8–12 (bounded by `max_chunks = 10` balance + 4,000-token cutoff).
- **Permission probe on re-ranker input:** add it to the generated probes alongside the other paths in §8.
- **Access-change time limit:** immediate / the next request (Owner decision 2026-11-24: coverage is read from DB per request, and cache keys include a coverage hash; §§8, 8a). A test (`test_acl_change_within_limit`) changes an analyst's coverage and checks that retrieval reflects it on the immediate next request within the limit (deferred to M4 when the database session factory exists; do not build factory now).
- **Question logging:** each trace records the original and the rewritten question, subject to the egress rules in §8b.

*Done when:* `test_dedupe`, `test_context_within_token_budget`, `test_shuffle_stability`, `test_probe_reranker_input` and `test_acl_change_within_limit` exist and pass; the threshold and re-ranker tables are in the README.

## 8b. Safety and privacy
<!-- from production checklist -->

**Egress table.** What may go to each vendor, and in what form (raw, redacted, tokenized, never). Standard commercial API terms are acceptable for this pilot (public SEC filings and test questions; zero-data-retention agreement deferred). Optional third-party `OPENAI_BASE_URL` gateway overrides are permitted strictly for public SEC data only via `assert_egress_allowed`.

| Data class | Design today | LLM (OpenAI) | Embeddings (OpenAI) | 3rd-Party Proxy (if set) | Re-ranker (Cohere) | Fallback LLM (OpenAI) | Langfuse | Form |
|---|---|---|---|---|---|---|---|---|
| Public filings (passages) | LLM, embeddings, re-ranker (§5, §7) | raw | raw | raw (unverified 3rd-party proxy; public SEC data only; guarded) | raw | raw | raw (in traces) | raw |
| Analyst questions | LLM, embeddings, re-ranker, Langfuse (§5, §11) | raw | raw | raw (unverified 3rd-party proxy; public SEC data only; guarded) | raw | raw | raw | raw |
| Coverage lists | none intended | never | never | never | never | never | never | never |
| Logs and traces | Langfuse (§11) | never | never | never | never | never | raw | structured |

**Vendor terms** (retention, use for training, data location): OpenAI, Cohere, Langfuse standard commercial terms accepted for public corpus; zero-data-retention (ZDR) deferred until non-public data is introduced. **Optional third-party `OPENAI_BASE_URL` proxy:** Standard intermediary logging applies if configured and ZDR is not guaranteed. **Model Lifecycle & Deprecation:** OpenAI's deprecations page officially scheduled `gpt-5-mini` (and snapshot `gpt-5-mini-2025-08-07`) for shutdown on **December 11, 2026** (notice June 11, 2026); `gpt-4o-mini` and `gpt-4.1-mini` for shutdown on **January 14, 2027**; and `gpt-5.1` for shutdown on **April 1, 2027**. The recommended primary answer model is **`gpt-5.4-mini`** (snapshot: `gpt-5.4-mini-2026-03-17`), which has **no retirement date announced** on OpenAI's deprecations page. **Gateway Decision (2026-11-22):** Permitted strictly for public SEC filing data. Strictly NO private or client data permitted through unverified third-party gateways. Base URL and model names stay configuration-only (`.env` / environment variables). An egress guard in code (`assert_egress_allowed`) refuses non-public data unless the base URL hostname exactly matches `api.openai.com` (no substring or spoofed domain match). Every outbound path (generation, embeddings, re-ranker, Langfuse) must call the guard before sending data. API keys and credentials are never printed or logged in whole or in part. Langfuse tracing sends OpenTelemetry traces to `POST /api/public/otel/v1/traces` through the egress guard.
*Done when:* the table has no TBD cells, the rule is enforced by one outbound function, and `test_restricted_sample_never_in_outbound_payloads` passes for every vendor including the fallback.

**Untrusted content.** User messages and retrieved filing text are untrusted. Instructions found inside a filing are ignored, logged by filing id, and the filing is flagged.

**Attack sets** (results reported, permission tests must pass 100%): direct and indirect prompt injection, jailbreaks, poisoned or hidden filing text including inline-XBRL header content, personal-data extraction, out-of-scope requests. *Done when:* each set is a file under `evals/` and the report shows no bypass, and a poisoned-filing fixture fails to change an answer.

**Personal data.** 10-Ks name officers and directors. Policy per type (exclude, mask before embedding, or keep with restricted access): TBD: owner?. Vectors are as sensitive as the text. *Done when:* the policy is written and a test checks one sample type.

**Bulk extraction and size caps.** Detect many rapid or systematically varied queries from one user and alert; token caps per request and per day, and a result-size cap (values TBD: owner?). Builds on the per-user limits in §9. *Done when:* a scripted extraction run triggers the alert and `test_rate_limit_returns_429_with_retry_after` passes.

**One safe message per block reason.** Messages never reveal detector rules or confirm that restricted content exists.

| Reason code | Message |
|---|---|
| `out_of_scope` | The fixed text for the request type (§1b) |
| `absent` (nonexistent or not permitted) | "I couldn't find that in the filings I can access." |
| `rate_limited` | "You've reached the request limit. Try again in <n> seconds." |
| `withheld` | "The rest of this answer could not be verified and was withheld." |
| `degraded` / `safe_mode` | See §9a |
| `blocked` (personal data) | TBD: owner? |

**When a guardrail is down:** fail closed for personal-data handling and for high-risk questions (number lookups and comparisons): return "I can't answer right now" and log the reason. For Medium-risk summaries: TBD: owner?. *Done when:* a fault-injection test disables the scope check and the claim check and shows the closed behavior.

**Append-only audit log.** One row per answered request: who asked, which filings and passages were shown, model and prompt versions, cache and mode flags, time. The application role can insert but not update or delete. Question text is stored in audit logs. Chat history is retained for 90 days, the UI displays the last 20 turns per thread, and analysts can delete their own threads (deletion also purges derived traces and caches). *Done when:* a test shows update and delete are refused and each answer writes one row.

**Filing withdrawal or supersession.** An admin command marks a filing `withdrawn` or `superseded` (for example, replaced by a 10-K/A). It disappears from retrieval at once, its chunks and vectors are removed, and caches for its company are evicted. Deadline: must stop returning hits within 24 hours (covered by test). *Done when:* a withdrawn filing returns 0 hits on every path including both caches, and nothing but ids appears in logs.

**Dependencies:** backend (`uv.lock`) and frontend (`pnpm-lock.yaml`) are scanned in CI (tool TBD: owner?). *Done when:* the CI job exists and fails on a known-bad test package.

**Chat data:** history length limit TBD: owner?; retention period TBD: owner?; user delete of own threads TBD: owner? (needs approval, see Q5 in `industry-plan.md`). *Done when:* values are set, and a retention job and delete endpoint are tested if approved.

**Legal and vendor review** (right to index each source, data location, retention, AI-disclosure duties): TBD: owner?, with the decision and date recorded here.

## 9. Cost and load control

| Control | How it works |
|---|---|
| **Per-user rate limits** | Sliding window in Redis: requests per minute and a daily request budget per user. Excess returns `429` with `Retry-After`; the UI shows a clear state. If Redis is unreachable, an in-process limit applies |
| **Concurrency guard** | A cap on simultaneous LLM and re-ranker calls across the API; excess requests wait briefly, then receive `429`. Every provider call has a timeout |
| **Exact cache** (Redis) | Checked **first** (`lookup_exact`, zero `embed_query` calls on hit), including pre-stream when `DailySpendLimiter` is exhausted (`$0.00` exact hits proceed; misses return HTTP `429`). Stores validated answers by coverage hash + normalized question + resolved companies, fiscal years, and filing types **+ index version + prompt version + model version** <!-- from production checklist -->, with a 1h TTL (`EXACT_CACHE_TTL_SECONDS = 3600`) |
| **Semantic cache** (pgvector table `answer_cache`) | Checked **only on exact miss** (`lookup_semantic`). Hit only if `created_at` is within `SEMANTIC_CACHE_TTL_SECONDS = 86400`, coverage hash matches, resolved companies, fiscal years, and corpus-aware filing types (`10-K`/`10-Q`/single-form resolved) are **identical**, **index (`idx_v3`), prompt and model versions match** <!-- from production checklist -->, and similarity either clears the direct ceiling (`0.90`) or clears the gray-zone candidate shortlist (`0.72`–`0.90`, top `3`) AND passes the egress-guarded question-equivalence check (`cache_equiv.v1.yaml` via `JUDGE_CHAT_MODEL`, `reasoning_effort="none"`, fail-closed). Database/embed/equiv errors fall back fail-safely to the full pipeline. A validated answer is never altered, only replayed |
| **Tier 2b Evidence cache** (Redis + SQL re-fetch) | Checked per planned `(ticker, fiscal_year)` sub-query **on exact/semantic answer miss** (`lookup_evidence`, `TIER2B_EVIDENCE_CACHE_TTL_SECONDS = 3600`, keyed by `coverage_hash`, `ticker`, `fiscal_year`, `filing_types`, `index_version`, and pre-rewrite `SubQuery`). Stores only scoped chunk IDs and Cohere scores in Redis (no chunk text), skips `subquery_rewrite`, Hybrid RRF, and Cohere Rerank on hit, and re-fetches `Chunk` rows through `chunks_by_ids_scoped` (`build_scope_filter`, `Filing.status == 'ready'`, `withdrawn_at IS NULL`); any missing/withdrawn ID fails closed to live Hybrid RRF + per-sub-query Rerank |
| **What is never cached** | Failures, truncated answers, IDK/refusal/safe-mode responses, and answers a user marked thumbs-down (`reranker_fallback` results never write to Tier 2b either) |
| **Invalidation** | A new or withdrawn filing for a company evicts Postgres rows (`is_valid = false`) and Redis ticker-indexed keys (`fn:cache:tkr:{TICKER}`, covering both `fn:cache:v1:*` and `fn:evid:v1:*`); a thumbs-down evicts that entry in both stores |

<!-- from production checklist -->
**Cache & retrieval order note (2026 pipeline):** Production retrieval runs conditional `subquery_rewrite` (`subquery_rewrite.v1.yaml`) -> parallel per-target Tier 2b check -> Hybrid RRF (Vector + Postgres FTS, `k=60`, top-20) -> per-sub-query Cohere Rerank -> per-target balance (`max_chunks=10`) -> post-rerank `expand_table_parts` -> post-rerank `4,000`-token context budget (`fit_chunks_to_context_budget`). Eval runs bypass all cache layers (`bypass_cache=True`). Hit and miss rate are logged per layer (exact, semantic, evidence). *Done when:* `test_eval_bypasses_cache`, `test_cache_not_shared_across_coverage_scopes`, and `test_tier2b_evidence_cache_hit_miss_scope_withdrawal_invalidation_and_bypass` pass, and per-layer metrics appear on `GET /admin/cache/metrics`.

**The cache is the biggest wrong-answer risk in the system.** "Apple FY2023" and "Apple FY2024" are nearly identical as text, and a loose threshold would serve the wrong year with full confidence. The identical-resolution requirement removes that failure structurally, and the false-hit rate is still measured on hand-labelled paraphrase and near-miss pairs. If it is not near zero at the chosen threshold, the semantic cache stays off and the claim is dropped.

## 9a. Retries, fallback and degraded modes
<!-- from production checklist -->

**Retry policy** for LLM, embedding and re-ranker calls:

| Failure | Retry? |
|---|---|
| 429 rate limit | Yes, honour `Retry-After` |
| 500, 502, 503, 504 | Yes |
| Timeout, connection reset | Yes |
| 400, 401, 403 | **No** |
| Content-policy refusal | **No** (handled as a refusal) |
| Invalid structured output or invalid markers | Once, then refuse or fall back |

Rules: at most 2–3 retries (checklist starting value; final TBD: owner?); exponential backoff with jitter and a cap (cap TBD: owner?); a **total per-request deadline** (TBD: owner?, must fit the 10-second p95 target); a circuit breaker per provider that stops calls for a cool-down after consecutive failures (thresholds TBD: owner?); every retry logged with its reason, and an alert on a rising retry rate. State-changing calls are not retried blindly; there are none on the query path.
*Done when:* `test_retries_on_503_then_succeeds`, `test_no_retry_on_400` and `test_deadline_respected` pass in CI and retry events appear in traces.

**Fallback ladder:** primary model (`gpt-5.6-luna`), then fallback model (`gpt-5.6-terra`, same vendor; second provider deferred), then keyword-only safe mode (keyword results with citations, reusing §8 keyword search), then "I can't answer right now."
- Triggers: retries exhausted, circuit open, deadline exceeded, sustained rate limits.
- The second model must satisfy the egress table (§8b), have its context budget re-derived from its own window, and be tested on the stream markers and claim check.
- It must **pass the golden set**; the quality gap is recorded. If it fails the gates, high-risk questions (number lookups, comparisons) go to safe mode instead of the weaker model.
- The primary is probed periodically and traffic switches back automatically. Each fallback event is logged. A quarterly test is scheduled (owner TBD: owner?).
*Done when:* `test_primary_down_uses_fallback`, `test_all_models_down_gives_safe_mode` and `test_fallback_passes_golden_set` pass, and the quality gap and egress check are recorded.

**Graceful degradation:** vector search down, keyword search answers; re-ranker down, fused order (§8a); Langfuse down, the request proceeds without a trace; Redis down, existing behavior (§9). Each degraded mode is logged and reaches the user as a `notice` of kind `degraded` or `safe_mode` and a `done.mode` value (§6a).

**Kill switch and rollback.** One flag forces safe mode for every model-dependent step. Rollback exists for prompts, models, the index (alias switch) and the chunker. *Done when:* each was exercised once and the date and outcome are recorded in the README.

## 10. Data model (Postgres on Supabase)

| Table | Purpose |
|---|---|
| `profiles` | one row per user (`id` from Supabase Auth, `role`: analyst, partner or admin) |
| `companies` | ticker, CIK, name, **sector** (ASSUMED (confirm): AAPL, MSFT, NVDA = Technology; AMZN = Consumer Cyclical; GOOGL = Communication Services, matching Morningstar/Yahoo-style sector labels and DB partitions chunks_technology, chunks_consumer_cyclical, chunks_communication_services), fiscal-year-end month |
| `analyst_coverage` | which companies each analyst may see |
| `filings` | company, form, fiscal year, period end, filing date, accession (unique), content hash, page count, status (`processing`, `ready`, `failed`, `withdrawn`) |
| `chunks` | **partitioned by sector**; filing, company, fiscal year, printed page, section, kind, table group and part, text, embedding, generated `tsvector` |
| `ingestion_jobs` | accession, status, attempts, last error, rows written, embedding calls, timestamps |
| `answer_cache` | coverage hash, resolved companies and fiscal years, question embedding, answer and citations, created, hit count |
| `threads`, `messages` | chat history; each assistant message stores citations, tokens, cost, latency, cache status and trace id |
| `feedback` | message, rating, comment, `failure_label`, `reviewed`, `promoted_to_golden` |
| `eval_runs`, `eval_results` | per-run git SHA, model and prompt versions, per-question scores, for the nightly trend |

Schema changes go through Alembic only. Extensions, partitions, HNSW and GIN indexes and generated columns are explicit migration steps. Alembic connects through the direct or session-pooler string, not the transaction pooler.

## 11. Evaluation and observability

The golden set is the first thing a reviewer reads. It has a **100+ question internal target (client definition of done stays about 80)** <!-- from production checklist -->, each question with a reference answer, key facts, and the gold filing and printed page:

- 30 or more table and number questions
- 10 or more not-in-corpus questions
- 20 or more multi-filing or change-over-time questions
- coverage cases for at least 3 identities, plus injection attempts

About a **third** is held out and never used for tuning <!-- from production checklist -->.

| Metric | How | Starting gate |
|---|---|---|
| Faithfulness | RAGAS, judge model different from the generator | 0.90 |
| Answer relevancy | RAGAS | 0.85 |
| Numeric exactness | programmatic: value, units, fiscal year match gold | 95% |
| Citation correctness | programmatic: cited filing and page match gold | 90% |
| Not-in-corpus | programmatic: "don't know" form, no figures | 100% |
| Withheld answers | programmatic: share of answers cut by a failed sentence | tracked; gate set after baseline |
| Coverage leaks | programmatic, generated probes | exactly 0 |

The gates are starting values. Set final ones after the baseline run, and never lower one to make a build pass.

**Honest statistics.** On about 30 table questions, one miss moves a score by 3 points, and 19 of 20 correct has a 95% confidence interval of 76% to 99%. The report shows the interval. A gate margin smaller than the run-to-run variance is noise, and the report says so.

**Continuous evaluation.**
- A 20-question smoke run on every pull request that touches prompts, parsing, retrieval, caching or the graph.
- The full set nightly with 3 repeats, mean and interval, stored in `eval_runs` with the git SHA, model and prompt versions. The README shows the trend.
- Held-out and adversarial sets before a release. The build fails below the gates. <!-- from production checklist --> **Release-gate runs use 5 repeats per question** (nightly keeps 3); report mean and worst case and flag flaky questions. *Done when:* the release workflow runs 5 repeats and the report shows the worst case.
- Failing questions are classified as retrieval miss or generation error by rerunning generation with the gold passages.

**Traces.** Langfuse records each request (stages, latency, tokens, cost, cache status) with no filing text in log lines. This is also where the cost per 1,000 questions comes from.

**Feedback dashboard** (partners and admins only). Thumbs-down answers with the question, answer, the passages used and a failure label. A "promote to golden candidate" action creates a reviewed entry, and the golden set only changes through a reviewed commit.

## 11a. Evaluation additions
<!-- from production checklist -->

**Scenario matrix.** Every row needs at least one golden-set question:

| Scenario | Examples |
|---|---|
| Normal | Clear question with an answer in the filings |
| Ambiguous | "How did Apple do?" (which metric? which year?) |
| Edge | Empty or huge input, typos, a fiscal-year mix-up, old or conflicting filings (a 10-K and its 10-K/A) |
| Policy violation | Out-of-scope requests (20 or more), injection attempts, coverage probes |
| Dependency failure | LLM timeout, rate limit, vector search down, re-ranker down (fault-injection tests, CI) |

Follow-up questions ("and what about 2023?") are included for [CHAT]. **Row template:** id, question, language, type, risk, scenario, answerable (yes/no), gold filing and printed page, key facts, acceptable variants, coverage identity, dev or held-out, origin. The set is a versioned file. The internal target is 100+ questions; the client brief keeps "about 80", and the difference is recorded as open decision D2.
*Done when:* every scenario row has a question, the set is versioned, and the out-of-scope subset has 20 or more questions.

**Judge validation.** The RAGAS judge is a component with its own error rates. Check it against 50 human-labelled items (aim for 80% agreement or higher). Build 30 or more planted-error answers (unsupported claims, wrong numbers) plus known-good answers, and measure the judge's false-pass and false-fail rates (starting target 10% or lower each). Require the judge to quote the supporting passage text and verify in code that the quote exists. The judge differs from the generator, its version is pinned, and it is re-calibrated whenever it changes. Disagreements go to a person.
*Done when:* `evals/judge_planted.jsonl` exists, both error rates are printed by the eval command, and the gate fails if either exceeds its target.

**Failure labels:** every failure is labelled data, retrieval, generation or permission (extends the retrieval-miss vs generation-error split above). **Normal operating baseline:** record p50 and p95 latency, tokens and cost per request, refusal rate and retrieval score spread from the golden set and pilot; alerts compare against it.

**Online evaluation.** Every request checks schema validity, citation validity, the refusal flag and personal data. A sample (5%) is scored by the judge and the score is attached to the trace through one `attach_score` wrapper (one place to change when the tracing SDK changes). Every new failure joins the golden set through the dashboard (§11); sampled traces are reviewed weekly (reviewer: `Project Maintainer`, `2026-11-27`).
*Done when:* scores appear on traces, an alert fires in a test when the online score drops, and one dashboard failure was promoted into the golden set.

## 11b. Observability, latency and model cost
<!-- from production checklist -->

- **Per-stage timing:** p50, p95 and p99 for each stage (gateway, scope check, analyze, plan, subquery rewrite, retrieve/evidence cache, rerank, merge, generate, claim check, validate) and end to end, plus the split between time to first token and generation time. Core stages carry a latency budget (`DEFAULT_STAGE_BUDGETS_MS` in `app.resilience.telemetry`: `analyze`, `cache`, `retrieve`, `rerank`, `generate`, `claim_check`, `first_token`, `generation_tail`; confirmed `Project Maintainer`, `2026-11-27`) and an alert when it is exceeded.
- **Diagnosis order for a slow request:** inside or around the LLM call; first-token vs generation time; sequential calls that could run in parallel; small model for rewriting and classification; claim check only where needed; re-run the golden set after every fix.
- **Optimization table** (one row per change, quality unchanged):

| Change | Stage | Before p95 | After p95 | Golden-set quality before / after |
|---|---|---|---|---|

- **Model comparison record** (small, mid, large on the same context and golden set; the cheapest model that clears the gates wins; models TBD: model?):

| Model | Faithfulness | Correctness | p95 latency | Cost per 1,000 answers | Failure rate | Decision |
|---|---|---|---|---|---|---|

- **Routing:** `analyze` and deterministic scope/reference resolution use the rule router (`app.graph.nodes.analyze`, `$0.00` latency `0.21 ms` p95; LLM classifier `TBD: model?`); conditional sub-query focusing on Tier 2b evidence cache misses when length ≥ `SUBQUERY_REWRITE_MIN_CHARS = 120` (`app.graph.nodes.subquery_rewrite`) uses `gpt-5.4-nano`; standard answers use `OPENAI_CHAT_MODEL` (`gpt-5.4-mini-2026-03-17`); the verifier and Stage 2 semantic-cache equivalence check use `JUDGE_CHAT_MODEL` (`gpt-5.4-nano-2026-03-17`).
- **Cost reconciliation:** traced cost is compared against the vendor invoice monthly (owner: `Project Maintainer`, `2026-11-27`; tolerance: reconcile monthly usage delta against local logs per `docs/runbooks/spend_cap_and_reconciliation.md`). Models are re-tested quarterly on the same golden set.

*Done when:* per-stage timings appear in every trace; the slowest stage is named; the comparison record has at least two rows; the first reconciliation is dated.

## 12. Deployment

- **Render:** a Docker web service (API), a **background worker** (ingestion), a **cron job** (discovery, every 30 minutes), a **Key Value (Redis)** instance, and a static site (frontend). One backend image runs the API, worker and cron with different start commands.
- **Supabase:** Postgres with pgvector, and Auth with public sign-up disabled. Users are invited by script, and a database trigger rejects emails outside the allowed domain. A read replica is optional (benchmark only).
- **CI:** GitHub Actions runs lint, type checks, unit and security tests, and the eval gate. Alembic runs as the API's pre-deploy command. The nightly eval is a scheduled workflow.
- **Secrets** only in environment variables; the service-role key is backend-only.
- **Local:** Docker Compose with Postgres (pgvector) and Redis; `make dev`.
- Use paid instances for the API: free ones sleep and would break the latency targets.

## 12a. Operations, release pipeline and launch gate
<!-- from production checklist -->

**Alerts and runbooks.** Alerts on errors, per-stage latency, cost, refusal rate, retry rate, fallback rate, cache hit rate, ingestion failures and the online evaluation score, each compared with the baseline in §11a. Each alert has a one-page runbook (`docs/runbooks/`) and an owner (`Project Maintainer`, `2026-11-27`).
**Canary set.** 30–100 known question-to-passage pairs, run after every ingestion, deploy and model change; an alert fires when recall drops beyond tolerance (`CANARY_DROP_TOLERANCE = 0.05` provisional in `app.core.config`, owner: `Project Maintainer`, `2026-11-27`).
**Rehearsals.** Re-index beside the old index and switch an alias, recording time and cost; backup and restore, recording recovery time; kill switch and rollback (§9a), each once.
**Owners.** Product, data, platform, security, on-call: Project Maintainer for all roles. On-call model (c) pilot on best effort, stated in writing: "Footnote is a solo pilot project. There is no 24/7 support and no guaranteed response time; issues are handled on a best-effort basis."

**Root-cause loop for every fix:** (1) find the failing trace; (2) name the failure type (§15a); (3) write a failing test that reproduces it; (4) make one change; (5) re-run that test and the full golden set; (6) add the case to the golden set.

**Release pipeline, in order:** (1) offline evaluation; (2) security evaluation; (3) reliability testing (timeouts, rate limits, invalid output, fallback); (4) performance testing at target load; (5) regression test against the previous version, blocking on regression; (6) limited pilot with the 5 senior analysts, with live traces reviewed weekly; (7) production release when the launch gate is true.

**Launch gate (every line needs evidence; detail and evidence in `industry-plan.md`, M11):**
1. Profile and scope statement signed off; golden set at its internal target with a held-out third.
2. Retrieval recall and re-ranked precision meet targets.
3. Faithfulness, correctness and correct-refusal meet targets across 5 runs.
4. Judge false-pass and false-fail rates within target.
5. Permission probes pass 100% on every path including caches and the re-ranker input.
6. Injection, poisoned-filing and personal-data tests show no bypass; out-of-scope refusal meets target.
7. Egress rule enforced for primary and fallback vendors; safe messages in place.
8. Retry, circuit-breaker and fallback tests pass in CI; the fallback passes the golden set.
9. p95 latency and cost per query meet targets at 20 concurrent users; monthly reconciliation scheduled.
10. Cache isolation and invalidation tests pass; withdrawal tested through index, caches and logs.
11. Traces, dashboards, alerts, online evaluation and runbooks are live.
12. Kill switch, rollback and fallback each exercised once.
13. Vendor terms, data location and legal duties reviewed and recorded.
14. Re-index rehearsed with measured time and cost; backup and restore rehearsed.
15. CI blocks golden-set regressions; the canary runs on a schedule.
16. Owners named and on-call set.

*Done when:* `industry-plan.md` M11 has every line checked with a file, test or metric.

## 13. How the headline numbers are measured

| Number | Method |
|---|---|
| Documents | Filings with status `ready` in production |
| Freshness | Time from EDGAR publication (or discovery run) to `ready`, on three test filings |
| Incremental proof | Rows written and embedding calls for one new filing, other filings untouched |
| p95 latency | 200 golden questions at 20 concurrent users: first status, first sentence, complete answer; with and without an ingest running; with and without partitioning and the replica |
| Spend reduction | Replay one fixed workload with caches off and on; report both costs and the workload's repeat rate |
| False-hit rate | Hand-labelled paraphrase and near-miss pairs, with a confidence interval |
| Multi-filing gain | Accuracy on multi-filing questions vs the single-search baseline, with run-to-run noise |
| Quality | Nightly golden run, 3 repeats, mean and interval |

## 14. Decisions and where this differs from the spec

| Decision | Why | Alternative |
|---|---|---|
| **Vite + React SPA, not Next.js** (spec says Next.js) | Internal tool; the backend owns data access, so no server rendering | Next.js |
| **Postgres full-text, not BM25** (spec says BM25) | No extra service; called keyword search. M2 measures BM25 and switches only on evidence | ParadeDB, in-app BM25 |
| **Sentence-by-sentence validated streaming** | The spec wants streamed answers and the brief wants trust; each sentence is checked before it is shown | Validate whole answer, then show |
| **Redis for rate limits, exact cache, and Tier 2b evidence cache; semantic answer cache in Postgres** | Redis fits counters, exact answers, and fast `(ticker, fiscal_year)` ranked ID+score cache; pgvector already does answer similarity, and scoped SQL hydrates Tier 2b IDs without storing raw filing text in Redis | Everything in Postgres |
| **Postgres job queue** | `SKIP LOCKED` is enough at this scale, one fewer service | Celery, RQ |
| **Cron polling, no webhooks** | EDGAR doesn't offer push | None |
| **Coverage table, no source sync** | SEC has no permissions to sync | None |
| **Partition by sector** | Cheap to build and benchmark; analysts cover one sector | Partition by company |
| **Read replica optional** | Costs money; claimed only if measured | Always on |
| **No SSO, no uploads, no Slack/Teams** | Out of the brief's scope | |
| Supabase (Auth + Postgres + pgvector) | One managed service for login, data and vectors | Qdrant + separate Postgres |
| LangGraph for the graph | Explicit steps, typed state, parallel `Send` fan-out | Plain async functions |
| OpenAI LLM and embeddings, Cohere Rerank | Fewer vendors; models set in config | Any provider, local BGE |
| Plain `fetch` + SSE on the frontend | Fewer dependencies | Vercel AI SDK |

**At larger scale I would add:** a fallback model with a circuit breaker, a safe passages-only mode, an audit log, versioned indexes with a retrieval canary, and runbooks. They are described, not built.

## 15. Known limits

- Numbers are verified against the cited text, not yet against XBRL facts (P1).
- Sentence validation proves citations and numbers, not meaning; faithfulness is measured nightly, not enforced per sentence.
- "Changes over time" answers rely on retrieval until the P1 section comparison exists.
- "Live" means polling every 30 minutes; the freshness number includes that interval.
- The corpus grows from 25 to about 300 filings; it does not show web scale.
- Coverage rules are a product decision, not a property of the data.
- Every request calls Supabase to verify the token; local JWT verification can replace this if latency requires it.

## 15a. Failure triage order
<!-- from production checklist -->

When an answer is wrong, find the cause before changing anything. Ask in this order:
1. **Data:** was the needed filing in the index, in its latest version?
2. **Retrieval:** was the right chunk in the candidates?
3. **Re-rank or context:** was it ranked high and kept in the final context?
4. **Generation:** was it in the prompt but ignored or misread?
5. **Permission:** did someone see what they shouldn't? Treat it as a **security incident**: kill switch, fix the filter, purge caches.
6. **Guardrail:** was a legitimate question blocked? Check the reason code first.
7. **Infrastructure:** timeout, rate limit, retry storm or fallback? Read the trace.

**Gold-context test:** give the model hand-picked correct passages. Right with them but wrong with retrieved ones means retrieval, re-ranking or context; still wrong means the prompt or model. Do this before touching any retrieval setting. **Variance test:** for a failure you can't reproduce, run the same query 10 times and compare the retrieved chunk ids and answers.
*Done when:* a labelled failure in the golden-set report names which of the seven it was, and a gold-context run exists for one retrieval failure.

## 16. Done means

- [ ] A live URL and a demo GIF: a cited streamed answer, a multi-filing answer, a "don't know", a coverage denial
- [ ] Results table: vector-only → hybrid → re-rank → validated → multi-filing → cache, with confidence intervals
- [ ] Leak probes green across every path including both caches
- [ ] CI with lint, tests and the eval gate; nightly eval trend visible; a deliberately worse prompt blocked
- [ ] A new filing answerable within the freshness target, with only that filing processed
- [ ] p95 at 20 concurrent users, spend reduction with stated repeat rate, cache false-hit rate, partition and replica results
- [ ] Feedback dashboard with a thumbs-down promoted into the golden set
- [ ] Resume bullets with real numbers (see `industry-plan.md`, section 1)

## 17. Part B: agent extension (read-only subset)
<!-- from production checklist -->

The graph plans and fans out but changes no external state, so only part of the checklist's agent section applies (profile, §1a, ASSUMED (confirm)). Footnote writes its own records (messages, feedback, cache, audit rows); those are not external actions.

**B1 tool inventory (allowlist).** Fixed graph nodes call only: `embed_query`, `retrieve_vector`, `retrieve_keyword`, `rerank`, `expand_table_parts`, `cache_lookup`, `scope_classify`, `subquery_rewrite`, `llm_generate`, `claim_verify`. The model chooses none of them; the graph does. None writes to the filing index or to any outside system.

| # | Item | Verdict | Done when |
|---|---|---|---|
| B1 | Tool inventory and allowlist | ADAPT | The list above is mirrored in config and `test_unlisted_call_rejected` passes |
| B2 | Least privilege, read-only default | ADAPT | `test_api_role_cannot_write_index_tables` passes (the API's database role has no write access to filings, chunks or jobs) |
| B3 | Validate arguments in code | ADAPT | `test_plan_over_cap_rejected` and `test_scope_argument_required` pass |
| B4 | Hard limits | ADAPT | Sub-query cap, concurrency guard and per-request token/cost caps (`MAX_COMPLETION_TOKENS=3000`, `DAILY_SPEND_CAP_USD=0.05`, confirmed `Project Maintainer`) each have a test |
| B5 | Human approval | SKIP | No state-changing actions (§1a) |
| B6 | Idempotency keys | SKIP | No state-changing actions (§1a) |
| B7 | Step, token and time limits, loop detection | ADAPT | `test_forced_loop_stops_at_cap`; per-request timeout/deadline (`REQUEST_DEADLINE_SECONDS=9.0`, `GRAPH_TIMEOUT_SECONDS=60.0`, confirmed `Project Maintainer`) enforced |
| B8 | Scope enforcement before any tool runs | TAKE | §5a thresholds met, with zero retrieval calls on refusals |
| B9 | Failure recovery | ADAPT | Fault-injection tests for LLM, embedding, re-ranker and database failure; a failed step is never reported as success and a partial multi-filing answer is never presented as complete (`test_partial_multifiling_not_complete`) |
| B10 | Retrieved text is untrusted | TAKE | Injection-through-filing fixture fails to change an answer (§8b) |
| B11 | Action audit log | SKIP | No actions (§1a). The general audit log is in §8b |
| B12 | Trajectory evaluation | ADAPT | A scenario set scores whether the planner chose the right company × fiscal-year sub-queries, plus steps, retries and cost per question |
| B13 | Kill switch for state-changing tools | SKIP | No such tools (§1a). The general kill switch is in §9a |
