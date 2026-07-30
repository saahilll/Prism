# Prism Console & Key Management — Design

**Date:** 2026-07-28
**Status:** Approved (chat), pending spec review
**Goal:** Replace the throwaway ops console with a product-quality dashboard
suitable for open-sourcing, add virtual-key management, and harden the
backend where the UI requires it.

## Scope

In scope:

- React SPA dashboard (observability + key management) served at `/console`.
- Admin CRUD API for virtual keys; Postgres becomes the tenant source of
  truth.
- A daily-usage time-series endpoint for charts.
- Backend review pass for open-source readiness (validation, error shapes,
  docs).

Out of scope (explicitly): playground/test-request UI, multi-admin auth,
cache TTL/eviction, `tokens_per_minute` enforcement, distributed rate
limiting, real-provider onboarding beyond existing config docs.

## Architecture

Monorepo layout:

```
ui/                      # React 18 + Vite + TypeScript + Tailwind source
  src/
    api.ts               # fetch wrapper: token header, error normalization
    pages/{Overview,Keys,Logs,Cache}.tsx
    components/          # shell, sidebar, stat cards, tables, forms, toasts
prism/console/dist/      # committed build output (vite build outDir)
```

- `npm run build` (in `ui/`) writes to `prism/console/dist/`; the build is
  **committed to git** so Python-only users get the dashboard with no Node
  toolchain. CI runs the build and fails if `dist/` is stale.
- FastAPI serves `/console` via `StaticFiles` mounted on
  `prism/console/dist` with `html=True` (SPA fallback). The old
  `prism/console/index.html` is deleted.
- The SPA talks only to `/admin/*` and `/health`. All admin calls send
  `X-Admin-Token`; the token is entered on a login screen and kept in
  `localStorage`. Any 401 clears it and returns to login.

## Backend changes

### 1. Tenants: Postgres becomes the source of truth

Today `lifespan` upserts `seed_keys.json` over the `tenants` table on every
startup, and auth reads tenants from the in-memory `settings.tenants` dict —
UI edits would be clobbered on restart and invisible until restart.

Changes:

- `seed_tenants` becomes insert-only: `ON CONFLICT (virtual_key) DO
  NOTHING`. The seed file bootstraps a fresh DB and never overwrites edits.
- Auth reads the tenant row from Postgres per request (single PK lookup on
  the existing pool) instead of `settings.tenants`. UI edits take effect
  immediately, no restart. `settings.tenants` remains only as seed input.
  (ponytail: per-request PK lookup; add an in-process TTL cache if p50 ever
  cares.)
- `Tenant` dataclass gains a small `from_row` constructor so the request
  path and admin API share one shape.

### 2. New admin endpoints (`prism/admin.py`)

All under the existing `X-Admin-Token` check, JSON in/out, existing error
envelope (`prism/errors.py` shapes where applicable, else FastAPI
`HTTPException` with `detail`):

| Route | Behavior |
|---|---|
| `GET /admin/keys` | All tenants with full config + current-month spend/requests (join `usage_monthly`). Keys are returned in full — this is an admin plane behind the token. |
| `POST /admin/keys` | Body: `team` (required, `[a-z0-9-]{1,32}`), optional `monthly_budget_usd` (default 10), `rpm_limit` (default 60), `model_allowlist` (default `["fast"]`, validated against known aliases/models), `cache_enabled` (default false), `cache_similarity_threshold` (default 0.9 when cache enabled, must be 0–1). Server generates `prism-sk-<team>-<8 hex from secrets>`; returns the full row, 201. |
| `PATCH /admin/keys/{key}` | Partial update of `monthly_budget_usd`, `rpm_limit`, `model_allowlist`, `cache_enabled`, `cache_similarity_threshold`, `status` (`active`/`disabled`). Same validation as POST. 404 unknown key. Budget/limit changes apply on the next request (admission already reads per-request values). |
| `DELETE /admin/keys/{key}` | Soft delete: sets `status='disabled'` (auth already rejects non-active). 404 unknown key. No hard delete — logs/usage reference the key. |
| `GET /admin/usage/daily?days=30&key=` | Per-day `requests`, `cost_usd`, `cache_hits` from `request_logs` (`GROUP BY date_trunc('day', created_at)`), zero-filled client-side. `days` capped at 90. |

Validation errors → 422 with a message the UI can show verbatim.

### 3. Review pass

Targeted open-source-readiness review of the existing backend: input
validation at trust boundaries, no secrets in logs, consistent error
responses, README/docs updated for the new endpoints and UI. Findings that
are quick fixes get fixed; anything larger is filed in Known Limitations.
Documented limitations stay documented.

## Frontend

Shell: left sidebar (Overview, Keys, Logs, Cache), header with connection
status + theme toggle (dark default, light supported), toast area. Simple
"Prism" wordmark, no logo design work.

- **Overview** — stat cards for current month (requests, cost USD, cache hit
  rate, active keys); 30-day dual-axis bar/line chart (requests + cost) from
  `/admin/usage/daily` (Recharts); gateway health badge from `/health`.
- **Keys** — table: team, key (masked middle, copy button), status, budget
  used/limit as a progress bar, rpm, allowlist chips, cache on/off.
  "Create key" opens a slide-over form; success shows the key once in a
  copy-to-clipboard modal with a "store this now" note. Row click opens the
  same slide-over for edit; disable/enable action with confirm.
- **Logs** — filter bar (key dropdown, status, model), limit selector,
  auto-refresh toggle (5s), table matching today's columns; row expands to
  show all fields including `request_id`, `route_reason`, `upstream_ms`.
- **Cache** — overall hits/misses/hit-rate cards + per-key table from
  `/admin/cache/stats`.

States: every page has designed loading (skeleton), empty ("no requests
yet — try the quickstart curl"), and error (toast + inline retry) states.

Dependencies (deliberately few): react, react-dom, react-router-dom,
recharts, tailwind. No state library — `useState` + a small `useApi` polling
hook. No component library; Tailwind primitives styled once in
`components/`.

## Data flow

UI → `api.ts` fetch wrapper (adds `X-Admin-Token`, parses JSON, normalizes
`{status, message}` errors, throws `UnauthorizedError` on 401) → `/admin/*`.
Overview and Logs poll every 5s when auto-refresh is on; mutations refetch
the affected page (no optimistic updates, no cache layer).

## Error handling

- 401 → clear stored token, route to login screen.
- 422/4xx → toast with server message; form-level errors shown inline.
- Network failure → header status flips to "disconnected", polling backs off
  to 15s until a call succeeds.

## Testing

- Pytest for every new/changed endpoint: token required, key CRUD
  round-trip, validation rejects (bad team, bad threshold, unknown
  allowlist entry, unknown key 404), seed-no-clobber (seed after edit leaves
  the edit), auth-reads-DB (PATCH status=disabled → next data-plane call
  401), daily usage shape.
- Existing 53 tests stay green (auth path change is the main risk).
- Frontend: TypeScript strict + `npm run build` in CI. No JS test framework
  in v1.

## Risks

- **Auth path change** (in-memory dict → DB read) touches the hot path;
  covered by existing gateway tests plus the new auth-reads-DB test.
- **Committed dist** can drift from `ui/` source; CI staleness check
  (`npm run build && git diff --exit-code prism/console/dist`) guards it.
