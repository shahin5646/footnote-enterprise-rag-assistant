# Frontend: agent notes

This is the React SPA for Footnote: the analyst chat and the partner/admin feedback dashboard. Read `../docs/architecture.md` first; this file adds the frontend rules. It is self-contained.

Footnote's value is trust. The interface must make it easy to see **where an answer came from** and hard to mistake a guess for a fact.

## Non-negotiable rules

1. **Show exactly what the API returns.** Never reformat, round, convert or "fix" numbers, units, fiscal years or page numbers.
2. **Every claim shows its source.** Citations are always visible as chips (`Apple, 10-K, FY2025, p. 23`) and open the source panel. They are never hidden behind a toggle.
3. **Only validated text is shown, exactly as received.** The answer streams as `sentence` events, and the backend sends each one only after it has passed its checks. Append sentences in order. Never edit, merge, reorder, reword or "complete" them, and never render model text from any other source.
4. **"I don't know" looks like an answer, not an error.** Show it in a calm, distinct style with the backend's suggestion. Don't retry or rephrase automatically.
5. **Never reveal what the user can't access.** Don't build UI that lists, counts or hints at companies or filings beyond what the API returned. A missing result is final.
6. **Say when something is missing or reused.** A `notice` event (the rest of an answer was withheld, or part of a multi-filing question had no evidence) is shown next to the answer, never hidden. An answer replayed from cache (`done.cached`) is labelled as a previously verified answer.
7. **No sensitive data stored in the browser** beyond the Supabase session: no `localStorage` copies of answers, no analytics events with question text, no question text in URLs.

## Detail (read on demand)

`../docs/frontend-rules-detail.md` holds the dependency policy, the folder layout and the testing list. Section names quoted in this file ("Layout", "Testing", "Dependency policy") are in that document. Read it before adding a package, creating a folder or writing a test.

## Stack

- **Plain React SPA**: Vite + TypeScript (strict). **Not Next.js.** Do not suggest Next, SSR, server components or file-based routing.
- **Tailwind CSS** for styling. No CSS modules, styled-components or Emotion. Global theme tokens live in `src/index.css`.
- **shadcn/ui** for UI primitives. Add them with `pnpm dlx shadcn@latest add <name>`. Don't hand-roll what shadcn ships.
- **React Router** for routing.
- **`@supabase/supabase-js`** for auth (email only: no Google sign-in, no SSO).
- **No chat SDK.** The chat stream is read with `fetch` and a small SSE reader in `lib/sse.ts`.

## Package manager

**`pnpm` only.** No `npm install` or `yarn add`. The lockfile is `pnpm-lock.yaml`; if `package-lock.json` or `yarn.lock` appears, delete it.

**Minimum release age: 7 days.** pnpm refuses to install a version published less than 7 days ago, which defends against compromised releases. Set it in the project's pnpm configuration (check the exact setting name for your pnpm version). If a fresh package is genuinely required, override per install and justify it in the commit message. Don't lower the global threshold.

## Backend contract

The chat endpoint is `POST /chat/stream` with `Authorization: Bearer <token>`. It streams Server-Sent Events:

| Event | Meaning | UI behavior |
|---|---|---|
| `status` | Progress text ("Searching Apple FY2023–FY2025") | Show as a step list, within about a second |
| `sentence` | One validated sentence with its citations (company, form, fiscal year, printed page, chunk id) | Append to the answer; render its citation chips; chips open the source panel |
| `notice` | The rest was withheld after a failed check, or part of a multi-filing question had no evidence | Show a visible banner next to the answer |
| `idk` | Nothing relevant found, with a suggestion | Render the "I don't know" notice |
| `error` | Auth, rate limit (`429` with `Retry-After`), timeout, retrieval or grounding failure | Show a clear, non-answer error; for a rate limit, show the wait and re-enable the composer afterwards |
| `done` | Stream finished; `cached` flag | Enable the composer, show feedback buttons; show the cache badge if `cached` |

Other endpoints: threads and message history, `GET /sources/chunks/{id}` for the source panel (the backend re-checks coverage), `POST /feedback`, and the admin endpoints (feedback list, answer detail, promote to golden candidate). The Admin page is hidden for analysts, but hiding is not security: the backend enforces the role and the UI never relies on it. Types in `lib/api.ts` and `lib/sse.ts` must match the backend's Pydantic models. If they drift, fix the types, not the data.

## Code style

- TypeScript strict. No `any` unless there is no alternative; prefer `unknown` and narrow.
- Small, composable functions. Three similar lines beat a premature generic.
- One component per file, small enough to fit on one screen.
- Tailwind classes inline.
- Accessible by default: keyboard access to the composer, citations and source panel; visible focus; an `aria-live` region for status and answers; don't rely on color alone for states.
- Works at phone width and in light and dark themes.

## Configuration

- All environment reads go through `src/lib/env.ts`, which validates required variables at boot. Never read `import.meta.env.X` in components.
- Variables are `VITE_API_BASE_URL`, `VITE_SUPABASE_URL` and `VITE_SUPABASE_ANON_KEY`. `VITE_*` values are inlined at build time, so supply them as Docker build arguments. Nothing secret goes in a `VITE_` variable.

## Backend integration

- Use `api.get/post/...` from `@/lib/api`. It handles the base URL, JSON, the Supabase bearer token, timeouts, and typed `ApiError`s, including an `isNetworkError` flag that separates CORS or network failures from HTTP errors.
- The bearer token is injected by the client. Never thread tokens through component props.

## Anti-patterns (rejected)

- Reading `import.meta.env.X` outside `lib/env.ts`.
- Importing an HTTP or chat library when `fetch` would do.
- Mixing client state libraries for one project.
- `any` to silence the type-checker.
- Custom CSS files or styled-components alongside Tailwind.
- Re-implementing a shadcn primitive.
- Showing any answer text that did not arrive in a `sentence` event, or modifying a sentence after it arrived.
- Hiding a `notice` or the cache badge.
- Treating the hidden Admin link as access control.
- Any framework that requires a Node server in front of the SPA.

## Checklist UI rules
<!-- from production checklist -->

Only the rules that change what the user sees. Server-side behavior is in `../docs/architecture.md` and `../backend/AGENTS.md`. Each rule needs the UI test named in its last column. The event and field names below come from `../docs/architecture.md` §6a and are ASSUMED (confirm) until the backend contract is agreed.

| # | Rule | Test that proves it |
|---|---|---|
| 1 | **Absent and restricted content look identical.** The `idk`-style absence reply for a missing filing and for a filing outside coverage renders the same text, component and layout. Never branch on anything that could tell them apart | `AbsentReply.test`: two different API payloads produce identical DOM |
| 2 | **Block messages come from the API, by reason code.** Show the message the backend sends. An unknown code shows a generic "I can't answer that right now". Never show raw reason codes, rule names or detector details | `BlockMessage.test`: each known code renders its message; an unknown code renders the generic one and no code string |
| 3 | **Out-of-scope refusal is its own state** (`refusal` event, kind `out_of_scope`), visually different from "I don't know" and from an error, with the backend's text and no auto-retry | `RefusalNotice.test` |
| 4 | **Citations show source id and link.** A chip shows the label (`Apple, 10-K, FY2025, p. 23`) and its source number `[n]`; clicking opens the source panel; the panel offers the filing link taken from the API's `source_url`. Never build a link or a page number in the client | `CitationChip.test`, `SourcePanel.test`: link equals the API value |
| 5 | **Loading and streaming states.** A step list from `status` events; sentences append as they arrive; a "taking longer than usual" state after a delay (value TBD: owner?) with a cancel button; nothing is shown that did not come in a `sentence` event | `AnswerView.test`: sentences append in order; slow state appears after the delay |
| 6 | **Degraded and safe-mode banners.** `notice` of kind `degraded` or `safe_mode` (and `done.mode` of `fallback` or `safe`) shows a persistent banner explaining that answers may be slower or limited. In safe mode, the answer view says it is showing keyword results only | `ModeBanner.test` for each kind |
| 7 | **429 handling.** On a rate limit, show the wait from `Retry-After` as a countdown, disable the composer until it ends, then re-enable it. Do not retry automatically | `RateLimitNotice.test` with a fake timer |
| 8 | **A partial multi-filing answer is never shown as complete.** A `notice` of kind `missing_evidence` or `withheld` shows a visible "Incomplete" label on the answer, naming what is missing as the backend states it | `NoticeBanner.test`: label present whenever either kind arrives |
| 9 | **Clarifying question** (`clarify` event) renders as a question the user can answer in the composer, not as an answer | `Clarify.test` |
| 10 | **Cache badge.** An answer with `done.cached` is labelled as a previously verified answer | `CacheBadge.test` |
| 11 | **Thread delete UI only if approved.** Chat deletion is open (TBD: owner?, see Q5 in `../docs/industry-plan.md`). Until approved, build no delete control. If approved, deleting asks for confirmation and removes the thread from the list | If approved: `ThreadDelete.test` |
| 12 | **No secrets in the client.** Only `VITE_*` public values; no service key, no API keys. Nothing sensitive in storage, URLs or analytics (existing rule 7) | A build check that fails if a `VITE_` variable name contains `SECRET`, `SERVICE_ROLE` or `KEY` other than the Supabase anon key; `env.test` |

*Done when:* each row's test exists and passes in `pnpm test`, and a manual pass in the browser covers rules 1, 3, 6, 7 and 8 at phone width.

## Definition of done

- [ ] `pnpm lint`, `pnpm tsc --noEmit` and `pnpm test` pass
- [ ] Works at phone width, in light and dark themes, and with the keyboard
- [ ] Citations are visible, and numbers are displayed exactly as returned
- [ ] "I don't know", notice, rate-limit, error, empty and loading states are handled
- [ ] Types match the backend contract
- [ ] No secrets, filing text or question text in storage, logs, analytics or URLs

## Definition of done (checklist additions)
<!-- from production checklist -->

- [ ] The UI test for every rule in "Checklist UI rules" passes
- [ ] Absent, restricted, out-of-scope, blocked, degraded, safe-mode, rate-limited and incomplete states each look different from a normal answer and from each other, except absent and restricted, which match
- [ ] No reason code, rule name or internal detail appears in the interface

*Done when:* every box above is ticked in the pull request with a test name or a browser check noted beside it.
