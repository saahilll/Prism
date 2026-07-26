# Prism Gateway — Live Verification Report

Run date: 2026-07-26. Branch `feat/gateway`. Clean run per the brief:
`docker compose down -v && docker compose up -d`, then mock providers, then the
gateway (its startup created schema + seeded tenants against the fresh volume).

**Deviation from the brief:** the gateway was run on **port 8081**, not 8080.
Port 8080 on this machine was already bound by an unrelated, pre-existing
Docker container (`sentinel-adminer-1`, from a different project) and the
sandbox's permission classifier declined the `docker stop` needed to free it.
All commands below were run against `http://localhost:8081` instead; this is
a host-environment collision, not a gateway defect. `/health` returned
`{"status":"ok"}` before any test traffic.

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

**Exit code: 0.** 17/17 PASS, 1 WARN (pair B paraphrase missed the cache — acceptable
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
  latency avg/p95 ms:  148 / 153

Client-side accounting totals - compare with your usage API for this key:
  accepted requests:   10
  prompt tokens:       120
  completion tokens:   249
  sum of cost headers: 0.000086 USD (10 of 10 had a numeric header)

Over-admission check OK: 10 accepted <= limit 10.
```

Usage API:
```
curl -s "http://localhost:8081/admin/usage?key=prism-sk-free-7g8h9i" -H "X-Admin-Token: prism-admin-demo"

{"key":"prism-sk-free-7g8h9i","from":"2026-07-01","to":"2026-07-26","requests":10,
 "prompt_tokens":60,"completion_tokens":129,"cost_usd":8.64e-05,"cache_hits":5}
```

**Over-admission: zero.** Exactly 10 accepted for a limit of 10, out of a
30-request burst at concurrency 10 — the Redis Lua script's atomic
check-and-reserve has no read-then-write race.

**Reconciliation:**
- Requests: 10 (client) = 10 (usage API). Exact match.
- Cost: $0.000086 (client, 6dp-truncated print) vs $0.0000864 (usage API,
  `8.64e-05`). Matches within the 6-decimal-place rounding the script's own
  print statement introduces (`sum(costs):.6f}`) — not a real discrepancy.
- Tokens: **120/249 (client) vs 60/129 (usage API) — do not match**, and this
  is expected given what actually happened, not a ledger bug. Querying
  `request_logs` for this key shows the accepted burst was 5 cache misses and
  5 cache hits:

  ```
       status        | cache | prompt_tokens | completion_tokens |  cost_usd
  ---------------------+-------+---------------+-------------------+------------
   ok (x5, one abridged)| miss  |            12 |             24-27 | ~0.000018
   cache_hit (x5)       | hit   |             0 |                 0 | 0.00000000
  ```

  `prism-sk-free-7g8h9i` has semantic cache enabled at threshold **0.85**
  (looser than the search key's 0.92). The load test's "cache-busting" salt is
  only an 8-hex-char prefix on an otherwise-identical sentence
  ("What is a message queue and when should I use one?"), and its embedding
  similarity to the first request comfortably clears 0.85, so half the burst
  became cache hits. On a cache hit, `prism/main.py` (lines ~134-146) returns
  the *original* cached response body — which still carries that original
  response's non-zero `usage.prompt_tokens`/`completion_tokens` — but records
  the request in `request_logs` with `prompt_tokens=0, completion_tokens=0,
  cost_usd=0` (lines ~135-142), which is correct: a cache hit consumes no new
  upstream tokens and should not be billed again. `load_test.py` naively sums
  whatever `usage` the JSON body reports, so it double-counts the reused
  tokens from every cache hit. **Net: requests and cost reconcile exactly;
  tokens do not, and the gap (120→60, 249→129) is fully explained by 5 cache
  hits whose replayed-body token counts the client script isn't designed to
  discount.** This is a test-script/tenant-config interaction, not a gateway
  billing defect — the billing ledger (`request_logs` / `/admin/usage`) is
  internally correct and the DB total exactly matches accepted-real-miss
  totals (60 prompt / 129 completion / summed cost).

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

### slow → does not hang, but is slower than the brief's "~<15s"

```
$ curl -s -X POST localhost:9001/admin/config -d '{"mode": "ok", "latency_ms": 12000}'
{"mode": "ok", "fail_rate": 0.0, "latency_ms": 12000}

$ (timed, cache-busted with a random nonce to force a real upstream attempt)
ELAPSED: 30s
HTTP/1.1 200 OK
x-prism-provider: beta/beta-small
x-prism-cache: miss
x-prism-fallback: true
x-prism-cost-usd: 0.0000088
```

**Finding (real, not patched):** the request never hangs and does complete
correctly via fallback with `x-prism-fallback: true`, but it took **~30
seconds**, not the "~<15s" the brief expects. Root cause, read from
`prism/providers.py` and `prism/main.py`: the upstream HTTP client timeout is
`httpx.Timeout(10.0, connect=3.0)` (`prism/main.py` line ~19), and a timeout
is treated as a *transient* error (`UpstreamError.transient` is true when
`status is None`) rather than a `skip_provider` error (only 429/503 skip
straight to the next provider — see `providers.py` `_walk`, lines ~127-148).
`data/gateway_config.sample.json`'s retry config is `max_attempts: 3`, so a
slow-but-not-erroring primary is retried on the **same** provider up to 3
times, each paying the full 10s read timeout, before the chain finally moves
to the healthy fallback: ≈ 3×10s + backoff (200ms + 400ms) ≈ 30.6s, which
matches the measured 30s. It is bounded and correct (always resolves, never
an infinite hang, and the fallback response is right), but the specific
"<15s" latency target in the brief is not met for a provider whose *outage
mode* is "very slow" rather than "erroring" — a real behavior worth flagging,
not a script issue, and one this task's rules say to report rather than
patch in `prism/`.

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

Command run per the brief (2 requests against `prism-sk-budget-demo-0j1k2l`):
```
200
200
```

**This did not match the brief's expected "200 then 402."** Investigation
(querying `request_logs` and the Redis `spend:*` key) shows why, and shows the
gateway's budget enforcement itself is correct:

```
 status | prompt_tokens | completion_tokens |  cost_usd
--------+---------------+-------------------+------------
 ok     |             3 |                15 | 0.00000945
 ok     |             3 |                20 | 0.00001245
```

The seed comment in `data/seed_keys.json` describes the budget-demo tenant's
`monthly_budget_usd: 0.00001` as "deliberately tiny... less than one
request's cost at the mock prices," intending the **first** request alone to
exceed the budget so the **second** is rejected. In this run, request 1 cost
$0.00000945 — a hair *under* $0.00001 — because the mock provider's
completion length (and hence token count) is randomized per call, so the
first request was admitted twice before cumulative spend
($0.0000219) finally exceeded the $0.00001 budget. A third request confirmed
the rejection fires correctly and safely:

```
$ curl ... (3rd request)
402
$ redis-cli GET "spend:prism-sk-budget-demo-0j1k2l:2026-07"
0.0000219   # unchanged - rejected before any upstream call, no over-spend
```

**Conclusion:** the atomic budget check-then-reserve is correct (no
over-spend, rejection is immediate and free once tripped) — this is a margin
issue in the demo seed data (`data/seed_keys.json`), not a gateway logic bug:
the tiny budget is not reliably smaller than *one* mock-provider response's
cost given the mock's randomized completion length, so the live demo
sometimes needs a third call rather than a second to show the 402. Not
patched per this task's scope (no changes to `data/`).

---

## Added Latency

Query:
```sql
SELECT round(avg(latency_ms - upstream_ms)) AS added_ms, count(*)
FROM request_logs WHERE upstream_ms IS NOT NULL;
```
Result:
```
 added_ms | count
----------+-------
       27 |    17
```
The gateway adds **~27ms** of overhead on average (admission check, cache
lookup on the enabled-cache path, cost computation, and request logging) on
top of upstream provider latency, measured across the 17 non-cache-hit
requests logged during this verification session.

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

**Additional limitations surfaced by this live verification run** (see
detail above; not in the original spec list):

- A slow-but-responding primary provider (no error, just high latency) is
  retried on the *same* provider up to `retry.max_attempts` times before
  failover, each paying the full upstream timeout — failover latency in this
  mode is ≈ `max_attempts × upstream_timeout`, not bounded by a single
  timeout. Measured at ~30s in this environment (10s timeout × 3 attempts +
  backoff), versus the "~<15s" expectation for this scenario.
- The `load_test.py` script's client-side token accounting does not discount
  cache hits, so it will not reconcile token totals against `/admin/usage`
  for any tenant whose cache is enabled with a threshold loose enough to
  match the script's salted near-duplicate prompts (observed at the free-
  tier key's 0.85 threshold). Cost and request-count reconciliation are
  unaffected and exact.
- The budget-demo tenant's tiny budget margin assumes a single mock response
  costs more than the budget; because the mock's completion length (and thus
  cost) is randomized, this is not always true request-to-request, so the
  live 402 demo can require a third call instead of the scripted second one.
  Budget enforcement itself remains exact and safe in all cases observed.
