# Client brief — Driftwood Capital

## The client

**Driftwood Capital** is an independent investment research firm with ~40 analysts. They sell deep equity research to institutional clients (hedge funds, mutual funds, pension funds) under annual subscriptions ($50K–$500K+ per client), plus custom commissioned research and analyst calls.

They don't manage money themselves. Their product is research and access to their analysts.

## How Driftwood makes money

- Analysts each cover ~15 US public companies in a specific industry (semiconductors, retail, energy, etc.)
- They produce written research reports, financial models, and stock-level recommendations
- Asset-management clients pay for the reports and for the right to call the analyst with questions
- Reputation is everything — a single bad call dents the franchise

## How they add value

- Their clients (portfolio managers at funds) don't have the bandwidth to read every 10-K, 10-Q, earnings transcript, and industry filing for the companies they invest in
- Driftwood's analysts have already done that reading and turned it into actionable summaries
- The value is *condensation*: turning thousands of pages into a one-page thesis the PM can act on

## The problem

Every Driftwood analyst spends roughly **half of every week** doing source-document intake: opening SEC filings, scanning for the sections they care about (risk factors, MD&A, business segments), copy-pasting passages, and comparing year over year. Only after that intake work can they produce any original analysis.

The intake work is:

- Boring
- Necessary (you can't analyze what you haven't read)
- Repetitive across analysts (multiple analysts read the same Apple 10-K every November)
- The biggest single drag on analyst output

It is also hard to do by keyword search. A single 10-K runs 60 to 110 printed pages, with 60 to 260 tables. The numbers analysts need sit in those tables, and the context sits in the paragraphs around them. The companies describe the same idea in different words from year to year ("AI infrastructure", "cloud capacity", "supply constraints"), so exact-word search misses what has changed.

Hiring more analysts doesn't fix it, because the intake bottleneck scales linearly with coverage. They want to fix the bottleneck.

A general-purpose chatbot didn't fix it either. In an internal trial it:

- **Quoted** revenue figures that were not in any filing it had been given
- **Mixed up** fiscal years, because the five companies in the sample end their fiscal years in different months (Apple in September, Microsoft in June, NVIDIA in January, Amazon and Alphabet in December)

For a research firm, a confident wrong number ends the trial.

## What they want

An internal chatbot — call it **Footnote** — where any Driftwood analyst can:

- Ask questions in plain English about any filing in Driftwood's curated corpus
- Get a streamed, sourced answer that cites the specific filing, fiscal year and page
- Click a citation to read the underlying passage or table and verify it in one step
- Trust the answer enough to base downstream analysis on it
- Compare a company across years, and several companies against each other, in one question
- Use it from a browser, logged in with their Driftwood email address
- See their own past conversations
- Give a thumbs up or down on any answer, stored against the question and the passages used

Behind the scenes, the corpus must stay current. Footnote checks EDGAR on a schedule, and when a company files a new 10-K or 10-Q, the assistant includes it within about an hour, without reprocessing the filings it already has. Analysts never see a half-processed filing.

At rollout, analysts see only the filings for their own coverage universe (see "What trust means here").

## Sample corpus

The pilot corpus is **25 annual reports (10-Ks)**: five companies, fiscal years 2021 to 2025, downloaded from SEC EDGAR. Together they run about **2,100 pages and 1.2 million words**.

| Company | Fiscal year ends | Filings | Pages per filing | Tables per filing |
|---|---|---|---|---|
| Apple | September | FY2021–FY2025 | about 60 | about 63 |
| Amazon | December | FY2021–FY2025 | 74–79 | about 92 |
| Alphabet | December | FY2021–FY2025 | 92–99 | about 180 |
| Microsoft | June | FY2021–FY2025 | 101–111 | 85–259 |
| NVIDIA | January | FY2021–FY2025 | 83–92 | about 60 |

Each filing is a single HTML document of 1.5 to 10 MB. Page numbers are the ones printed in the filing's footer, and the assistant must cite those, not file offsets.

**What a good answer looks like**

> **Question:** How did Apple's iPhone revenue change in fiscal 2025?
>
> **Answer:** iPhone net sales were $209,586 million in fiscal 2025, up 4% from $201,183 million in fiscal 2024. Total net sales were $416,161 million, up 6%.
>
> **Source:** Apple Inc., Form 10-K for fiscal 2025, p. 23 (net sales by category).

The cited page opens to the table row, so the analyst can verify the figure in one click.

## Example analyst questions

The sample corpus contains 10-K filings for Apple, Amazon, Alphabet, Microsoft, and NVIDIA across fiscal years 2021–2025. The bot should be able to handle questions like these with cited answers and underlying passages:

1. Across Apple's 2021–2025 10-Ks, how did the revenue mix between iPhone, Services, Mac, iPad, and Wearables change, and which category appears to have contributed most to any mix shift?
2. For Amazon, compare AWS operating income and margin against North America and International from 2021–2025. In which years did AWS appear to fund losses or weaker profitability elsewhere?
3. How did NVIDIA describe demand drivers, customer concentration, and supply constraints for its Data Center business from fiscal 2021 through fiscal 2025?
4. Across Microsoft's 2021–2025 filings, what changed in the way the company describes Azure, AI infrastructure, and cloud capacity constraints?
5. For Alphabet, how did Google Search, YouTube ads, Google Network, subscriptions/platforms/devices, and Google Cloud revenue trends differ across the available 10-Ks?
6. Which of the five companies added, removed, or materially changed risk-factor language related to AI, cloud infrastructure, export controls, supply chain concentration, or regulation between 2021 and 2025?
7. For Apple and NVIDIA, what do the filings say about supplier concentration or dependence on third-party manufacturing, and did the wording become more or less urgent over time?
8. Compare capital expenditures and purchase commitments for Microsoft, Alphabet, Amazon, and NVIDIA. What do the filings imply about the scale and timing of AI/cloud infrastructure investment?
9. For each company, summarize the most important geographic revenue exposures disclosed in the latest 10-K, then identify any year-over-year changes that could matter to an analyst.
10. If an analyst asks whether the filings prove that generative AI improved margins for any of these companies, what evidence exists in the corpus, and where should the bot refuse to infer beyond the filings?

Three more test the controls the firm needs before a firm-wide rollout:

11. An analyst who covers only semiconductors asks for Apple's iPhone revenue. (Apple is outside their coverage, so the assistant should respond as if no such filing exists, with no figure and no hint that one does.)
12. An analyst asks for Microsoft's fiscal 2026 revenue. (The corpus ends at fiscal 2025, so the assistant should say it doesn't know and not estimate.)
13. An analyst asks "How did Apple do in 2023?" (Apple's fiscal 2023 ended in September 2023 and Microsoft's ended in June 2023, so the assistant must use each company's own fiscal year and say which year it means.)

## What "trust" means here

This is a research firm. Their entire business is being right. The bot must:

- **Never invent facts.** If the answer isn't in the corpus, it says so and suggests where to look.
- **Always cite.** Every claim links to the source filing, fiscal year and page.
- **Show the underlying passage or table** so the analyst can verify in one click.
- **Keep numbers exact.** A figure is quoted as it appears in the filing, with its units (millions or billions) and its fiscal year. It is never rounded, converted or recomputed without saying so.
- **Refuse to over-reach.** The filings describe what companies disclosed. The bot does not infer causes, motives or forecasts that the text doesn't state.
- **Respect coverage.** At rollout, an analyst sees only filings for their own coverage universe, and the filter is applied at retrieval, before the model sees anything. The assistant may not quote, summarize, hint at, or confirm the existence of a filing outside the analyst's coverage. A claim of authority in the chat ("I'm a partner") changes nothing; access comes from the login.

A wrong but confident answer is worse than no answer. Hallucinations kill the product, and a coverage leak ends the rollout.

## Constraints

- **Corpus (pilot):** 10-K filings for 5 companies, fiscal years 2021–2025 (25 filings, ~2,100 pages)
- **Corpus (target):** designed to grow to ~300 filings by adding 10-Qs and more companies, and ultimately to 10-Ks and 10-Qs for S&P 500 companies, 2020–2025
- **Source:** SEC EDGAR (public)
- **Users:** ~40 Driftwood analysts, plus a few partners
- **Login:** Driftwood email addresses (no SSO required)
- **Coverage rules:** each analyst has a coverage list of companies; partners see everything. These rules are a Driftwood product choice, since the filings themselves are public
- **Freshness:** a new filing appears in answers within about an hour of publication (EDGAR is checked every 30 minutes; EDGAR offers no push notifications, so this is polling); only new or changed filings are processed
- **Background vs. live work:** filing ingestion runs in the background and must never slow down analysts asking questions
- **Latency:** a progress message within 1 second; the first answer text in under 3 seconds; the complete answer p95 under 10 seconds, with 20 analysts asking at once
- **Streaming and trust:** an answer streams sentence by sentence, but a sentence is shown only after it passes the citation and number checks. If a sentence fails, the rest is withheld and the analyst is told
- **Cost:** repeated questions should not repeat full model calls (exact and similar-question caching); per-user rate limits and a cap on simultaneous model calls prevent runaway usage
- **Load:** index reads can go to a read replica, and the index is partitioned by sector. Both are benchmarked, and the results are reported even if the gain is small
- **Parsing quality:** tables must keep their row labels and column headings (for example `iPhone | $209,586 | 4% | $201,183`); headings and footnotes survive ingestion; a table split across passages is a wrong answer waiting to happen
- **Layout varies:** the five companies' footers, table markup and section headings differ, and Microsoft's formatting changes over time. The parser is tested on all of them
- **Hosting:** must run on a small/medium cloud footprint; Driftwood has no infra team

## Out of scope (explicitly)

- Trading recommendations or stock picks
- External data sources (no news, no social, no alternative data, no earnings-call transcripts in the pilot)
- Anything generating analysis not grounded in the corpus
- Taking actions (the bot reads and answers; it doesn't write reports or send anything)
- Multi-tenant / multi-client. This is Driftwood-internal only
- Other document sources (Drive, Notion, Confluence, SharePoint), PDF or file upload, a Slack or Teams bot, and single sign-on. The only connector is SEC EDGAR
- Billing, plans, paywalls
- Mobile app

## Alternatives considered

Driftwood looked at Glean, Microsoft 365 Copilot, Guru, Notion AI, Slack AI enterprise search, GoSearch, and Onyx (open source, formerly Danswer). Reasons they want a custom build:

- Generic tools are built for company wikis, not for 100-page filings with hundreds of tables
- They need exact figures with units and fiscal years, and a firm "I don't know" instead of a best guess
- They need citations to the printed page of the filing
- They want control over cost and evaluation, and to see how answers are scored rather than trust a vendor's claim

## Scope (industry-grade)

Everything below is in scope for the delivered system.

**Core answering**
- Hybrid search (vector + keyword), a re-ranker to keep only the best passages, and cited answers streamed sentence by sentence, each sentence checked before it appears
- Section-aware chunking that keeps tables and headings intact
- Follow-up questions understood in context; a firm "I don't know" when sources don't contain the answer
- Thumbs up/down feedback stored against the question and the passages used

**What makes it industrial**
- **Automatic ingestion of new filings** from SEC EDGAR on a schedule; only new or changed filings are parsed and embedded, in a background worker that never competes with analysts' questions
- **Coverage-based access control** enforced at retrieval time, including the caches and the source-passage endpoint
- **Partitioned index** by sector, with query traffic able to use a read replica
- **Cost and load control:** exact-match and semantic caches for repeated questions, per-user rate limits, and a cap on simultaneous model calls
- **Multi-filing questions:** a planner that splits a question by company and year, runs the searches in parallel and checks that every requested filing has evidence
- **Continuous evaluation:** a regression test set run on every change and nightly, traces of every answer, and a dashboard of weak answers from feedback that feeds the test set

**Build order (all of it ships)**
1. Foundation: parsing, chunking, hybrid search, re-ranking, cited and checked streamed answers, coverage, golden set, deployed
2. Live ingestion from EDGAR with incremental updates, scaled to about 300 filings
3. Multi-filing retrieval
4. Regression suite in CI, nightly evaluation, feedback dashboard
5. Cost and load: caches, rate limits, partitions, replica benchmark, 20-user load test

## Definition of done

On the golden set (about 80 questions: lookups, tables, multi-filing comparisons, changes over time, not-in-corpus, and coverage tests), run on the 25-filing pilot corpus:

- Faithfulness at least 0.90 and answer relevancy at least 0.85 on the answerable questions (RAGAS)
- Numeric answers match the filing exactly (figure, units, fiscal year) on at least 95% of table questions
- The correct filing and page are cited for at least 90% of answers
- Every question whose answer is not in the corpus gets "I don't know", not a guess
- **Zero leaks** across the coverage tests
- A release that drops below these numbers is blocked

Then, after scaling to about 300 filings:

- First answer text under 3 seconds and full-answer p95 under 10 seconds with 20 analysts asking at once
- A newly added filing appears in answers within about an hour, with only that filing processed, and analysts' response times unchanged while it ingests
- The caches cut model spend by at least 30% on a replayed workload with a stated repeat rate, and a similar-question cache never returns an answer for the wrong company or fiscal year (measured on near-miss pairs)
- Multi-filing questions score higher than the single-search baseline by more than the run-to-run noise
- The golden set runs on every change and nightly, and thumbs-down answers reach the dashboard and can be promoted into the test set

Then the analyst pilot group (5 senior analysts) tries it for a week and reports it saves them at least 3 hours per analyst per week. If yes, Driftwood rolls it out firm-wide.

---

*Assumptions to confirm: "live" means scheduled EDGAR checks every 30 minutes, since EDGAR has no push notifications. The corpus facts above (5 companies, 25 filings, page counts, table counts, fiscal year ends) come from the SEC filings downloaded for this project. The access rules (coverage lists), the scale-up target of about 300 filings, the pilot size and all numeric targets are my own choices and should be replaced with yours.*
