# Frontend rules: detail

Detail behind `frontend/AGENTS.md`. Wording is unchanged from the earlier single file.

## Dependency policy

- **HTTP:** native `fetch` through `src/lib/http.ts` and the `api` object in `src/lib/api.ts`. No axios, ky, got, superagent.
- **Streaming:** `fetch` with a `ReadableStream` reader (the chat request is a POST with a bearer token, so `EventSource` can't be used).
- **Dates:** native `Date` and `Intl.DateTimeFormat`. **Utilities:** native `Array`, `Object`, `Map`. No lodash, ramda, moment, dayjs.
- **State:** `useState`, `useReducer`, `useContext` first. Add a state library only when the pain is real.
- **Forms:** native `<form>` and `FormData`.
- **Validation:** add a schema library only if runtime validation at the API boundary is needed. SSE events are validated in `lib/sse.ts`.

Before adding a package, ask: is there a native API? does shadcn already cover it? is it small and maintained? If it's still worth it, add it and flag it in the commit message.

## Layout

```text
frontend/
├── src/
│   ├── components/
│   │   ├── ui/            # shadcn primitives
│   │   ├── chat/          # MessageList, Composer, StatusSteps, AnswerView (sentences), NoticeBanner, IdkNotice, RateLimitNotice, CacheBadge, FeedbackButtons
│   │   ├── citations/     # CitationChip, SourcePanel (passage or table, cited row highlighted)
│   │   └── admin/         # FeedbackTable, AnswerDetail (question, answer, passages, failure label), PromoteButton
│   ├── lib/               # env.ts, http.ts, api.ts, sse.ts, supabase.ts, auth.ts
│   ├── pages/             # Login, Chat, Admin (feedback dashboard; partners and admins only)
│   ├── App.tsx  main.tsx  index.css
├── index.html  vite.config.ts  tsconfig.json  package.json  Dockerfile
```

Use the `@/*` import alias (for example `@/lib/api`, `@/components/ui/button`).

## Testing

**Small, targeted tests, not none.** This changes the earlier "no frontend tests" rule on purpose: for a trust-critical interface and a portfolio project, a few tests on the parts that matter are worth more than manual checking. Use Vitest and Testing Library, and keep the suite small:

- `lib/sse.ts`: parses each event type, including partial chunks and a broken stream.
- `AnswerView`: sentences append in order and a figure like `$209,586` or `(6)%` is rendered with identical text; a `notice` after a sentence shows the banner and keeps the earlier sentences.
- Rate-limit `error`: shows the wait from `Retry-After` and re-enables the composer.
- `CitationChip` and `SourcePanel`: a click opens the panel with the cited passage, and a table renders as a table with its header.
- `IdkNotice` and the `error` state look different from an answer.
- One end-to-end smoke test (Playwright, optional) against a stubbed backend: sign in, ask, open a citation.

Also verify manually in the browser, plus `pnpm tsc --noEmit` and `pnpm lint`. Tests never call the real backend or any paid API.
