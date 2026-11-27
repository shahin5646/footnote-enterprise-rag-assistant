# AGENTS.md

Behavioral guidelines to reduce common LLM coding mistakes, followed by the project rules for Footnote. This file is read first by every coding agent. It is deliberately short; details live in the files it points to.

**Tradeoff:** These guidelines bias toward caution over speed. For trivial tasks, use judgment.

## 1. Think Before Coding

**Don't assume. Don't hide confusion. Surface tradeoffs.**

Before implementing:
- State your assumptions explicitly. If uncertain, ask.
- If multiple interpretations exist, present them - don't pick silently.
- If a simpler approach exists, say so. Push back when warranted.
- If something is unclear, stop. Name what's confusing. Ask.

*In Footnote:* a value written `TBD: owner?` or `ASSUMED (confirm)` in the docs is an open question, not a blank to fill. Ask; never invent a model name, price, threshold or vendor term.

## 2. Simplicity First

**Minimum code that solves the problem. Nothing speculative.**

- No features beyond what was asked.
- No abstractions for single-use code.
- No "flexibility" or "configurability" that wasn't requested.
- No error handling for impossible scenarios.
- If you write 200 lines and it could be 50, rewrite it.

Ask yourself: "Would a senior engineer say this is overcomplicated?" If yes, simplify.

*In Footnote:* create files when a feature needs them, not in advance. Standard library first; ask before adding any dependency (policy in `backend/AGENTS.md` and `frontend/AGENTS.md`).

## 3. Surgical Changes

**Touch only what you must. Clean up only your own mess.**

When editing existing code:
- Don't "improve" adjacent code, comments, or formatting.
- Don't refactor things that aren't broken.
- Match existing style, even if you'd do it differently.
- If you notice unrelated dead code, mention it - don't delete it.

When your changes create orphans:
- Remove imports/variables/functions that YOUR changes made unused.
- Don't remove pre-existing dead code unless asked.

The test: Every changed line should trace directly to the user's request.

*In Footnote:* docs are edited the same way. Additive changes only unless the user names the section to change. `docs/client-brief.md` is read-only: never edit it and never contradict it; record a conflict in `docs/industry-plan.md`, section "Open decisions".

## 4. Goal-Driven Execution

**Define success criteria. Loop until verified.**

Transform tasks into verifiable goals:
- "Add validation" → "Write tests for invalid inputs, then make them pass"
- "Fix the bug" → "Write a test that reproduces it, then make it pass"
- "Refactor X" → "Ensure tests pass before and after"

For multi-step tasks, state a brief plan:
```
1. [Step] → verify: [check]
2. [Step] → verify: [check]
3. [Step] → verify: [check]
```

Strong success criteria let you loop independently. Weak criteria ("make it work") require constant clarification.

*In Footnote:* the success criteria already exist. Every milestone in `docs/industry-plan.md` has a "Done when" line, and a change to prompts, parsing, chunking, retrieval, caching or the graph is verified by a golden-set run (`backend/evals/`).

**These guidelines are working if:** fewer unnecessary changes in diffs, fewer rewrites due to overcomplication, and clarifying questions come before implementation rather than after mistakes.

---

## The project

**Footnote** is Driftwood Capital's internal assistant over SEC 10-K and 10-Q filings. Analysts ask plain-English questions and get streamed answers that cite the filing, fiscal year and printed page. It is the Industry edition of an Enterprise RAG Knowledge Assistant, and also a portfolio project: every part either makes the system trustworthy or proves it with a measurement.

A wrong number or a leaked filing is a product failure, so correctness comes before speed of delivery.

## Read first, in this order

1. `docs/client-brief.md` (what the client needs; read-only)
2. `docs/architecture.md`, section 1a "Project profile" first, then the section for your task
3. `docs/industry-plan.md` (what to build next and its "Done when")
4. `docs/deployment.md` (DB fallback, spend caps, deploy checklist)

**Nested `AGENTS.md` files may not load automatically.** Before touching `backend/`, read `backend/AGENTS.md`. Before touching `frontend/`, read `frontend/AGENTS.md`. Do not repeat their rules here or from memory.

## Modes

- **Audit, review and planning are read-only.** Report what exists, what is missing and which step the project is on. Change nothing.
- **Change files only when the user says "build"** (or names the file and the change). Then work one step at a time: do the step, show the evidence for its "Done when", and wait for approval before the next.

## Rules that never bend

1. **Coverage is enforced in the database query**, never after retrieval. Retrieval takes a required `AccessScope`.
2. **Only validated text reaches the user.** The stream sends a sentence only after it passes its checks.
3. **Numbers are exact and citations come from passage metadata**, never written by the model. Pages are printed page numbers; fiscal years are each company's own.
4. **"I don't know" and refusals are valid answers.** Never tune a prompt or threshold to answer more often at the cost of faithfulness.
5. **Never edit the golden set, thresholds or leak tests to make a failing check pass.** If a test looks wrong, say so.
6. **Never log or commit** filing text, secrets, `.env` files or downloaded filings.
7. **Never mark a requirement PASS, done or tested** without a test result, file path or metric. "The README says so" is not evidence. Use PASS, PARTIAL, FAIL, UNKNOWN or N/A.
8. **Unknowns stay unknown.** Write `TBD: owner?`, do not guess. Search for `TBD` and `ASSUMED` to find open items.
9. **Reproduce before fixing.** Write a failing test, make one change, re-run it and the golden set.
10. **If you cannot run a command** (no network, no keys), say so. Do not claim it passed.
11. **A step is not done until `docs/todo.md` changes in the same commit.** Every report ends with `git diff docs/todo.md`.
12. **Any table of ids, numbers or question text in a report is generated by script or pasted from a log, never typed.**

## Stack (locked unless the user changes it)

| Layer | Choice |
|---|---|
| Backend | Python 3.12+, FastAPI, LangGraph, SQLAlchemy + Alembic, `uv` |
| Frontend | Vite + React + TypeScript, Tailwind, shadcn/ui, `pnpm` only |
| Data | Supabase Postgres (Auth, pgvector, full-text search); Redis for rate limits and the exact cache |
| Models | OpenAI (LLM, embeddings), Cohere Rerank; model names TBD: owner? |
| Evaluation and traces | RAGAS and programmatic checks; Langfuse |
| Hosting | TBD: owner? (Render or Railway; the docs currently assume Render) |

Don't propose alternatives without a stated reason.

## Repo layout

```text
footnote/
├── AGENTS.md              this file
├── README.md
├── data/                  download.py; downloads/ and parsed/ are gitignored
├── docs/                  brief, architecture, plan, checklist, audit, guides/
├── backend/               FastAPI service, ingestion worker, evals/  (see backend/AGENTS.md)
├── frontend/              React SPA  (see frontend/AGENTS.md)
└── .github/workflows/     CI and the nightly evaluation
```

## Where to look

| Task | Read |
|---|---|
| Any backend change | `backend/AGENTS.md`, then the matching section of `docs/backend-rules-detail.md`, then `docs/architecture.md` for the section it names |
| Any frontend change | `frontend/AGENTS.md` (and `docs/frontend-rules-detail.md` for layout, dependencies, tests), and the stream contract in `docs/architecture.md` section 6a |
| Retrieval, access control, caching, safety | `docs/architecture.md` sections 8, 8a, 8b, 9 |
| What to build next, how it is proved | `docs/industry-plan.md` |
| Is a requirement done? | `docs/industry-plan.md`, `docs/todo.md` |
| Benchmarks & caching methodology | `docs/benchmarks.md` |
| Evaluation | `backend/evals/datasets/golden_v0.yaml` and `docs/architecture.md` sections 11, 11a |

## Asking versus acting

Ask first when a request has more than one reasonable reading, touches access control, caching, prompts or the golden set, adds a dependency, or conflicts with the client brief. Otherwise state your assumption in one line and proceed.
