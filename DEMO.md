# Prism — Capstone Demo Script

**AI Engineering Bootcamp capstone · Multi-Provider LLM Gateway**

This is the presenter's script: how to bring the system up, what to say, what
to run, and what will appear on screen. Every command and every output in the
"Live demo" section was executed against this machine and captured verbatim.

> **Everything runs in Docker.** `docker compose up -d` starts the gateway,
> Postgres, Redis and both mock providers — five containers, one command, no
> host Python needed for the demo itself.
>
> **Port note:** the README documents `8080` as the project default, but on this
> machine `8080` is taken (SSH tunnel), so this script publishes the gateway on
> **`8090`** via `PRISM_PORT=8090`. On a clean machine drop the variable and use
> `8080` everywhere below.

---

## Contents

1. [Bring the system up](#1-bring-the-system-up)
2. [Reset to a clean demo state](#2-reset-to-a-clean-demo-state)
3. [Opening: the problem (2 min)](#3-opening-the-problem-2-min)
4. [The architecture (3 min)](#4-the-architecture-3-min)
5. [The code (5 min)](#5-the-code-5-min)
6. [Live demo — 8 acts (8 min)](#6-live-demo--8-acts-8-min)
7. [Deep-dive talking points](#7-deep-dive-talking-points)
8. [Q&A preparation](#8-qa-preparation)
9. [Limitations — say these before you're asked](#9-limitations--say-these-before-youre-asked)
10. [Timing plans](#10-timing-plans)
11. [Troubleshooting](#11-troubleshooting)

---

## 1. Bring the system up

One command. Run it from `/Users/saahil/Documents/Prism`.

### Step 1 — Docker VM (colima, not Docker Desktop)

```bash
colima start
```

Takes ~90 seconds cold. Skip if `colima status` already says running.

### Step 2 — The whole stack

```bash
pkill -f mock_provider.py            # kill strays from the old host-run flow, if any
PRISM_PORT=8090 docker compose up -d --build
docker compose ps
```

Five containers: `gateway`, `postgres`, `redis`, `mock-alpha`, `mock-beta`.
The gateway waits on the Postgres and Redis healthchecks before it starts, then
creates the schema, seeds tenants from `data/seed_keys.json`, and rebuilds the
Redis spend counters from Postgres — so this always lands in a consistent state.

**The first `--build` takes ~3–4 minutes** (it bakes the 90 MB `all-MiniLM-L6-v2`
embedding model into the image). Every later start is seconds, and there is no
model download at run time — the first cached request is fast on stage.

### Step 3 — Confirm the stack is live

```bash
curl -s http://localhost:8090/health         # {"status":"ok"}
curl -s http://localhost:9001/health         # {"status": "ok", "name": "alpha"}
curl -s http://localhost:9002/health         # {"status": "ok", "name": "beta"}
```

`/health` checks **both** Postgres and Redis, so a green response proves the
whole stack is wired.

### Step 4 — Confirm before you present

```bash
docker compose exec gateway python -m prism.eval_routing | head -6
# -> "accuracy": 1.0, "length_baseline_accuracy": 0.45
open http://localhost:8090/console           # admin token: prism-admin-demo
```

The test suite runs on the host (tests aren't shipped in the image) against the
same containerised Postgres and Redis — optional on demo day, worth it the night
before:

```bash
.venv/bin/pytest -q                          # -> 70 passed
```

### Shutting down

```bash
docker compose down          # add -v to also wipe the database
```

---

## 2. Reset to a clean demo state

**Read this before demoing — it will save you.** Postgres data persists in a
Docker volume across restarts, which affects two demos:

| Problem | Why | Fix |
|---|---|---|
| The cache demo shows `hit` on the *first* call | That exact prompt was already cached in a previous run | Use a prompt you have never run, or full reset |
| The budget demo returns `402` on the *first* call | `budget-demo` already spent its $0.00001 in a previous run | Reset that key's spend counter (below) |

### Targeted reset — run this immediately before you present ⭐

Two commands. They make the cache act and the budget act repeatable **without**
wiping your chart data:

```bash
# 1. clear cached answers for the demo key -> the cache act shows miss then hit
docker exec prism-postgres-1 psql -U postgres -d prism \
  -tAc "DELETE FROM cache_entries WHERE virtual_key='prism-sk-search-1a2b3c';"

# 2. reset the budget key's spend -> the budget act shows 200 then 402
docker exec prism-redis-1 redis-cli DEL "spend:prism-sk-budget-demo-0j1k2l:$(date -u +%Y-%m)"
```

Verified: after these, the canonical message-queue pair gives `miss` → `hit`,
and the budget drill gives `200` → `402`. Both were run twice back to back to
confirm the reset is genuinely repeatable — you can rehearse as many times as
you like, as long as you re-run these two lines each time.

### Full reset — everything (use for a rehearsal, not right before presenting)

```bash
docker compose down -v && PRISM_PORT=8090 docker compose up -d
# the gateway comes back with it and re-creates the schema and re-seeds tenants
```

A full reset also empties the console's 30-day chart, which makes the dashboard
look sparse. **Recommendation: do a full reset the night before, generate some
traffic, then use only the targeted reset on demo day.**

### Why a nonce does NOT work (tested — don't try it)

An obvious-looking trick is to prefix the prompt with a random nonce so it's
always "new": `"(af745b) What is a write-ahead log?"`. **This was tested and it
fails.** The second run, with a different nonce but the same topic, returned
`hit` on the *first* call — because the topic dominates the embedding and a
6-character nonce barely moves the vector.

The lesson is actually a nice thing to say out loud if someone asks how robust
the cache is: *"it matches on meaning, and a random prefix isn't meaning."*

**Clearing the cache rows is the only reliable reset.** Use the command above.

### Similarity reference — which paraphrases clear the threshold

The `search` key's threshold is **0.92** — strict. Not every paraphrase clears
it. These pairs were measured on this machine with the actual embedder:

| Similarity | Pair | Clears 0.92? |
|---|---|---|
| **0.967** | "What is a message queue?" / "Explain what a message queue is." | ✅ safest |
| **0.961** | "What is idempotency in APIs?" / "Explain what idempotency means in APIs." | ✅ |
| **0.960** | "What is database sharding?" / "Explain what database sharding is." | ✅ |
| **0.960** | "What is a load balancer?" / "Explain what a load balancer is." | ✅ |
| 0.942 | "What is rate limiting?" / "Explain what rate limiting is." | ✅ thin margin |
| 0.938 | "How does DNS work?" / "Explain how DNS works." | ✅ thin margin |
| 0.913 | "What is a circuit breaker...?" / "Explain the circuit breaker pattern..." | ❌ **misses** |

**Use the message-queue pair** (0.967, the widest margin, and the one the README
documents). With the cache-clear reset above, it works every single time — no
need to hunt for an unused topic.

The general rule if you improvise: keep both sentences **short** and change only
the framing (`"What is X?"` → `"Explain what X is."`). That construction landed
0.94–0.97 in six of seven tests. The one failure rewrote more of the sentence.

> The 0.913 miss is a *good* thing to mention if it happens: "that pair scores
> 0.913, and this key's threshold is 0.92 — so it correctly declines to reuse
> an answer it isn't confident enough about. The threshold is a real dial."

---

## 3. Opening: the problem (2 min)

Don't open with architecture. Open with the pain. Ask the room to picture **five
teams at one company, all calling OpenAI directly.**

| What goes wrong | What Prism does about it |
|---|---|
| The provider API key is pasted into 5 codebases. One leak → rotate everywhere. | Teams get a **virtual key**; the real provider key lives in one place. |
| A $40k bill arrives and nobody knows which team spent it. | Every request is **metered and attributed** per key. |
| One team's runaway loop burns the shared quota. | **Per-key rate limits and monthly budgets**, enforced before the call. |
| The provider has an outage. Every app is down. | **Automatic failover** to a second provider. |
| The support bot is asked the same question 4,000 times a day — you pay 4,000 times. | **Semantic cache** — paraphrases of a question already answered are free. |
| Someone hardcoded an expensive model for a task a cheap one handles. | **Aliases** (`fast`/`smart`) plus **`auto`** routing per prompt. |

**Then the one-liner:**

> "Prism is one endpoint that sits in front of multiple LLM providers and does
> all six of those things. It speaks the exact OpenAI API, so applications point
> at it and change nothing else."

Analogy if the room is mixed-technical: **a corporate credit card system for
AI.** Each team gets a card with a spending limit and a list of what they may
buy. Finance sees every transaction. Nobody touches the real bank account.

Every feature in the codebase maps to one row of that table. If you know the
table, you can always answer *"why does this exist?"*

---

## 4. The architecture (3 min)

Draw or show this. It is the whole system.

```
   app ──Bearer prism-sk-search-1a2b3c──▶  ┌──────────┐
                                            │  PRISM   │
                                            └────┬─────┘
                                                 │
             ┌───────────────────────────────────┴──────┐
             │      8 gates, in a strict order           │
             │  1  who are you?         → 401            │
             │  2  is this valid?       → 400            │
             │  3  allowed this model?  → 404 / 403      │
             │  4  under your limits?   → 429 / 402      │
             │  5  which model, really? (auto routing)   │
             │  6  asked this before?   (cache → $0)     │
             │  7  call provider        (retry/failover) │
             │  8  bill it + log it                      │
             └───────┬───────────────────────┬───────────┘
                     ▼                       ▼
              alpha :9001              beta :9002  (backup)

   Postgres + pgvector = the ledger   (tenants, logs, usage, cache vectors)
   Redis               = the turnstile (rate-limit windows, spend counters)
```

**Two sentences to say over this picture:**

1. *"It's one function with eight checks in a fixed order — and the order is the design."*
2. *"Postgres is the truth; Redis is the turnstile. Postgres knows what happened; Redis decides what's allowed right now."*

That second sentence is the single most useful thing you can say. It explains
why there are two datastores at all, and it's the split the code actually makes:

- **Redis** answers *"may this request through, this instant?"* in under a
  millisecond, atomically. Rate-limit windows and live spend counters.
- **Postgres** holds everything you'd audit later: tenants, every request log,
  the monthly rollup, and the cached response vectors.
- On startup, the gateway **rebuilds the Redis counters from Postgres**, so
  wiping Redis is recoverable.

### Component inventory

| Piece | What it is | Why it's there |
|---|---|---|
| `prism/` | FastAPI gateway, ~1,100 lines / 13 modules | the system |
| `ui/` → `prism/console/dist` | React + Vite + TS + Tailwind ops console | see it working without curl |
| `scripts/mock_provider.py` | stdlib-only fake OpenAI provider, with failure injection; runs as the `mock-alpha` / `mock-beta` containers | demo failover without breaking a real vendor |
| Postgres + pgvector | durable ledger + vector search | one datastore for records *and* semantic cache |
| Redis | atomic admission control | the only place that can do this race-free |
| `Dockerfile` + `docker-compose.yml` | all five services, one image for gateway and mocks, embedding model baked in | `docker compose up -d` reproduces the whole demo anywhere |

---

## 5. The code (5 min)

### Module map — 13 files, each with one job

| File | Lines | Job |
|---|---|---|
| `main.py` | 207 | **the request path** — all 8 gates, top to bottom |
| `config.py` | 128 | load 3 JSON files into frozen dataclasses; alias → chain resolution |
| `db.py` | 130 | schema, tenant lookup, the log + rollup write |
| `admission.py` | 55 | the Redis Lua script — rate limit + budget, atomically |
| `providers.py` | 163 | HTTP provider client, retry/failover policy, the fake for tests |
| `routing.py` | 94 | `auto` tier classifier (regex signals + anchor embeddings) |
| `cache.py` | 56 | semantic cache lookup/store over pgvector |
| `streaming.py` | 114 | SSE pass-through + post-close metering |
| `metering.py` | 14 | cost from tokens × price table, in `Decimal` |
| `errors.py` | 42 | every error the API can return, in one place |
| `admin.py` | 282 | admin REST API + key CRUD + serves the console |
| `embeddings.py` | 17 | fastembed MiniLM wrapper, normalized vectors |
| `eval_routing.py` | 37 | scores the router against the labelled eval set |

**Say:** *"There's no ORM, no service layer, no DI container, no migration tool.
The schema is a string constant, the queries are SQL, and the app's dependency
container is FastAPI's `app.state`. At this size, adding those layers would cost
readability and buy nothing."*

### The request path — narrate one request

This is the centerpiece of the code explanation. It's **one function**,
`chat_completions` in `prism/main.py:75-202`, about 130 lines. Read it top to
bottom on screen and narrate:

> A request arrives: key `prism-sk-search-...`, model `"fast"`, one message.
>
> **1 · Who are you?** (`main.py:89-93`) Strip the Bearer token, look the key up
> **in Postgres, on every request** — not from an in-memory cache. That's
> deliberate: an admin can disable a key and the *very next* request is blocked,
> with no restart. Unknown or disabled → **401**.
>
> **2 · Is this well-formed?** (`:95-108`) Body is a JSON object, `model` is a
> non-empty string, `messages` is a non-empty list → else **400**.
>
> **3 · May you?** (`:110-114`) Does `"fast"` exist at all → **404**. Is it on
> *this key's* allowlist → **403**. Existence is checked before permission.
>
> **4 · Can you afford it?** (`:116-121`) **One** trip to Redis answers both
> "under 60 requests/minute?" and "under the $50 monthly budget?" — atomically →
> **429** or **402**.
>
> **5 · Which model, really?** (`:123-130`) `"fast"` resolves to the chain
> `[alpha-small, beta-small]` — primary, then backup. If the client said
> `"auto"`, we classify the prompt's difficulty here and pick a tier.
>
> **6 · Have we answered this before?** (`:134-157`) Embed the conversation, ask
> Postgres for the nearest stored vector **belonging to this key**. ≥ threshold
> → return the stored answer at **$0** and stop. We never touch a provider.
>
> **7 · Call it.** (`:165-170`) POST to alpha. Timeout or "I'm down" → straight
> to beta, no retries. A 500 → retry alpha with backoff. Everything failed →
> **502**.
>
> **8 · Settle up.** (`:172-194`) Take the token counts **the provider
> reported** — never what the client claimed — multiply by the price table, bump
> the Redis spend counter, and write the log row + monthly rollup **in one
> transaction**. Respond with four `x-prism-*` headers.

**Then point at the bottom of the function** (`:196-202`):

> "One `except` wraps the whole thing. Every rejection — 401, 402, 429 — still
> writes a log row and still returns the header contract. Failures are
> observable, not silent. That's why the console can show you a 429 that
> happened three minutes ago."

### The parts worth opening on screen

If you have time to show real code, show these two files — they're short and
they carry the ideas:

**`prism/admission.py`** — 15 lines of Lua that are the heart of the system:

```lua
local now_ms = redis TIME
ZREMRANGEBYSCORE rpm_key 0 (now_ms - 60000)   -- trim to the trailing 60s
if ZCARD rpm_key >= limit then return 'rate_limited' end
ZADD rpm_key now_ms <uuid>                     -- reserve the slot
if GET spend_key >= budget then
  ZREM rpm_key <uuid>                          -- roll the slot back
  return 'budget_exceeded'
end
return 'ok'
```

**`prism/providers.py:18-23`** — the entire failover brain, two properties:

```python
transient     = status is None or status >= 500 or status == 429
skip_provider = status in (429, 503) or status is None
```

---

## 6. Live demo — 8 acts (8 min)

Order matters: **build up, then break things.** Before each command, say what
you expect — that's what makes it a demonstration rather than a log dump.

Set this up first:

```bash
export KEY=prism-sk-search-1a2b3c
export RKEY=prism-sk-research-4d5e6f
export BKEY=prism-sk-budget-demo-0j1k2l
export T="X-Admin-Token: prism-admin-demo"
export URL=http://localhost:8090
```

---

### Act 1 — A normal call, and the header contract

> "Every response tells you who served it, whether it was cached, and what it cost."

```bash
curl -si $URL/v1/chat/completions -H "Authorization: Bearer $KEY" \
  -H "Content-Type: application/json" \
  -d '{"model":"fast","messages":[{"role":"user","content":"What is a message queue?"}]}' \
  | grep -i "^x-prism"
```

**Captured output:**

```
x-prism-provider: alpha/alpha-small
x-prism-cache: miss
x-prism-fallback: false
x-prism-cost-usd: 0.00001395
```

**Say:** *"The client asked for `fast` — an alias. Prism resolved it to
`alpha-small`, and it's telling us the exact cost of that one call: about
thirteen millionths of a dollar. That number came from the provider's reported
token counts multiplied by our price table, computed in `Decimal`, never a
float."*

---

### Act 2 — Semantic cache: same question, different words

> "Now I'll ask the same thing, worded completely differently."

```bash
curl -si $URL/v1/chat/completions -H "Authorization: Bearer $KEY" \
  -H "Content-Type: application/json" \
  -d '{"model":"fast","messages":[{"role":"user","content":"Explain what a message queue is."}]}' \
  | grep -i "^x-prism"
```

**Captured output:**

```
x-prism-cache: hit
x-prism-cost-usd: 0
```

**Say:** *"Different sentence, different structure — only the words 'message
queue' overlap. A normal cache keyed on the string would miss this completely.
We embed the conversation into a 384-dimension vector and ask Postgres for the
nearest neighbour — 0.967 similar, above this key's 0.92 threshold, so it's a
hit. Zero cost, no provider
call. And the cache is scoped per key — team A can never see team B's answers.
That's a `WHERE` clause, not a hope."*

---

### Act 3 — `auto` routing: the gateway picks the model

> "Now let the gateway choose. Same alias, two very different questions."

```bash
for P in "What is the capital of France?" "Prove that the harmonic series diverges."; do
  printf '%-45s -> ' "$P"
  curl -s $URL/v1/chat/completions -H "Authorization: Bearer $RKEY" \
    -H "Content-Type: application/json" \
    -d "{\"model\":\"auto\",\"messages\":[{\"role\":\"user\",\"content\":\"$P\"}]}" \
    | python3 -c 'import json,sys; print(json.load(sys.stdin)["model"])'
done
```

**Captured output:**

```
What is the capital of France?                -> alpha-small
Prove that the harmonic series diverges.      -> alpha-large
```

**Say:** *"Cheap model for the trivia, expensive model for the proof — and
deciding that cost us zero LLM calls. It's keyword signals plus a comparison
against two reference points built from 30 hand-written example prompts. On a
20-case labelled eval it scores 20 out of 20; a naive 'is the prompt long?'
baseline gets 45%. And the router provably never sees the eval labels — only the
scoring script reads them — so that's generalization, not memorization."*

Optional, if asked to prove it:

```bash
docker compose exec gateway python -m prism.eval_routing | head -20
```

---

### Act 4 — Streaming

> "Tokens arrive one at a time, exactly like the OpenAI API."

```bash
curl -N $URL/v1/chat/completions -H "Authorization: Bearer $KEY" \
  -H "Content-Type: application/json" \
  -d '{"model":"fast","stream":true,"messages":[{"role":"user","content":"What is a Kafka consumer group?"}]}'
```

**Say:** *"Chunks pass straight through — we never buffer the whole answer
first. That creates a problem: the cost isn't known until the last chunk, but
headers go out before the first one. So rather than guess, we deliberately
**omit** the cost header on streams and meter it in a background task after the
connection closes. Meanwhile we quietly tee a copy of the tokens as they fly by,
so the finished answer still lands in the cache."*

---

### Act 5 — Rate limiting under real concurrency

> "The free-tier key allows 10 requests a minute. I'm going to fire 30 at once."

```bash
python3 scripts/load_test.py --url $URL --key prism-sk-free-7g8h9i \
  --model fast --requests 30 --concurrency 10 --rpm-limit 10
```

**Captured output:**

```
Burst finished in 0.2s
  accepted (200):      10
  rate limited (429):  20
  latency avg/p95 ms:  151 / 155

Client-side accounting totals - compare with your usage API for this key:
  accepted requests:   10
  sum of cost headers: 0.000158 USD (10 of 10 had a numeric header)

Over-admission check OK: 10 accepted <= limit 10.
```

**Say — this is the money line:** *"Exactly ten. Not eleven, not twelve. If you
check the counter and then increment it, thirty simultaneous requests all read
'nine so far' and all pass — there's a race in that gap. So both the rate check
and the budget check happen inside a single Redis Lua script. Redis runs it
start to finish with nothing interleaved. There is no gap."*

Follow with the reconciliation, which is a strong point:

```bash
curl -s -H "$T" "$URL/admin/usage?key=prism-sk-free-7g8h9i" | python3 -m json.tool
```

*"The client added up the cost headers it received. The server computed usage
independently from its own logs. They agree."*

---

### Act 6 — Budget enforcement, live

**Run the reset first** (see §2), or this act fails:

```bash
docker exec prism-redis-1 redis-cli DEL "spend:prism-sk-budget-demo-0j1k2l:$(date -u +%Y-%m)"
```

> "This key has a monthly budget of one thousandth of a cent — deliberately less
> than a single request costs. Watch it run out of money live."

```bash
for i in 1 2; do
  curl -s -o /dev/null -w "attempt $i -> HTTP %{http_code}\n" \
    $URL/v1/chat/completions -H "Authorization: Bearer $BKEY" \
    -H "Content-Type: application/json" \
    -d '{"model":"fast","messages":[{"role":"user","content":"What is a message queue and when should I use one?"}]}'
done
```

**Captured output:**

```
attempt 1 -> HTTP 200
attempt 2 -> HTTP 402
```

**Say:** *"402 Payment Required — the semantically correct status code. The
first call went through and its cost was recorded; the second was rejected
before it ever reached a provider. And note the ordering detail: if a request
passes the rate check but fails the budget check, we remove it from the
rate-limit window. A rejected request shouldn't burn a slot you paid for."*

---

### Act 7 — Failover: break a provider on stage

> "I'm going to take the primary provider down mid-demo."

```bash
curl -s -X POST http://localhost:9001/admin/config -d '{"mode":"down"}'

curl -si $URL/v1/chat/completions -H "Authorization: Bearer $KEY" \
  -H "Content-Type: application/json" \
  -d '{"model":"fast","messages":[{"role":"user","content":"failover drill"}]}' \
  | grep -i "^x-prism"

curl -s -X POST http://localhost:9001/admin/config -d '{"mode":"ok"}'   # restore
```

**Captured output:**

```
x-prism-provider: beta/beta-small
x-prism-cache: miss
x-prism-fallback: true
x-prism-cost-usd: 0.000008
```

**Say:** *"Same request, same alias, still a 200 — but it was served by beta, and
the header says `fallback: true` so we can measure how often this happens. The
client didn't notice and didn't have to. Note it also cost less: beta is the
cheaper provider, and the cost accounting follows whoever actually served it."*

> If someone re-runs the call right after the restore and it *still* says beta
> (with `fallback: false`), that's not a bug — alpha stays marked degraded for
> the cooldown window, so beta is simply the primary for the next minute. Say
> so: *"it doesn't stampede back the instant the provider twitches."*

**The judgment line:** *"And it went straight to beta — no retries. Not all
errors deserve a retry. A provider that's **down**, rate-limiting us, or timing
out gets exactly one attempt and we route around it; retrying a dead server
three times just makes the user wait thirty seconds for the same bad news. But a
plain 500 gets retried *on the same provider* with backoff, because that's
usually a blip. The failure mode determines the strategy."*

---

### Act 8 — The error contract, and the console

Quick sweep of the rejection paths:

```bash
printf 'bad key         -> '; curl -s -o /dev/null -w "%{http_code}\n" $URL/v1/chat/completions -H "Authorization: Bearer nope" -H "Content-Type: application/json" -d '{"model":"fast","messages":[{"role":"user","content":"hi"}]}'
printf 'unknown model   -> '; curl -s -o /dev/null -w "%{http_code}\n" $URL/v1/chat/completions -H "Authorization: Bearer $KEY" -H "Content-Type: application/json" -d '{"model":"gpt-9","messages":[{"role":"user","content":"hi"}]}'
printf 'not allowlisted -> '; curl -s -o /dev/null -w "%{http_code}\n" $URL/v1/chat/completions -H "Authorization: Bearer $KEY" -H "Content-Type: application/json" -d '{"model":"smart","messages":[{"role":"user","content":"hi"}]}'
printf 'empty messages  -> '; curl -s -o /dev/null -w "%{http_code}\n" $URL/v1/chat/completions -H "Authorization: Bearer $KEY" -H "Content-Type: application/json" -d '{"model":"fast","messages":[]}'
```

**Captured output:**

```
bad key         -> 401
unknown model   -> 404
not allowlisted -> 403
empty messages  -> 400
```

**Then open the console** — `http://localhost:8090/console`, token
`prism-admin-demo` — and land the close:

> "Everything I just did is on this dashboard. **Overview** — requests and spend
> for the month, cache hit rate, a 30-day chart. **Keys** — every tenant, budget
> consumption bars, and I can create a key, change a budget, or disable a key
> right here; because auth reads Postgres on every request, that takes effect on
> the very next call with no restart. **Logs** — every request including the
> rejections, filterable, and if I expand an `auto` row it shows *why* the router
> picked that tier. **Cache** — hit rate overall and per key."

If you want a live flourish: disable a key in the console, then run Act 1's curl
with it and watch it return 401.

---

## 7. Deep-dive talking points

Five decisions worth defending. Each is *"we did X, because otherwise Y."*

### ① Rate limit + budget in one Lua script

**Because otherwise:** check-then-increment has a race. 30 concurrent requests
all read "9 so far" and all pass, admitting 30 against a limit of 10. A Lua
script has no gap.

**Bonus detail:** it's a *sliding* window — a sorted set of timestamps trimmed to
the last 60 seconds, not a per-minute bucket. With buckets, 10 requests at
`11:59:59.9` and 10 more at `12:00:00.1` both pass — 20 in a fifth of a second
against a limit of 10. Also: the script takes its clock from Redis itself
(`redis.call('TIME')`), not from the gateway, so it's deterministic regardless
of which process called it.

### ② Two kinds of upstream failure

- **Down / rate-limited / timed out** → next provider immediately, zero retries.
- **500** → retry the *same* provider with backoff (200 ms, doubling, 3 attempts).
- **400** → fail now; your request is malformed and the backup will reject it too.

*"You retry flakiness. You route around outages. You don't retry your own bug."*

### ③ The cache is keyed on meaning, not text

Embed → nearest-neighbour in pgvector → above threshold is a hit. Three
guardrails, and the first is the one people worry about:

- **Scoped per key** — enforced in the query. No cross-tenant leakage.
- **The whole conversation is embedded**, not just the last message — otherwise
  two different chats that both end in "and why?" would collide.
- **Refusals are never stored** — cache one "sorry, I can't help with that" and
  you'd replay it forever.

The threshold is per-tenant (0.92 vs 0.85) because it's a genuine dial: lower =
more savings, more risk of a confidently wrong reuse.

### ④ `auto` routing with no model call

*"Deciding whether something is easy can't cost more than answering it."* So:
keyword lists first, and if those tie, the anchor-centroid margin breaks the tie.
20/20 on the eval vs a 45% length baseline, with the labels provably unseen by
the router.

### ⑤ Streaming can't know its cost up front

Headers ship before the first token; cost is known only after the last. So the
cost header is **omitted** on streams rather than guessed, and metering runs in a
background task post-close. And if a provider dies **mid-stream**, we emit one
error event and stop — we never splice a second model's tokens into an answer
the user is already reading. A visible error beats invisible corruption.

---

## 8. Q&A preparation

**"Why two databases?"**
Different jobs. Redis answers "may this through, right now?" in microseconds,
atomically. Postgres is the permanent record — logs, bills, cached vectors. On
startup we rebuild the Redis counters from Postgres, so losing Redis is
recoverable.

**"What if Redis dies?"**
Spend counters come back empty and budgets stop being enforced until the gateway
restarts, because the rebuild only runs at startup. Known and documented.

**"Could the cache leak one team's data to another?"**
No. Entries are stored and queried scoped to `(virtual_key, model_alias)`. It's
enforced in the SQL, not by convention.

**"Isn't the cache dangerous? Stale answers?"**
Yes — that's the honest limitation. There's no expiry, so "what's the latest
version of X" can serve a stale answer indefinitely. The fix is a TTL; it isn't
built.

**"How do you know the router is any good?"**
20 labelled prompts, 20/20, versus a 45% length baseline. The router never reads
the labels — only `eval_routing.py` does.

**"Why not just use LiteLLM / LangChain / an existing gateway?"**
The point was to build the mechanism, not integrate one. Every hard part here —
atomic admission, failover policy, semantic caching, streaming metering — is
exactly what those libraries hide, and hiding it was the opposite of the goal.

**"How do you know it works?"**
70 tests, unit and integration, run against real Postgres and Redis in CI. The
providers are swapped for an in-process fake driven by a script list like
`["503", "500", "ok"]`, so failover and retry are deterministic — no HTTP
mocking library. CI also rebuilds the console and fails if the committed build
output is stale.

**"How big is it?"**
~1,100 lines of Python across 13 files, plus the React console. Deliberately
small: the entire request path is one readable function.

**"What would you do to run this for real?"**
Four things in order: a vector index on the cache table (it's a linear scan
today), a cache TTL, per-admin auth instead of one shared token, and
coordination for multiple gateway instances behind a load balancer.

**"Why is the console build committed to the repo?"**
So deployment needs no Node toolchain. The risk is a stale build, which CI
guards: it runs `npm run build` and fails if `git diff prism/console/dist` is
non-empty.

---

## 9. Limitations — say these before you're asked

Volunteering these is the single strongest credibility move available. Engineers
trust people who name their own gaps and get suspicious of systems described as
flawless.

> "Four things I'd fix before this ran in production: the cache never expires; a
> streaming response can overshoot its budget by its own cost, because it's
> admitted against the budget at start; the admin token is a single shared
> secret; and it assumes one gateway process — rate limiting across several
> instances would need more work. All four are written down in the README."

Then the counterpart:

> "And the part I'd defend hardest is the admission check. It's fifteen lines of
> Lua, and it's the only place where being slightly wrong means silently letting
> a team blow through a budget."

Also honest, if it comes up: `tokens_per_minute` is in the seed data but only
`requests_per_minute` is enforced today.

---

## 10. Timing plans

### 20-minute slot (recommended)

| Time | Section |
|---|---|
| 0:00–2:00 | The problem — the six-row table (§3) |
| 2:00–5:00 | Architecture — the 8-gate diagram, Postgres/Redis split (§4) |
| 5:00–10:00 | Code — module map, then narrate `main.py` top to bottom (§5) |
| 10:00–18:00 | Live demo — all 8 acts (§6) |
| 18:00–19:00 | Limitations, volunteered (§9) |
| 19:00–20:00 | Q&A (§8) |

### 10-minute slot

Problem (1 min) → diagram (2 min) → demo acts **1, 2, 3, 5, 7** (6 min) →
limitations (1 min). Skip the code walkthrough; offer it in Q&A.

### 5-minute lightning

The one-liner pitch → the 8-gate diagram → acts **2, 5, 7** (cache, rate limit,
failover). Those three carry the whole story: cost savings, correctness under
concurrency, resilience.

---

## 11. Troubleshooting

| Symptom | Cause | Fix |
|---|---|---|
| `failed to connect to the docker API` | colima not running | `colima start` |
| First `up --build` takes minutes | baking the 90 MB embedding model into the image | one-time; later starts are seconds |
| `/health` refused | gateway container still starting | `docker compose ps`, then `docker compose logs gateway` |
| Gateway container restarting | almost always Postgres not ready yet | healthchecks handle it — wait for `up`, then check the logs |
| First cache call shows `hit` | that prompt was cached in an earlier run | run the cache-clear reset (§2) |
| Budget demo returns 402 immediately | budget already spent in an earlier run | run the Redis `DEL` reset (§2) |
| Paraphrase doesn't hit the cache | pair scores below the 0.92 threshold | use the message-queue pair (§2) |
| Rate-limit burst accepts 0 | the free-tier key's 60s window is still full from a previous burst | wait 60 seconds and re-run |
| `bind: address already in use` on 8080 | 8080 taken on this machine | `PRISM_PORT=8090 docker compose up -d`, as this whole script does |
| Changed code isn't live | the image still has the old copy | `docker compose up -d --build gateway` |
| Failure injection on 9001 changes nothing | a **leftover host** `mock_provider.py` from the old venv flow is squatting on 9001/9002, so colima's published container port loses and your `curl` is hitting the stray process | `pkill -f mock_provider.py && docker compose restart mock-alpha mock-beta` |
| Console shows "gateway unreachable" | gateway down, or wrong port | check `curl $URL/health` |
| Console login rejected | wrong token | default is `prism-admin-demo` |

### Health check before you walk on stage

```bash
docker compose ps                             # five containers, all Up
curl -s http://localhost:9001/health          # {"status": "ok", "name": "alpha"}
curl -s http://localhost:9002/health          # {"status": "ok", "name": "beta"}
curl -s http://localhost:8090/health          # {"status":"ok"}
curl -s http://localhost:9001/admin/config    # mode must be "ok", not "down"

# the two resets — always run both
docker exec prism-postgres-1 psql -U postgres -d prism \
  -tAc "DELETE FROM cache_entries WHERE virtual_key='prism-sk-search-1a2b3c';"
docker exec prism-redis-1 redis-cli DEL "spend:prism-sk-budget-demo-0j1k2l:$(date -u +%Y-%m)"
```

---

## The compressed version

If you remember nothing else, remember these six:

1. **One endpoint in front of many providers**, speaking the exact OpenAI API.
2. **Eight gates in a fixed order:** auth → validate → authorize → afford →
   route → cache → call → bill.
3. **Postgres is the truth; Redis is the turnstile.**
4. **Limits are enforced atomically**, because check-then-increment has a race
   and races cost money.
5. **The cache understands meaning**, is scoped per tenant, and never stores
   refusals.
6. **Failures are classified before they're handled** — retry a blip, route
   around an outage, fail fast on a bad request.
