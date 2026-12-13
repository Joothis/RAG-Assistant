# Web UI

React 19 + TypeScript + Vite 8. It talks only to the HTTP contract in [`docs/API.md`](../docs/API.md),
always through `/api` (same origin), so the API needs no CORS.

| Screen | What it shows |
|---|---|
| Sign in | One click per demo person (roles shown on each). |
| Ask | Conversations, streamed answers with live pipeline stages and timings, `[n]` citations that open the cited passage, SQL + result table + source sheets for spreadsheet questions, the decision and reason code. |
| Documents | The documents the signed-in person may read. |
| Admin (role `admin`) | Documents with their ACLs and an upload form, the latest ingestion run, the audit log, latency p50/p95 per stage and decisions by reason, the latest evaluation report. |

## Run it

```bash
npm ci
npm run dev        # http://localhost:5173, /api is proxied to http://127.0.0.1:8000 (prefix stripped)
npm run dev:mock   # same UI on fixture data, no backend needed (any password works)
```

From the repo root: `make web-dev`, `make web-build`, `make web-lint`. In Docker the `web` service
(`docker compose up`) serves the built app on http://localhost:8080 with nginx, which proxies `/api/`
to the `api` service with response buffering off for the answer stream.

Settings (copy `.env.example` to `.env.local`; every `VITE_*` value is compiled into public JS):

| Variable | Effect |
|---|---|
| `VITE_MOCK=1` | Use fixture data instead of the API (same as `npm run dev:mock`). |
| `VITE_DEMO_PASSWORD` | Prefill the password for the local demo users. Leave empty anywhere else. |
| `VITE_API_PROXY` | Dev server only: where `/api` goes. Default `http://127.0.0.1:8000`. |

## Checks

```bash
npm run lint       # ESLint (flat config, typescript-eslint strict type-checked, react-hooks)
npm run typecheck  # tsc -b
npm test           # Vitest: SSE parser, citation parsing and rendering
npm run build
```

## Design notes

- **Streaming.** `POST /api/chat/stream` is read with `fetch` and a `ReadableStream`, because
  `EventSource` can neither POST nor send an `Authorization` header. `src/api/sse.ts` is a small
  spec-following parser (chunk boundaries, CRLF, comments, multi-line data). Draft tokens are shown
  greyed out as "not yet checked"; a `reset` event clears the draft, and only the `final` event's
  verified answer gets live citations.
- **Untrusted text.** Answers and passages are rendered as React text, never as HTML. A tiny parser
  supports paragraphs, lists, bold and `[n]` markers; a marker without a matching citation stays text.
  ESLint forbids `dangerouslySetInnerHTML`, and nginx sends a strict Content-Security-Policy.
- **Token.** The JWT is kept in memory and `sessionStorage` (gone when the tab closes), never in
  `localStorage`. A 401 signs the user out. Roles shown in the UI come from `GET /auth/me`.
- **Access.** The UI hides the Admin tab for non-admins, but that is cosmetic: every rule is enforced by
  the API. A citation preview that returns 404 says the source is no longer available, with no detail.
- **Mock mode** applies the same role rule to its fixtures, so "I don't know" for a forbidden question
  looks the same as for a missing one. Its metric and evaluation numbers are layout fixtures, marked as
  such in the UI; they are not measurements.
- **Admin metrics and eval.** `docs/API.md` lists what `/admin/metrics` and `/admin/eval/latest` contain
  but not the exact JSON layout, so `src/lib/metrics.ts` accepts maps or row lists and skips what it
  does not recognise.
