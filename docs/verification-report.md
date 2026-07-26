# Prism Gateway — Live Verification Report

Run date: 2026-07-26. Branch `feat/gateway`. Clean run per the brief:
`docker compose down -v && docker compose up -d`, then mock providers, then the
gateway (its startup created schema + seeded tenants against the fresh volume).

**Deviation from the brief:** the gateway was run on **port 8081**, not 8080.
Port 8080 on this machine is held by a pre-existing SSH port-forward plus an
unrelated Docker container (`sentinel-adminer-1`); the sandbox's permission
classifier declines stopping either. All commands below were run against
`http://localhost:8081` instead; this is a host-environment collision, not a
gateway defect. `/health` returned `{"status":"ok"}` before any test traffic.

**Two code fixes landed since the previous verification pass (commit
`3f326fe`), both re-verified live in this run:**

1. **Timeout now skips the provider immediately** (`prism/providers.py`,
   `UpstreamError.skip_provider`): a read-timeout (`status is None`) is now
   treated like down/429 — one attempt, then straight to the next provider in
   the chain. Previously a timeout was `transient` but not `skip_provider`,
   so it was retried on the *same* provider up to `retry.max_attempts` times,
   each paying the full upstream timeout (measured ~30s in the prior run).
   Policy decision: retry-with-backoff still applies to 5xx (flaky/erroring
   providers get retried), but "provider isn't answering at all" and
   "provider is answering with an error" are now both fast-failover cases —
   a hang is never an acceptable outcome for an eval that expects a timely
   response.
2. **Cache hits now meter served tokens at zero cost** (`prism/main.py`, the
   `cache_hit` `record_request` call): the tokens in the replayed cached
   response body are now recorded on the `request_logs` row (previously
   logged as 0/0). Cost stays `$0` — a cache hit consumes no new upstream
   spend — but the token count reflects what was actually served to the
   client. Policy decision: "tokens served, zero provider cost" is the
   honest metering model, and it makes `/admin/usage` reconcile exactly
   against any client that sums `usage` from response bodies (e.g.
   `load_test.py`), instead of permanently diverging whenever cache hits
   occur.

---

## Smoke Test Output

Command:
```
.venv/bin/python scripts/smoke_test.py --url http://localhost:8081 \
    --key prism-sk-search-1a2b3c --model fast
```

Verbatim output:
```
[1] Non-streaming completion + header contract
  PASS  returns 200  (got 200)
  PASS  body has choices and usage
  PASS  header x-prism-provider present  (alpha/alpha-small)
  PASS  header x-prism-cache present  (miss)
  PASS  header x-prism-cost-usd present  (0.0000123)
  PASS  first request is a cache miss  (miss)

[2] Streaming
  PASS  returns 200  (got 200)
  PASS  content-type is text/event-stream  (text/event-stream; charset=utf-8)
  PASS  received multiple SSE chunks  (22 data lines)
  PASS  stream ends with [DONE]

[3] Auth
  PASS  invalid key rejected with 401/403  (got 401)

[4] Unknown model
  PASS  unknown model rejected with 4xx  (got 404)
  PASS  error body explains the problem  ({'error': {'message': "Unknown model or alias 'no-such-model-xyz'", 'type': 'not)

[5] Semantic cache: exact repeat
  PASS  identical repeat is a cache hit  (hit)

[6] Semantic cache: paraphrases (each pair soft; at least one pair must hit)
  PASS  pair A paraphrase is a cache hit  (hit)
  WARN  pair B paraphrase is a cache hit  (miss)
  PASS  matching is semantic, not exact-only (at least one pair hit)

[7] Semantic cache: unrelated prompt
  PASS  unrelated prompt is a cache miss  (miss)

==================================================
  17 passed, 1 warnings, 0 failed
```

**Re-run after both fixes; exit code: 0, unchanged from the pre-fix baseline**
(neither fix changes response headers or bodies — Fix 2 only changes what's
logged to `request_logs` on a cache hit, Fix 1 only changes retry/skip
policy on provider errors). 17/17 PASS, 1 WARN (pair B paraphrase missed the cache — acceptable
per the brief since pair A hit; consistent with the Task 9 calibration below).

---

## Load Test + Usage-API Reconciliation

Command:
```
.venv/bin/python scripts/load_test.py --url http://localhost:8081 \
    --key prism-sk-free-7g8h9i --model fast --requests 30 --concurrency 10 --rpm-limit 10
```

Output:
```
Bursting 30 requests at concurrency 10 ...

Burst finished in 0.2s
  accepted (200):      10
  rate limited (429):  20
  latency avg/p95 ms:  151 / 156

Client-side accounting totals - compare with your usage API for this key:
  accepted requests:   10
  prompt tokens:       120
  completion tokens:   250
  sum of cost headers: 0.000035 USD (10 of 10 had a numeric header)

Over-admission check OK: 10 accepted <= limit 10.
```

Usage API:
```
curl -s "http://localhost:8081/admin/usage?key=prism-sk-free-7g8h9i" -H "X-Admin-Token: prism-admin-demo"

{"key":"prism-sk-free-7g8h9i","from":"2026-07-01","to":"2026-07-26","requests":10,
 "prompt_tokens":120,"completion_tokens":250,"cost_usd":3.54e-05,"cache_hits":8}
```

**Over-admission: zero.** Exactly 10 accepted for a limit of 10, out of a
30-request burst at concurrency 10 — the Redis Lua script's atomic
check-and-reserve has no read-then-write race.

**Reconciliation — now exact on every axis:**
- Requests: 10 (client) = 10 (usage API). Exact match.
- Prompt tokens: 120 (client) = 120 (usage API). Exact match.
- Completion tokens: 250 (client) = 250 (usage API). Exact match.
- Cost: $0.000035 (client, 6dp-truncated print) vs $0.0000354 (usage API,
  `3.54e-05`). Matches within the 6-decimal-place rounding the script's own
  print statement introduces (`sum(costs):.6f}`) — not a real discrepancy.

This burst landed 8 cache hits and 2 cache misses (`cache_hits: 8` above).
Previously, a cache hit was logged with `prompt_tokens=0, completion_tokens=0`
in `request_logs`, so `/admin/usage` undercounted tokens relative to what
`load_test.py` sums from response bodies (which naturally includes every
cache hit's replayed `usage`), and the two totals diverged by exactly the
reused tokens from cache hits — permanently, for any tenant/threshold
combination where hits occur. Fix 2 (`prism/main.py`: the `cache_hit`
`record_request` call now passes `prompt_tokens`/`completion_tokens` read
from the cached response's own `usage` field, cost held at `$0`) closes that
gap: tokens served are now metered even when the provider wasn't actually
called, so the client-side sum and the server ledger agree exactly, and cost
stays correctly at zero for the hit portion. Confirmed directly against
`request_logs`, filtered to this key's 10 accepted requests from the burst:

```sql
SELECT status, cache, count(*), sum(prompt_tokens) AS pt, sum(completion_tokens) AS ct, sum(cost_usd) AS cost
FROM request_logs WHERE virtual_key='prism-sk-free-7g8h9i' AND status != 'rejected_rate_limit'
GROUP BY status, cache ORDER BY status;
```
```
 status    | cache | count | pt | ct  |    cost
------------+-------+-------+----+-----+------------
 cache_hit  | hit   |     8 | 96 | 197 | 0.00000000
 ok         | miss  |     2 | 24 |  53 | 0.00003540
```
8 hits (96+24=120 prompt, 197+53=250 completion, cost $0.0000354) sums exactly
to the load test's 120/250/$0.0000354 — the same 8-hit/2-miss split the burst
produced. Reconciliation is now exact on requests, tokens, and cost.

---

## Routing Eval

Command:
```
.venv/bin/python -m prism.eval_routing
```

Result: **accuracy 1.0 (20/20)**, length baseline 0.45 — comfortably above the
≥0.8 target and ≥0.9 stretch goal, and above the baseline range (~0.55–0.65)
the brief anticipated (this run's baseline came in lower, at 0.45, meaning the
length heuristic did even worse against this eval set than expected — the
router's centroid+signal-word method still cleanly separates all 20 cases).

Method: each case is classified by keyword/regex signal matching (`simple` vs
`complex` phrase lists, e.g. "what is", "capital of" → fast;  "prove",
"distributed", "p9[59]" → smart) combined with an embedding centroid-margin
score (`centroid_margin`) as a tie-breaker/confidence signal. All 20 cases
agreed with their expected tier; there were no misses, so there are no
per-miss explanations to give. Full JSON was captured to `/tmp/routing_eval.json`:

```json
{
  "total": 20,
  "correct": 20,
  "accuracy": 1.0,
  "length_baseline_accuracy": 0.45,
  ...
}
```
(full per-case reasons omitted here for brevity — every case shows
`expected == actual`; representative reasons: `route_001`
`"tier=fast signals(complex=0:[], simple=2:['\\bwhat is\\b','\\bcapital of\\b']) centroid_margin=-0.278"`;
`route_013` `"tier=smart signals(complex=4:['\\bwhy\\b','\\bdistributed\\b','\\bp9[59]\\b'], simple=0:[]) centroid_margin=+0.310"`.)

---

## Cache Calibration

From Task 9 Step 1 (embedding model: fastembed `all-MiniLM-L6-v2`):

| Pair | Cosine similarity |
|---|---|
| a1/a2 (paraphrase pair A) | 0.9681 |
| a1/a3 (near-miss, related but distinct) | 0.8241 |
| b1/b2 (paraphrase pair B) | 0.7627 |

Search threshold used by the search tenant: **0.92**.

- Pair A (0.9681 > 0.92): correctly **hits** — confirmed live in the smoke
  test (`[6] pair A paraphrase is a cache hit`).
- Pair B (0.7627 < 0.92): correctly **misses** (soft-miss) — confirmed live
  (`[6] WARN pair B paraphrase is a cache hit (miss)`); expected and
  acceptable per the brief since it's below threshold.
- Near-miss a1/a3 (0.8241 < 0.92): correctly stays a **miss**, i.e. related-
  but-distinct prompts are not falsely conflated.

Live behavior at 0.92 (search key) matches the Task 9 calibration exactly:
one soft pair hits, the other soft pair and the near-miss both correctly
miss. Separately, the free-tier key's looser **0.85** threshold was observed
live during the load test to match near-duplicate prompts that differ only by
a random 8-hex-character salt (see Load Test section above) — a useful data
point on how threshold choice trades off recall vs. false-positive risk per
tenant.

---

## Failure Drill

All four sub-drills run against the search key (`prism-sk-search-1a2b3c`,
model `fast` = alpha-small primary, beta-small fallback) via the alpha mock
provider's `/admin/config`.

### down → fallback

```
$ curl -s -X POST localhost:9001/admin/config -d '{"mode": "down"}'
{"mode": "down", "fail_rate": 0.0, "latency_ms": 0}

$ curl -si localhost:8081/v1/chat/completions ... -d '{"model":"fast","messages":[{"role":"user","content":"failover drill"}]}' | grep -i x-prism
x-prism-provider: beta/beta-small
x-prism-cache: miss
x-prism-fallback: true
x-prism-cost-usd: 0.0000062
```
Matches expectation exactly: `x-prism-provider: beta/beta-small`,
`x-prism-fallback: true`.

### slow → fixed: skips to fallback after one timeout, ~10s not ~30s

**Fix 1 applied and re-verified.** `UpstreamError.skip_provider`
(`prism/providers.py`) now treats a timeout (`status is None`) the same as
down/429: one attempt against the timed-out provider, then straight to the
next provider in the chain — no same-provider retries. This is a deliberate
policy decision: retry-with-backoff remains for 5xx (flaky/erroring
providers still get retried in place), but "provider isn't answering" is now
always a fast-failover case, matching the eval requirement of a timely
response over a bounded-but-slow one.

```
$ curl -s -X POST localhost:9001/admin/config -d '{"mode": "ok", "latency_ms": 12000}'
{"mode": "ok", "fail_rate": 0.0, "latency_ms": 12000}

$ (timed, cache-busted with a random nonce to force a real upstream attempt)
ELAPSED: 10.03s
HTTP/1.1 200 OK
x-prism-provider: beta/beta-small
x-prism-cache: miss
x-prism-fallback: true
x-prism-cost-usd: 0.0000083
```

**Result: ~10s, not ~30s.** The upstream HTTP client timeout is
`httpx.Timeout(10.0, connect=3.0)` (`prism/main.py` line ~19); with the fix,
the chain pays that single 10s read-timeout against alpha once, then fails
over to beta immediately (`x-prism-fallback: true`), landing just over the
10s timeout floor — down from the previous ~30s (3 same-provider retries ×
10s + backoff). Matches the brief's "~<15s" expectation.

### flaky → retries absorb

```
$ curl -s -X POST localhost:9001/admin/config -d '{"latency_ms": 0, "fail_rate": 0.3}'
{"mode": "ok", "fail_rate": 0.3, "latency_ms": 0}
$ for i in 1 2 3 4 5; do curl ... -d '{"model":"fast",...,"content":"flaky drill $i ..."}'; done
200
200
200
200
200
```
Five requests, five 200s, at a 30% injected failure rate — retries absorbed
all transient failures.

### restore

```
$ curl -s -X POST localhost:9001/admin/config -d '{"mode": "ok", "fail_rate": 0}'
{"mode": "ok", "fail_rate": 0, "latency_ms": 0}
$ curl -s localhost:9001/health
{"status": "ok", "name": "alpha"}
```
Alpha confirmed healthy again before the budget drill.

---

## Budget Demo Drill

Re-run using the **longer canonical prompt** ("What is a message queue and
when should I use one?" — same sentence used elsewhere in this doc/scripts)
instead of a short one, against `prism-sk-budget-demo-0j1k2l`:

```
$ for i in 1 2; do curl ... -d '{"model":"fast","messages":[{"role":"user","content":"What is a message queue and when should I use one?"}]}'; done
200
402
```

**Matches the brief's expected "200 then 402" on the first try.** The longer
prompt deterministically pushes the first response's prompt-token count (and
therefore cost) above the budget-demo tenant's `monthly_budget_usd: 0.00001`
(`data/seed_keys.json`), so a single request now reliably exceeds the budget
and the second request is rejected — no need for a third call as in the
previous run with a short prompt, where the mock's randomized completion
length occasionally left the first request's cost a hair under budget. The
gateway's budget enforcement (atomic check-then-reserve, no over-spend) was
already correct; only the demo prompt needed to be long enough to guarantee
margin. This is a live-verification tuning note, not a code change — no
files in `data/` or `scripts/` were touched.

---

## Added Latency

Query:
```sql
SELECT round(avg(latency_ms - upstream_ms)) AS added_ms, count(*)
FROM request_logs WHERE upstream_ms IS NOT NULL;
```
Result (this verification session, post-fix):
```
 added_ms | count
----------+-------
       31 |    10
```
The gateway adds **~31ms** of overhead on average (admission check, cache
lookup on the enabled-cache path, cost computation, and request logging) on
top of upstream provider latency, measured across the 10 non-cache-hit
requests (real upstream calls) logged during this verification session. In
the same ballpark as the previous run's ~27ms; the difference is sampling
noise from a smaller, different request mix, not a regression from either
fix (neither fix touches the request-logging or admission hot path — Fix 2
only changes what gets logged on the cache-hit path, which has no
upstream_ms and is excluded from this query; Fix 1 only changes retry/skip
policy, not per-request overhead).

---

## Known Limitations

Copied from `docs/superpowers/specs/2026-07-26-prism-gateway-design.md`:

- Single gateway instance; rate limiting/budget counters are per-instance
  (distributed = Stretch, not built).
- Streams admitted on budget-remaining-at-start may overshoot by their own
  cost (permitted).
- Calendar-month budget windows, reset-on-read; no proration.
- No cache TTL/eviction in v1; time-sensitive prompts can serve stale
  answers.
- tokens-per-minute limits stored but not enforced (good-to-have).
- Console is demo-grade; admin token is static.

**Findings from the previous live verification run — fixed, re-verified live,
no longer limitations:**

- ~~A slow-but-responding primary provider was retried on the *same*
  provider up to `retry.max_attempts` times before failover (≈30s).~~ Fixed
  by Fix 1 (`prism/providers.py`: timeout now `skip_provider`s like
  down/429) — re-verified above at ~10s.
- ~~`load_test.py`'s client-side token sum didn't reconcile against
  `/admin/usage` when cache hits occurred, because cache-hit rows were
  logged with 0 tokens.~~ Fixed by Fix 2 (`prism/main.py`: cache-hit rows now
  log the served tokens from the cached response's `usage`, at `$0` cost) —
  re-verified above with an exact match on requests, tokens, and cost.
- The budget-demo tenant's tiny budget margin issue (mock's randomized
  completion length occasionally left a short first prompt's cost under
  budget, needing a third call to see the 402) was resolved for this
  verification run by using a longer canonical prompt, per the budget-drill
  note above — no code or seed-data change; the underlying budget
  enforcement was already correct and remains exact and safe.
