# Prism — Multi-Provider LLM Gateway

Prism is an OpenAI-compatible LLM gateway: one endpoint in front of multiple
providers, doing the boring, load-bearing things a client shouldn't have to —
per-tenant auth, rate limiting, budget enforcement, model routing, failover,
semantic response caching, and usage metering. Callers speak the OpenAI
`chat/completions` shape and never see a provider credential or a provider
model name; they see virtual keys and aliases (`fast`, `smart`, `auto`).

This build targets two OpenAI-compatible mock providers (`alpha`, `beta`)
supplied in `scripts/mock_provider.py`, backed by Postgres (+pgvector, for the
semantic cache) and Redis (for atomic admission control).

## Architecture

```
                          ┌─────────────┐        ┌─────────────┐
                          │  Postgres   │        │    Redis    │
                          │ (+pgvector) │        │             │
                          │ tenants     │        │ rpm ZSETs   │
                          │ request_logs│        │ spend/month │
                          │ usage_monthly│       └──────┬──────┘
                          │ cache_entries│              │
                          └──────┬──────┘               │
                                 │                       │
 client                          │  reads/writes          │ atomic reserve
   │  Authorization: Bearer <vkey>                        │ (Lua script)
   ▼                             ▼                       ▼
┌─────────────────────────────────────────────────────────────────┐
│                          prism gateway                          │
│                                                                   │
│  auth ──▶ admission (rpm + budget) ──▶ resolve alias/auto route  │
│    │           │                              │                  │
│  401 if      429 / 402                  classify (auto only)     │
│  unknown key   on reject                      │                  │
│                                                ▼                  │
│                                   semantic cache lookup           │
│                                    (per-key, per-alias)           │
│                                     │              │              │
│                                   hit            miss             │
│                                     │              ▼              │
│                                 replay      adapter: call chain   │
│                                 (cost $0)   [primary, fallback…]  │
│                                     │              │              │
│                                     │        meter cost, log,     │
│                                     │        store in cache       │
│                                     ▼              ▼              │
│                              OpenAI-shaped JSON / SSE stream       │
└──────────────────────────────────┬──────────────────────────────┘
                                    │
                     ┌──────────────┴──────────────┐
                     ▼                              ▼
              alpha mock provider             beta mock provider
              (localhost:9001)                (localhost:9002)
```

Request lifecycle inside the gateway (`prism/main.py`):

1. **Auth** — `Authorization: Bearer <virtual-key>` looked up against tenants
   seeded from `data/seed_keys.json`. Unknown/inactive key → `401`.
2. **Validate** — body shape, `model`, non-empty `messages` → `400` on
   malformed input; unknown model/alias → `404`; model not on the key's
   allowlist → `403`.
3. **Admission** — a single Redis Lua script atomically checks the
   sliding-window rate limit and the monthly budget together (`429` /
   `402` on reject; see [Atomic admission](#atomic-admission) below).
4. **Route** — `fast`/`smart` resolve directly to a fallback chain from
   `data/gateway_config.sample.json`; `auto` is classified first (see
   [Routing](#routing-auto-tier)).
5. **Cache** — a per-tenant semantic cache lookup, skipped entirely for
   tenants with caching disabled (see [Cache scoping](#cache-scoping)).
6. **Adapter** — on a miss, call the resolved chain with timeout + retry +
   failover (see [Timeout & failover](#timeout--failover-policy)).
7. **Meter & log** — cost computed from provider-reported `usage` and the
   price table, written to `request_logs`/`usage_monthly`, Redis spend
   counter incremented (see [Metering](#metering)).
8. **Respond** — OpenAI-shaped JSON or SSE stream, with the `x-prism-*`
   header contract on every response (including errors).

## Quickstart (Docker — everything in containers)

The whole system — gateway, Postgres (pgvector), Redis, and the two mock
providers — comes up with one command. Only Docker is required; no Python,
Node, or model download on the host.

```bash
docker compose up -d --build       # first build ~3-4 min (bakes the embedding model)
curl http://localhost:8080/health  # {"status":"ok"}
```

Then hit it like any OpenAI-compatible endpoint:

```bash
curl -s -X POST http://localhost:8080/v1/chat/completions \
  -H "Authorization: Bearer prism-sk-search-1a2b3c" \
  -H "content-type: application/json" \
  -d '{"model":"fast","messages":[{"role":"user","content":"hello from docker"}]}'
```

Response headers carry the routing/cost contract
(`x-prism-provider`, `x-prism-cache`, `x-prism-fallback`, `x-prism-cost-usd`).

| What | Where |
|---|---|
| Gateway API | http://localhost:8080 |
| Product console (UI) | http://localhost:8080/console — login with the admin token `prism-admin-demo` |
| Admin API | `http://localhost:8080/admin/*` with header `X-Admin-Token: prism-admin-demo` |
| Mock providers | http://localhost:9001 (alpha), http://localhost:9002 (beta) |

Useful commands:

```bash
docker compose logs -f gateway         # gateway logs
docker compose ps                      # service health
PRISM_PORT=8090 docker compose up -d   # publish the gateway on 8090 if 8080 is taken
docker compose down                    # stop
docker compose down -v                 # stop and wipe Postgres (fresh reseed on next up)
```

Failure drill (kill a provider and watch failover) — the mock providers accept
injected failures, so this works entirely inside the compose network:

```bash
curl -s -X POST http://localhost:9001/admin/config -d '{"mode":"down"}'
# next `fast` request now answers from beta-small with x-prism-fallback: true
curl -s -X POST http://localhost:9001/admin/config -d '{"mode":"ok"}'
```

**What the container setup does.** `Dockerfile` builds one image used by three
services (gateway + both mock providers). It bakes the ~90MB MiniLM ONNX model
into the image (`FASTEMBED_CACHE_PATH=/opt/fastembed`) so semantic caching and
`auto` routing work on the very first request with no runtime download. The
gateway waits on Postgres/Redis healthchecks, then its `lifespan` creates the
schema, seeds tenants, and rebuilds Redis spend counters — so `up` from an
empty volume always lands in a consistent, fully-seeded state. In compose the
gateway reads `data/gateway_config.docker.json`, which is
`gateway_config.sample.json` with provider `base_url`s pointing at the
`mock-alpha` / `mock-beta` service names instead of `localhost`.

[`DEMO.md`](DEMO.md) is the presenter's script for the same stack: bring-up,
reset-to-a-clean-state commands, and eight scripted acts (cache, `auto` routing,
streaming, rate limit, budget, failover, error contract, console) with the
verbatim output each one produces.

Troubleshooting:

- **`bind: address already in use`** — something else holds 8080 (or 5432/6379).
  Use `PRISM_PORT=8090 docker compose up -d`.
- **Gateway restarts on boot** — check `docker compose logs gateway`; almost
  always Postgres not yet accepting connections on a very slow first start.
  It is covered by the healthcheck `depends_on`, so just wait for `up`.
- **Rebuild after code changes** — `docker compose up -d --build gateway`.

## Quickstart (local, without Docker for the app)

```bash
# 1. Infra: Postgres (pgvector) + Redis
docker compose up -d postgres redis

# 2. Python env
python3.11 -m venv .venv
.venv/bin/pip install -r requirements.txt

# 3. Two mock providers (separate terminals, or background them)
.venv/bin/python scripts/mock_provider.py --port 9001 --name alpha
.venv/bin/python scripts/mock_provider.py --port 9002 --name beta

# 4. The gateway — 8080 is the documented default; any free port works,
#    pass --port if 8080 is taken on your machine
.venv/bin/uvicorn prism.main:app --port 8080

# 5. Smoke test (from a fresh terminal)
.venv/bin/python scripts/smoke_test.py --url http://localhost:8080 \
    --key prism-sk-search-1a2b3c --model fast
```

The gateway's startup (`lifespan` in `prism/main.py`) creates the schema,
upserts tenants from `data/seed_keys.json`, and rebuilds Redis spend counters
from Postgres — so a fresh `docker compose up -d` (or `down -v`) followed by
a gateway restart always ends in a consistent, fully-seeded state. `GET
/health` checks both Postgres and Redis connectivity.

### Environment variables

| Variable | Default | Purpose |
|---|---|---|
| `DATABASE_URL` | `postgresql://postgres:prism@localhost:5432/prism` | Postgres connection string |
| `REDIS_URL` | `redis://localhost:6379/0` | Redis connection string |
| `PRISM_ADMIN_TOKEN` | `prism-admin-demo` | Bearer-style token for `/admin/*` (`X-Admin-Token` header) |
| `PRISM_DATA_DIR` | `data` | Directory holding `seed_keys.json`, `model_pricing.json` |
| `PRISM_GATEWAY_CONFIG` | `data/gateway_config.sample.json` | Provider registry, aliases, fallback chains, retry policy |

## Demo keys and flow

Seeded from `data/seed_keys.json`:

| Team | Virtual key | Budget/mo | RPM | Allowlist | Cache |
|---|---|---|---|---|---|
| search | `prism-sk-search-1a2b3c` | $50 | 60 | `fast` | on, threshold 0.92 |
| research | `prism-sk-research-4d5e6f` | $500 | 300 | `fast`, `smart`, `auto` | off |
| free-tier | `prism-sk-free-7g8h9i` | $5 | 10 | `fast` | on, threshold 0.85 |
| budget-demo | `prism-sk-budget-demo-0j1k2l` | $0.00001 | 60 | `fast` | off |

`budget-demo`'s budget is deliberately smaller than a single request's cost,
so the very first call can exhaust it live.

With the gateway + both mocks running on `http://localhost:8080`:

```bash
KEY=prism-sk-search-1a2b3c

# Non-streaming — inspect the header contract
curl -si http://localhost:8080/v1/chat/completions \
  -H "Authorization: Bearer $KEY" -H "Content-Type: application/json" \
  -d '{"model":"fast","messages":[{"role":"user","content":"What is a message queue?"}]}' \
  | grep -i x-prism

# Streaming — tokens arrive one by one
curl -N http://localhost:8080/v1/chat/completions \
  -H "Authorization: Bearer $KEY" -H "Content-Type: application/json" \
  -d '{"model":"fast","stream":true,"messages":[{"role":"user","content":"What is a message queue?"}]}'

# Paraphrase cache hit — repeat, then reword the same question
curl -s http://localhost:8080/v1/chat/completions -H "Authorization: Bearer $KEY" \
  -H "Content-Type: application/json" \
  -d '{"model":"fast","messages":[{"role":"user","content":"What is a message queue?"}]}' >/dev/null
curl -si http://localhost:8080/v1/chat/completions -H "Authorization: Bearer $KEY" \
  -H "Content-Type: application/json" \
  -d '{"model":"fast","messages":[{"role":"user","content":"Explain what a message queue is."}]}' \
  | grep -i x-prism-cache

# Auto routing — research key, one easy and one hard prompt
RKEY=prism-sk-research-4d5e6f
curl -s http://localhost:8080/v1/chat/completions -H "Authorization: Bearer $RKEY" \
  -H "Content-Type: application/json" \
  -d '{"model":"auto","messages":[{"role":"user","content":"What is the capital of France?"}]}' \
  | python3 -c 'import json,sys; print(json.load(sys.stdin)["model"])'   # -> alpha-small (fast)
curl -s http://localhost:8080/v1/chat/completions -H "Authorization: Bearer $RKEY" \
  -H "Content-Type: application/json" \
  -d '{"model":"auto","messages":[{"role":"user","content":"Prove that the harmonic series diverges."}]}' \
  | python3 -c 'import json,sys; print(json.load(sys.stdin)["model"])'   # -> alpha-large (smart)

# Rate-limit burst — free-tier key, 10 rpm
.venv/bin/python scripts/load_test.py --url http://localhost:8080 \
  --key prism-sk-free-7g8h9i --model fast --requests 30 --concurrency 10 --rpm-limit 10

# Budget drill — first request exhausts it, second is rejected 402
BKEY=prism-sk-budget-demo-0j1k2l
for i in 1 2; do curl -s -o /dev/null -w "%{http_code}\n" \
  http://localhost:8080/v1/chat/completions -H "Authorization: Bearer $BKEY" \
  -H "Content-Type: application/json" \
  -d '{"model":"fast","messages":[{"role":"user","content":"What is a message queue and when should I use one?"}]}'; done

# Failover drill — take alpha down, same request now served by beta
curl -s -X POST http://localhost:9001/admin/config -d '{"mode":"down"}'
curl -si http://localhost:8080/v1/chat/completions -H "Authorization: Bearer $KEY" \
  -H "Content-Type: application/json" \
  -d '{"model":"fast","messages":[{"role":"user","content":"failover drill"}]}' | grep -i x-prism
curl -s -X POST http://localhost:9001/admin/config -d '{"mode":"ok"}'   # restore
```

Use the longer prompt ("What is a message queue and when should I use one?")
for the budget drill — it deterministically pushes the first request's cost
above `budget-demo`'s $0.00001 budget, so the sequence is always `200` then
`402` on the second call.

## API

### Data plane

`POST /v1/chat/completions` — OpenAI-compatible request/response body
(`model`, `messages`, optional `stream`). `model` is `fast`, `smart`, `auto`,
or a raw provider model name.

Response headers (present on every response, including errors):

| Header | Meaning |
|---|---|
| `x-prism-provider` | `<provider>/<model>` that served the request (absent on error) |
| `x-prism-cache` | `hit` or `miss` |
| `x-prism-fallback` | `true` only when a non-primary provider in the chain served it |
| `x-prism-cost-usd` | computed cost; `0` for cache hits and errors; **omitted on streams** (cost isn't known until the stream closes) |

Errors (`prism/errors.py`):

| Case | Status | `type` |
|---|---|---|
| Missing/unknown/inactive virtual key | 401 | `authentication_error` |
| Model not on the key's allowlist | 403 | `model_not_allowed` |
| Unknown model or alias | 404 | `not_found_error` |
| Malformed request body | 400 | `invalid_request_error` |
| Rate limit exceeded | 429 | `rate_limit_exceeded` |
| Monthly budget exhausted | 402 | `budget_exceeded` |
| All providers in the chain failed | 502 | `upstream_error` |

### Admin plane

All routes require `X-Admin-Token: <PRISM_ADMIN_TOKEN>` (default
`prism-admin-demo`), except `/console` and `/health`.

| Route | Purpose |
|---|---|
| `GET /admin/usage?key=&from=&to=` | Requests/tokens/cost/cache-hits for one key (or all, if `key` omitted) over a date range; defaults to the current calendar month |
| `GET /admin/usage/daily?days=&key=` | Daily requests/cost/cache-hits time series for the trailing `days` (default 30, max 90), one key or all |
| `GET /admin/logs?key=&limit=` | Recent request log rows, newest first (includes `upstream_ms`) |
| `GET /admin/cache/stats` | Overall and per-key cache hit/miss counts and hit rate |
| `GET /admin/models` | Valid `model` values for `model_allowlist` (aliases + provider models + `auto`) |
| `GET /admin/keys` | List all tenants, with this month's request count and cost joined in |
| `POST /admin/keys` | Create a tenant; body is `{"team": "...", ...optional mutable fields}` — server generates `virtual_key` |
| `PATCH /admin/keys/{key}` | Update mutable tenant fields (`monthly_budget_usd`, `rpm_limit`, `model_allowlist`, `cache_enabled`, `cache_similarity_threshold`, `status`) |
| `DELETE /admin/keys/{key}` | Soft-disable: sets `status='disabled'` (no row deletion) |
| `GET /console` | React ops console (see [Console](#console) below) |
| `GET /health` | Postgres + Redis connectivity check |

Tenants are **Postgres-resident**, not file-resident: `data/seed_keys.json`
only bootstraps rows that don't already exist (insert-only, `ON CONFLICT DO
NOTHING`-style) on gateway startup. All edits — budget changes, allowlist
changes, disabling a key — happen against the `tenants` table via the admin
API or console, and take effect on the next request with no gateway restart,
because auth reads the DB per request rather than an in-memory snapshot.

#### Managing keys

```bash
# Create a key
curl -s -X POST http://localhost:8080/admin/keys \
  -H "X-Admin-Token: prism-admin-demo" -H "Content-Type: application/json" \
  -d '{"team":"newteam","monthly_budget_usd":25,"rpm_limit":30,"model_allowlist":["fast"]}'
# -> {"virtual_key":"prism-sk-newteam-<random>", "status":"active", ...}

# Disable a key (soft-disable; data-plane calls with it now 401)
curl -s -X PATCH http://localhost:8080/admin/keys/prism-sk-newteam-<random> \
  -H "X-Admin-Token: prism-admin-demo" -H "Content-Type: application/json" \
  -d '{"status":"disabled"}'
```

## Console

The ops console (`GET /console`) is a React/Vite/TypeScript/Tailwind app
living in `ui/`, built into `prism/console/dist` — that build output is
**committed** so the gateway can serve it as static files with no build step
at deploy time. It logs in with the admin token (stored client-side, sent as
`X-Admin-Token`) and has four pages: Overview (stat cards + 30-day usage
chart), Keys (list/create/edit/disable), Logs (filterable, expandable rows),
and Cache (hit/miss stats overall and per key).

For frontend development:

```bash
cd ui && npm run dev
```

The dev server proxies `/admin` and `/health` to `http://localhost:8080`;
point it elsewhere with `PRISM_API_URL=http://localhost:8090 npm run dev` if
the gateway is on another port (the proxy is dev-only — the built assets are
served by the gateway itself and call same-origin `/admin`). **Run `npm run build` before
committing any change under `ui/`** — CI fails the `console` job if
`prism/console/dist` doesn't match a fresh build (`git diff --exit-code
prism/console/dist`).

## Design decisions

#### Atomic admission

`prism/admission.py` runs a **single Redis Lua script** that checks the
sliding-window rate limit and the monthly budget in one atomic round trip —
there is no read-then-write gap for a race to land in. The rate limit is a
ZSET of request timestamps (not a fixed epoch-minute bucket), trimmed to the
trailing 60s on every call, so a burst straddling a minute boundary still
can't exceed the limit in any 60-second window. If the request is admitted on
rate but rejected on budget, the reservation is rolled back (`ZREM`) so the
rejected call doesn't consume a rate-limit slot. Spend is recorded
separately, after the real cost is known (`record_spend`), incrementing a
per-tenant, per-calendar-month Redis counter. **One deliberate overshoot is
permitted and documented**: a stream is admitted against the budget
remaining *at start*, so an in-flight stream can push spend past the budget
by up to its own cost — the alternative (holding a reservation open for the
duration of a stream) was judged not worth the complexity for a demo-scale
gateway.

#### Timeout & failover policy

Every upstream call uses `httpx.Timeout(10.0, connect=3.0)` (`prism/main.py`)
— 10s default for read/write/pool, 3s connect. `prism/providers.py`
distinguishes two upstream failure
modes:

- **Skip immediately** (`skip_provider`): `429`, `503`, or a timeout
  (`status is None`). A provider that isn't answering, or is explicitly
  telling you to back off, gets exactly one attempt before the chain moves
  to the next provider — a hung upstream should never make the client wait
  through several retries's worth of timeouts (fixed from an earlier ~30s
  same-provider retry loop to ~10s; see `docs/verification-report.md`).
- **Retry with backoff** (`transient` but not `skip_provider`, i.e. `5xx`
  other than `503`): retried on the *same* provider with exponential
  backoff, up to `retry.max_attempts` from `gateway_config.sample.json` —
  a flaky provider erroring intermittently is worth retrying in place.

Anything else (a non-transient 4xx) fails the chain immediately.

#### Cache scoping

`prism/cache.py` keys the semantic cache by `(virtual_key, model_alias)` —
never shared across tenants or aliases — using a `WHERE` clause plus a
pgvector nearest-neighbor search on the embedding column. The embedded text
is the **full role-prefixed message array** (`"user: ...\nassistant:
...\nuser: ..."`), not just the last message, so a different conversation
history can never produce a false hit even if the final question matches.
Similarity threshold is per-tenant (search: 0.92, free-tier: 0.85 — looser
thresholds trade recall for false-positive risk, calibrated in
`docs/verification-report.md`). Refusal-shaped responses are never stored
(`_REFUSAL_MARKERS`), so a transient refusal can't get cached and replayed
forever. Cache hits are metered as **served tokens at $0 cost** (the tokens
in the cached response's own `usage` are logged, cost stays zero) — this is
what makes client-side token sums reconcile exactly against `/admin/usage`.
There is **no TTL** — see [Known limitations](#known-limitations).

#### Routing (`auto` tier)

`prism/routing.py` combines two **generic** difficulty signals — neither
tuned against the eval set — with a hand-authored anchor-embedding vote:

- Regex signal lists (`COMPLEX_SIGNALS`/`SIMPLE_SIGNALS`) for reasoning/
  design/proof markers vs. lookup/transform markers, matched on the last
  user message.
- Two centroids computed once at startup from hand-authored anchor prompts
  (`FAST_ANCHORS`/`SMART_ANCHORS` — 15 each, written independently of
  `data/routing_eval.jsonl`), used as a tie-breaker when signal counts are
  equal.

`data/routing_eval.jsonl` labels are **only read by `prism.eval_routing`**
for scoring — the router itself never sees expected tiers, so the eval
number reflects generalization, not overfitting to the answer key. The last
user message is truncated to 2000 chars (head + tail, keeping the trailing
question) before classification. Measured accuracy: **20/20 (1.0)** against
a length-based baseline of **0.45** (`docs/verification-report.md`).

#### Streaming

`prism/streaming.py` passes upstream SSE chunks through **unbuffered** —
each line is forwarded as it arrives, never assembled into a full completion
first. Usage/cost are only known from the **final chunk**, so metering and
cache-store happen in a `BackgroundTask` that runs after the response has
closed. A mid-stream upstream failure emits one `data:` SSE error event and
stops — it never splices a second provider's output into an already-started
stream. `x-prism-cost-usd` is intentionally **omitted** on streaming
responses (headers go out before the cost is known); `x-prism-provider`,
`x-prism-cache`, and `x-prism-fallback` are still sent up front.

#### Metering

`prism/metering.py` computes cost as `Decimal`, quantized to 8 decimal
places, from **provider-reported `usage` only** — never client-declared
token counts. Budget windows are calendar months, reset-on-read (no
proration). Redis holds the live per-tenant/per-month spend counter for fast
admission checks; on startup, `Admission.rebuild` reconstructs it from
Postgres's `usage_monthly` table, so a gateway restart (or a fresh
`docker compose up`) always brings Redis spend counters back in sync with
Postgres, even after a Redis restart — the rebuild runs once, at gateway
startup, not on every Redis reconnect. If Redis alone restarts while the
gateway keeps running, budget enforcement runs against empty counters until
the gateway itself is restarted (see [Known limitations](#known-limitations)).

## Testing & verification

```bash
.venv/bin/pytest -q                                  # 67 tests, unit + integration
.venv/bin/python -m prism.eval_routing                # routing accuracy vs data/routing_eval.jsonl
.venv/bin/python scripts/smoke_test.py --url http://localhost:8080 --key prism-sk-search-1a2b3c
.venv/bin/python scripts/load_test.py --url http://localhost:8080 --key prism-sk-free-7g8h9i \
    --model fast --requests 30 --concurrency 10 --rpm-limit 10
```

Full live-verification results (smoke, load + `/admin/usage` reconciliation,
routing eval, cache calibration, four-part failure drill, budget drill, added
latency) are in **[`docs/verification-report.md`](docs/verification-report.md)**.

## Known limitations

- **Single-instance rate limiting.** Counters live in Redis but are only
  ever driven by one gateway process; a distributed deployment behind a load
  balancer would need per-instance coordination (Stretch, not built).
- **Stream budget overshoot.** A stream is admitted against budget-remaining
  at start and can overshoot by its own cost (see
  [Atomic admission](#atomic-admission)) — permitted by design.
- **No cache TTL/eviction.** Cache entries never expire; a time-sensitive
  prompt ("what's the latest version of X") can serve a stale cached answer
  indefinitely.
- **`tokens_per_minute` is stored but not enforced** — only
  `requests_per_minute` gates admission today.
- **Demo-grade admin token.** `PRISM_ADMIN_TOKEN` is a single static shared
  secret, not per-admin auth. The console keeps it in `localStorage`, which
  any XSS in the console could read — acceptable here because the console has
  no user-generated HTML (all values are rendered as text by React) and the
  token is a demo secret, but a production build should move to a real login
  endpoint that sets an `HttpOnly`, `SameSite=Strict` session cookie so the
  credential is never reachable from JavaScript.
- **Redis spend counters aren't rebuilt on a bare Redis restart.**
  `Admission.rebuild` only runs at gateway startup. If Redis restarts (or is
  flushed) while the gateway process keeps running, its per-tenant spend
  counters come back at zero and budget enforcement runs against empty
  counters until the gateway itself is restarted.

## Repo map

Starter pack (provided, not modified except where noted):

- `data/` — seed tenants, model pricing, gateway config, routing eval set,
  sample requests.
- `scripts/` — `mock_provider.py`, `smoke_test.py`, `load_test.py`,
  `validate_pack.py`.
- `docs/API_CONTRACT.md`, `docs/DATA_MODEL.md`, `docs/EVALUATION_GUIDE.md`,
  `docs/IMPLEMENTATION_GUIDE.md` — capstone spec docs.
- `PRISM_PROBLEM_STATEMENT.md` — the assignment.

This submission:

- `prism/` — the gateway (`main.py`, `admission.py`, `cache.py`, `config.py`,
  `db.py`, `embeddings.py`, `errors.py`, `eval_routing.py`, `metering.py`,
  `providers.py`, `routing.py`, `streaming.py`, `admin.py` + `console/dist`,
  the committed console build).
- `ui/` — React/Vite/TS/Tailwind source for the console (see
  [Console](#console)); builds into `prism/console/dist`.
- `tests/` — 67 pytest tests across config, metering, db, admission,
  providers, gateway, streaming, cache, routing, admin, admin keys, tenants.
- `Dockerfile` / `.dockerignore` — one image for the gateway and the mock
  providers, with the embedding model baked in.
- `docker-compose.yml` — the full stack: gateway, Postgres (pgvector), Redis,
  and two mock providers.
- `DEMO.md` — presenter script: bring-up, resets, eight demo acts with captured
  output, Q&A prep, timing plans.
- `docs/verification-report.md` — live verification run (this branch).
- `.github/workflows/ci.yml` — pytest (backend) + console build staleness
  check (frontend) on every push/PR.
- `docs/superpowers/` — internal spec/plan working notes from the build
  process, kept for traceability.
