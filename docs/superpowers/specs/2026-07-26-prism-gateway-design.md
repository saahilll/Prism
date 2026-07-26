# Prism — LLM Gateway & Semantic Cache: Design Spec

Date: 2026-07-26
Status: approved pending user review
Source requirements: Airtribe capstone pack (`PRISM_PROBLEM_STATEMENT.md`, `docs/API_CONTRACT.md`, `docs/DATA_MODEL.md`, `docs/EVALUATION_GUIDE.md` in the starter repo, vendored into this repo under `capstone/`).

## Goal

An OpenAI-compatible LLM gateway in front of two mock providers, with virtual-key auth, race-safe rate limits and budgets, streaming pass-through, retries/failover, difficulty-based `auto` routing, a per-tenant semantic cache, cost metering, request logs, a usage API, and a simple ops console. Must pass the provided smoke test, show zero over-admission on the load test with exact accounting reconciliation, and beat a length-only baseline on the routing eval.

Grading split: 60% must-have features, 25% correctness under concurrency/failure, 15% quality/docs/demo.

## Stack

- **Python 3.11+, FastAPI, uvicorn (single worker), async httpx** — SSE streaming, async fan-out, per-call timeouts.
- **Postgres 16 + pgvector** (Docker Compose) — source of truth: tenants, request logs, usage records, cache entries with embedding vectors.
- **Redis 7** (Docker Compose) — hot-path atomic RPM and budget admission counters, rebuilt from Postgres on startup.
- **fastembed** (ONNX `all-MiniLM-L6-v2`, 384-dim) — in-process embeddings shared by the semantic cache and the router. No torch dependency.
- **pytest + httpx** for automated tests; the provided `smoke_test.py` / `load_test.py` / mock providers for verification.
- Ops console: one static HTML page + vanilla JS served by FastAPI. No build step.

Rationale: the control plane (routing, admission, cache, metering) is entirely our own code — LiteLLM/OpenRouter are the product category being built, not dependencies. Provider SDKs are not used; the adapter speaks the OpenAI wire format directly over httpx.

## Repository layout

Mirrors the starter pack's top-level structure (`data/`, `scripts/`, `docs/`) so the provided commands, script paths, and docs references work verbatim; our code sits alongside in `prism/` and `tests/`.

```
PRISM_PROBLEM_STATEMENT.md   # from starter pack, unmodified
data/                   # starter pack seed data, unmodified
  model_pricing.json, seed_keys.json, gateway_config.sample.json,
  sample_requests.jsonl, routing_eval.jsonl
scripts/                # starter pack utilities, unmodified
  mock_provider.py, smoke_test.py, load_test.py, validate_pack.py
docs/                   # starter pack docs + ours
  API_CONTRACT.md, DATA_MODEL.md, EVALUATION_GUIDE.md, IMPLEMENTATION_GUIDE.md
  verification-report.md          # ours
  superpowers/specs/              # design specs (this file)
prism/                  # gateway package (ours)
  main.py               # FastAPI app, wiring, startup (load seeds, rebuild counters)
  config.py             # load data/*.json + gateway config; env vars
  auth.py               # virtual key resolution
  admission.py          # Redis Lua atomic RPM+budget reserve; spend recording
  routing.py            # alias resolution, fallback chains, auto classifier (hybrid)
  cache.py              # semantic cache: embed, pgvector lookup, store, stats
  providers.py          # Provider protocol, OpenAIHTTPProvider, retry/failover engine
  metering.py           # cost math, request logs, usage records
  streaming.py          # SSE pass-through, final-chunk usage capture
  admin.py              # /admin/* endpoints + demo-token auth
  errors.py             # error type -> status/body mapping
  eval_routing.py       # one-command routing eval (python -m prism.eval_routing)
  console/index.html    # ops console
  db.py                 # asyncpg pool, schema DDL/migration on startup
tests/                  # pytest suite
docker-compose.yml      # postgres(pgvector image), redis
README.md               # setup, API, design decisions, limitations
```

Implementation follows the starter pack's suggested build order (`docs/IMPLEMENTATION_GUIDE.md` Steps 1–9): mocks first, core pass-through, keys/limits/budgets, streaming, routing/retries/failover, `auto` router + eval, semantic cache, usage API + console, verification.

## Data model (Postgres)

- `tenants` — virtual_key (PK), team, monthly_budget_usd, rpm_limit, tokens_per_minute (stored, not enforced in v1), model_allowlist (text[]), cache_enabled, cache_similarity_threshold, status, created_at. Seeded from `capstone/data/seed_keys.json` on startup (upsert; seed values preserved verbatim — scripts depend on them).
- `request_logs` — request_id (PK), virtual_key, requested_model, resolved_provider, resolved_model, status (`ok|cache_hit|rejected_auth|rejected_allowlist|rejected_rate_limit|rejected_budget|rejected_malformed|not_found|upstream_error`), prompt_tokens, completion_tokens, cost_usd, cache (`hit|miss`|null), fallback bool, route_reason (nullable text), retries int, latency_ms, created_at. One row per data-plane request **including every rejection**.
- `usage_monthly` — (virtual_key, month) PK, requests, prompt_tokens, completion_tokens, cost_usd, cache_hits. Updated transactionally with the request-log insert (`INSERT ... ON CONFLICT DO UPDATE` with additive increments — atomic, no lost updates). Budget reads use this via Redis mirror, usage API reads it directly.
- `cache_entries` — id, virtual_key, model_alias, prompt_text, embedding vector(384), response_json, created_at, hit_count, last_hit_at. Index: ivfflat not needed at this scale; brute-force cosine via pgvector `<=>` with `WHERE virtual_key = $1` is exact and fast.

Prompt/response bodies ARE stored (request_logs stores no bodies; cache_entries stores both). Documented retention note in README: demo system, no PII expectations, cache truncated by restart-safe table with no TTL in v1 (TTL = good-to-have).

## Request lifecycle (`POST /v1/chat/completions`)

1. **Auth**: `Authorization: Bearer <virtual-key>` → tenant lookup (in-memory map loaded at startup, refreshed on admin changes). Unknown/disabled → 401 `authentication_error`.
2. **Validate**: body shape; empty `messages` → 400 `invalid_request_error`. Unknown model/alias → 404 `not_found_error`.
3. **Allowlist**: requested alias/model must be in tenant allowlist → else 403 `model_not_allowed`.
4. **Atomic admission** (one Redis Lua script, single EVALSHA):
   - RPM: fixed 60-s window key `rpm:{key}:{epoch_minute}`; if current >= limit → reject, else INCR + EXPIRE 120 s. Check-and-increment inside Lua = no read-then-write race. → 429 `rate_limit_exceeded`.
   - Budget: `spend:{key}:{YYYY-MM}` (float) compared to monthly budget; admitted while spend < budget. → 402 `budget_exceeded`. In-flight requests admitted before their cost is known may overshoot by their own final cost — documented, explicitly permitted by the spec.
   - **Decision**: RPM counts admitted requests only. The Lua script checks RPM first, then budget; if the budget check rejects, the script rolls back its own RPM increment before returning, so a budget-rejected request does not consume rate-limit quota. The graded invariant (accepted 2xx ≤ rpm-limit under burst) holds either way; this is the strictest reading.
5. **Resolve route**: alias `fast`/`smart` from config → primary + ordered fallbacks. `auto` → classifier picks `fast` or `smart` (below), decision + reason recorded in `route_reason`.
6. **Cache lookup** (skipped when tenant cache disabled): embed cache key text; pgvector cosine top-1 `WHERE virtual_key = :k AND model_alias = :alias`; similarity ≥ tenant threshold → **hit**: return stored response (headers: `x-prism-cache: hit`, `x-prism-cost-usd: 0`, provider header = original serving provider), log `cache_hit`, bump hit_count. For `stream: true` hits: replay the cached completion as a single SSE chunk + usage chunk + `data: [DONE]` (documented choice).
7. **Upstream call** (miss): failover engine walks `[primary] + fallbacks`. Per attempt: httpx timeout (connect 3 s, read 10 s; read timeout applies per-chunk when streaming). Transient failures (timeout, 5xx, 429, connect error) → exponential backoff `200 ms × 2^n`, `max_attempts: 3` total across the chain (from `gateway_config`), then move to next provider in chain. Non-transient 4xx from provider → mapped gateway error immediately. Chain exhausted → 502 `upstream_error`. `x-prism-fallback: true` iff served by a non-primary provider; `retries` count logged.
8. **Meter**: cost = `prompt_tokens × input_per_1m/1e6 + completion_tokens × output_per_1m/1e6` from **provider-reported** `usage` and `capstone/data/model_pricing.json`. Never client-declared counts.
9. **Record**: single Postgres transaction: insert `request_logs` row + upsert `usage_monthly`; then Redis `INCRBYFLOAT spend`. Redis is a mirror; on drift/restart it is rebuilt from `usage_monthly` at startup (and lazily on month rollover — reset-on-read calendar months).
10. **Respond**: OpenAI-shaped body passed through from provider (gateway does not rewrite ids/choices), headers `x-prism-provider: <provider>/<model>`, `x-prism-cache`, `x-prism-fallback`, `x-prism-cost-usd` (omitted on streaming responses, allowed by contract).

Race-safety argument: uvicorn runs one async worker; all admission checks are a single Redis Lua script (atomic server-side), and all durable accounting is a single Postgres transaction with additive upserts. There is no read-then-write window anywhere in admission or accounting.

## Streaming pass-through

- `stream: true` → `StreamingResponse(text/event-stream)`. Upstream chunks forwarded byte-for-byte as they arrive (no assembly). Client sees provider pacing (~20 ms/token from mocks) — proves non-buffering.
- Final upstream chunk carries `usage`; parsed on the fly; after `data: [DONE]` is forwarded, cost is computed and recorded in a `finally` block (recorded even if the client disconnects mid-stream).
- Mid-stream upstream failure: emit `data: {"error": ...}` SSE event, then terminate the stream. Never splice a second provider mid-stream. Documented.
- Failover applies only before the first upstream byte; once streaming has begun the serving provider is committed.

## Provider adapter

```python
class Provider(Protocol):
    name: str
    async def complete(self, model: str, body: dict) -> ProviderResponse: ...
    def stream(self, model: str, body: dict) -> AsyncIterator[bytes]: ...  # raw SSE lines
```

- `OpenAIHTTPProvider(name, base_url, api_key)` — the only real implementation; works for mocks and any OpenAI-compatible upstream. Provider API keys live in gateway config/env only; never in responses, logs, or error messages (upstream error bodies are mapped, not forwarded verbatim).
- `FakeProvider` in tests — in-process, scriptable failures; no sockets.
- Config from `gateway_config.json` (same shape as the provided sample): provider registry, alias map (`fast` → alpha-small + [beta-small], `smart` → alpha-large + [beta-large]), retry policy.

## Semantic cache

- **Cache key text**: role-prefixed concatenation of the full `messages` array (`"user: ...\nassistant: ...\nuser: ..."`). Graded paraphrase pairs are single-turn and hit; differing multi-turn histories cannot false-hit. Documented trade-off (lower hit rate on long conversations vs. no context-confusion).
- **Scope**: `WHERE virtual_key = ...` in every lookup — tenant isolation is structural, plus `model_alias` match so `fast` answers don't serve `smart` requests.
- **Threshold**: per-tenant from seed data (search 0.92, free-tier 0.85). Verification report must show: `req_cache_a1→a2` hit, `req_cache_b1→b2` hit, `req_cache_a3` (2FA-reset near-miss) miss, cross-tenant same-prompt miss.
- Only successful (2xx, non-refusal) completions are cached. Time-sensitivity (`req_no_cache`) is acknowledged as a documented limitation — no staleness detection in v1 (TTL is good-to-have).
- Stats: hits/misses counted per key (derived from request_logs; `/admin/cache/stats` aggregates).

## `auto` router (hybrid: signals + embeddings)

Two components, combined; every decision logs a human-readable reason.

1. **Engineered signals** (regex/keyword scoring on the last user message):
   - complex markers: prove, disprove, estimate (Fermi), design, architect, trade-off, compare/recommend, explain why, plan/migrate/zero-downtime, debug/root-cause phrasing, complexity bounds (O(n)), consistency/distributed-systems vocabulary.
   - simple markers: what is/does X mean, convert, translate, extract, look up ("who is on call"), one-line rewrite/commit message, arithmetic, single-fact questions; long-input-but-lookup shape (question sentence at the end is extractive).
   - Produces score in [-1, 1] (negative = fast, positive = smart) with the matched signals as the reason.
2. **Embedding nearest-centroid**: ~30 hand-authored anchor prompts (never taken from `routing_eval.jsonl` — its labels are the answer key and are used for evaluation only), labeled fast/smart, embedded once at startup. Score = cos(prompt, smart-centroid) − cos(prompt, fast-centroid).
3. **Combination**: if |signal score| ≥ decisive threshold → signals decide; else the centroid margin decides. Both scores always logged in `route_reason` (e.g. `smart: signals=[prove] s=0.8; centroid Δ=+0.07`).

Long prompts are truncated to the first+last 256 tokens for classification only (documented latency optimization; long-but-trivial eval cases keep their trailing question).

**Eval**: `python -m prism.eval_routing` runs all 20 `routing_eval.jsonl` cases through the classifier only (no upstream calls) and prints the JSON report from the evaluation guide (total/correct/accuracy/per-case with reasons), plus a computed length-only-baseline accuracy for comparison. Target: ≥ 80%, honestly reported with miss explanations.

## Admin plane & ops console

- Auth: `X-Admin-Token: <PRISM_ADMIN_TOKEN>` (env var, default documented demo token). Demo-grade by spec.
- `GET /health` — gateway + DB/Redis liveness.
- `GET /admin/usage?key&from&to` — totals from `usage_monthly`/`request_logs`; must reconcile exactly with load-test client-side sums (cost compared at the same rounding, documented: costs stored as NUMERIC, headers report 6 decimal places).
- `GET /admin/logs?key&limit` — newest-first request log entries.
- `GET /admin/cache/stats` — hits, misses, hit rate, overall + per key.
- `GET /console` — static page: usage by key, recent requests table, cache hit rate; auto-refresh via fetch. Vibe-coded, unpolished by design.

## Error contract

| Case | Status | type/code |
|---|---|---|
| missing/unknown/disabled key | 401 | `authentication_error` |
| model not on allowlist | 403 | `model_not_allowed` |
| unknown model/alias | 404 | `not_found_error` |
| malformed body / empty messages | 400 | `invalid_request_error` |
| RPM exceeded | 429 | `rate_limit_exceeded` |
| budget exhausted | 402 | `budget_exceeded` |
| all providers failed | 502 | `upstream_error` |

OpenAI-style body `{"error": {"message", "type", "code"}}`; every rejection also logged.

## Testing

- **Unit (pytest)**: cost math vs price table; allowlist; error mapping; cache decision (threshold boundaries, tenant isolation, alias scoping); router signals + eval-set accuracy floor asserted ≥ 0.8 (uses labels as *test assertion*, which is their purpose — not inside routing logic); admission Lua via fakeredis-or-real-Redis with `asyncio.gather` burst asserting exactly `limit` admissions.
- **Integration**: gateway against `FakeProvider` — streaming chunk pacing preserved, final-chunk usage recorded, failover on injected 503, timeout on injected hang, mid-stream failure behavior.
- **Provided verification**: `smoke_test.py` all PASS; `load_test.py` (30 req / 10 concurrent / rpm 10) → zero over-admission + exact reconciliation vs `/admin/usage`; routing eval report; manual failure drill (down/slow/flaky/restore) recorded for the demo video.
- `docs/verification-report.md` collects all outputs plus added-latency measurement (timestamps around the upstream call, coarse per spec).

## Known limitations (documented in README)

- Single gateway instance; rate limiting/budget counters are per-instance (distributed = Stretch, not built).
- Streams admitted on budget-remaining-at-start may overshoot by their own cost (permitted).
- Calendar-month budget windows, reset-on-read; no proration.
- No cache TTL/eviction in v1; time-sensitive prompts can serve stale answers.
- tokens-per-minute limits stored but not enforced (good-to-have).
- Console is demo-grade; admin token is static.

## Out of scope (explicitly not building)

Good-to-have/stretch items: escalation-on-refusal, guardrails, degradation-based failover, TPM limits, key-management APIs, charts, paced SSE cache replay, distributed limiting, protocol translation, anomaly detection, orgs. Only revisited if all must-haves verify green.

## Deliverables checklist

1. Gateway + console (this repo, public on GitHub).
2. README: setup (compose + commands), env vars, seeding, API docs, architecture, routing/failover design, cache scoping, budget accounting decisions, limitations.
3. Seeded demo keys + repro instructions with mock providers.
4. `docs/verification-report.md`: smoke output, load report (over-admission, totals, latency), routing accuracy per-case, cache pair behavior, added latency.
5. Explainer video: streaming, smart routing (route_011 → smart, route_006 → fast), budget rejection, rate limiting, paraphrase cache hit, live failover — per the recommended demo flow.
