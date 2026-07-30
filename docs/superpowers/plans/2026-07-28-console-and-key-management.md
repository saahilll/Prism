# Prism Console & Key Management Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Product-quality React dashboard at `/console` (observability + virtual-key management) backed by new admin CRUD endpoints, with Postgres as the tenant source of truth.

**Architecture:** FastAPI gateway unchanged in shape; tenant auth flips from an in-memory dict to a per-request Postgres lookup so UI edits apply live. New admin endpoints: key CRUD + daily usage series + valid-model list. UI is a Vite/React/TS/Tailwind SPA in `ui/`, built into `prism/console/dist/` (committed), served by the existing `/console` route + a static mount for assets. Hash-based client routing so no server-side SPA fallback is needed.

**Tech Stack:** Python 3.11 / FastAPI / asyncpg (existing), React 18+ / TypeScript strict / Vite / Tailwind v4 / react-router-dom (HashRouter) / Recharts.

**Spec:** `docs/superpowers/specs/2026-07-28-console-and-key-management-design.md`

## Global Constraints

- Python commands run via the venv: `.venv/bin/pytest -q`, `.venv/bin/python`.
- All 53 existing tests must stay green after every task; tests need `docker compose up -d` (Postgres+Redis) running.
- Node ≥ 20 required for `ui/` (`node --version` to check; if missing, stop and tell the user).
- Port 8080 may be taken on this machine (SSH tunnel) — for any manual gateway run use `--port 8081`.
- `prism/console/dist/` is COMMITTED build output — every task that touches `ui/` ends with `npm run build` and committing `dist/`.
- New admin endpoints: auth via existing `_check(request)` (`X-Admin-Token`), validation failures are `HTTPException(422, "<message shown verbatim in UI>")`.
- Virtual keys format: `prism-sk-<team>-<8 hex chars>` generated with `secrets.token_hex(4)`.
- Commit after each task with a conventional-commit message ending in `Co-Authored-By: Claude Fable 5 <noreply@anthropic.com>`.

---

### Task 1: Postgres becomes the tenant source of truth

**Files:**
- Modify: `prism/config.py` (add `Tenant.from_row`)
- Modify: `prism/db.py` (seed insert-only, add `fetch_tenant`)
- Modify: `prism/main.py:81-85` (auth reads DB)
- Modify: `prism/admin.py:58` (usage key list reads DB)
- Test: `tests/test_tenants_db.py` (new)

**Interfaces:**
- Produces: `prism.db.fetch_tenant(pool, virtual_key: str) -> Optional[Tenant]` (None when unknown); `Tenant.from_row(row) -> Tenant` (classmethod; `monthly_budget_usd` stays `Decimal`, `model_allowlist` becomes `tuple`); `seed_tenants` becomes `ON CONFLICT DO NOTHING`.
- Consumes: existing `Tenant` dataclass, `tenants` table schema in `prism/db.py`.

- [ ] **Step 1: Write failing tests**

Create `tests/test_tenants_db.py`:

```python
from tests.conftest import auth_headers, chat_body

SEARCH = "prism-sk-search-1a2b3c"


async def test_seed_does_not_clobber_edits(pool, settings):
    from prism.db import seed_tenants
    await seed_tenants(pool, settings.tenants)
    await pool.execute("UPDATE tenants SET rpm_limit=999 WHERE virtual_key=$1", SEARCH)
    await seed_tenants(pool, settings.tenants)  # restart-equivalent re-seed
    assert await pool.fetchval(
        "SELECT rpm_limit FROM tenants WHERE virtual_key=$1", SEARCH) == 999


async def test_fetch_tenant_roundtrip(pool, settings):
    from prism.db import fetch_tenant, seed_tenants
    await seed_tenants(pool, settings.tenants)
    t = await fetch_tenant(pool, SEARCH)
    assert t.team == "search" and t.model_allowlist == ("fast",) and t.status == "active"
    assert await fetch_tenant(pool, "prism-sk-nope") is None


async def test_disabled_key_rejected_without_restart(client, pool):
    await pool.execute("UPDATE tenants SET status='disabled' WHERE virtual_key=$1", SEARCH)
    r = await client.post("/v1/chat/completions", json=chat_body(), headers=auth_headers(SEARCH))
    assert r.status_code == 401


async def test_limit_change_applies_without_restart(client, pool):
    await pool.execute("UPDATE tenants SET rpm_limit=0 WHERE virtual_key=$1", SEARCH)
    r = await client.post("/v1/chat/completions", json=chat_body(), headers=auth_headers(SEARCH))
    assert r.status_code == 429
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `.venv/bin/pytest tests/test_tenants_db.py -v`
Expected: `test_seed_does_not_clobber_edits` FAILS (999 clobbered back to 60); `test_fetch_tenant_roundtrip` FAILS with ImportError (`fetch_tenant` not defined); the two client tests FAIL (auth still reads the in-memory dict, so disabled/limit changes are invisible → 200).

- [ ] **Step 3: Implement**

In `prism/config.py`, add to the `Tenant` dataclass:

```python
    @classmethod
    def from_row(cls, row) -> "Tenant":
        return cls(
            virtual_key=row["virtual_key"],
            team=row["team"],
            monthly_budget_usd=row["monthly_budget_usd"],
            rpm_limit=row["rpm_limit"],
            model_allowlist=tuple(row["model_allowlist"]),
            cache_enabled=row["cache_enabled"],
            cache_similarity_threshold=row["cache_similarity_threshold"],
            status=row["status"],
        )
```

In `prism/db.py`: change `seed_tenants`'s `ON CONFLICT (virtual_key) DO UPDATE SET ...` clause to `ON CONFLICT (virtual_key) DO NOTHING` (delete the whole `DO UPDATE SET` block), and add:

```python
async def fetch_tenant(pool, virtual_key: str):
    from prism.config import Tenant
    row = await pool.fetchrow("SELECT * FROM tenants WHERE virtual_key=$1", virtual_key)
    return Tenant.from_row(row) if row else None
```

In `prism/main.py`, import `fetch_tenant` from `prism.db` and replace

```python
            tenant = s.tenants.get(virtual_key)
```

with

```python
            tenant = await fetch_tenant(state.pool, virtual_key) if virtual_key else None
```

In `prism/admin.py` `usage()`, replace

```python
        keys = [t for t in request.app.state.settings.tenants]
```

with

```python
        keys = [r["virtual_key"] for r in await pool.fetch(
            "SELECT virtual_key FROM tenants ORDER BY virtual_key")]
```

- [ ] **Step 4: Check for other readers of `settings.tenants`**

Run: `grep -rn "\.tenants" prism/ tests/ scripts/`
Expected remaining uses: `config.py` (builds the dict from seed JSON), `main.py` lifespan (`seed_tenants(app.state.pool, s.tenants)` — correct, it's the seed input), tests that construct settings. If anything else reads `settings.tenants` for per-request behavior, switch it to `fetch_tenant`.

- [ ] **Step 5: Run full suite**

Run: `.venv/bin/pytest -q`
Expected: all pass (53 existing + 4 new).

- [ ] **Step 6: Commit**

```bash
git add prism/config.py prism/db.py prism/main.py prism/admin.py tests/test_tenants_db.py
git commit -m "feat: tenants read from Postgres per request; seed becomes insert-only"
```

---

### Task 2: Admin key CRUD + model list endpoints

**Files:**
- Modify: `prism/admin.py`
- Test: `tests/test_admin_keys.py` (new)

**Interfaces:**
- Consumes: `_check(request)`, pool at `request.app.state.pool`, settings at `request.app.state.settings`, `prism.db.current_month`.
- Produces (JSON contract the UI relies on):
  - `GET /admin/keys` → `{"keys": [KeyRow]}` ordered by `created_at`
  - `POST /admin/keys` → 201 `KeyRow`; body `{team, monthly_budget_usd?, rpm_limit?, model_allowlist?, cache_enabled?, cache_similarity_threshold?}`
  - `PATCH /admin/keys/{key}` → 200 `KeyRow` (partial update of the optional fields above + `status`)
  - `DELETE /admin/keys/{key}` → 200 `{"virtual_key": str, "status": "disabled"}`
  - `GET /admin/models` → `{"models": [str]}` (sorted valid `model_allowlist` entries)
  - `KeyRow = {virtual_key, team, monthly_budget_usd: float, rpm_limit: int, model_allowlist: [str], cache_enabled: bool, cache_similarity_threshold: float|null, status: "active"|"disabled", created_at: str, month_requests: int, month_cost_usd: float}`

- [ ] **Step 1: Write failing tests**

Create `tests/test_admin_keys.py`:

```python
from tests.conftest import auth_headers, chat_body

ADMIN = {"X-Admin-Token": "prism-admin-demo"}


async def create(client, **over):
    body = {"team": "acme", **over}
    return await client.post("/admin/keys", json=body, headers=ADMIN)


async def test_keys_require_admin_token(client):
    assert (await client.get("/admin/keys")).status_code == 401
    assert (await client.post("/admin/keys", json={"team": "x"})).status_code == 401
    assert (await client.patch("/admin/keys/k", json={})).status_code == 401
    assert (await client.delete("/admin/keys/k")).status_code == 401
    assert (await client.get("/admin/models")).status_code == 401


async def test_models_lists_aliases(client):
    r = await client.get("/admin/models", headers=ADMIN)
    assert r.status_code == 200
    assert {"fast", "smart", "auto"} <= set(r.json()["models"])


async def test_create_key_and_use_it(client):
    r = await create(client, monthly_budget_usd=25, model_allowlist=["fast", "smart"])
    assert r.status_code == 201
    row = r.json()
    assert row["virtual_key"].startswith("prism-sk-acme-") and len(row["virtual_key"]) > 18
    assert row["monthly_budget_usd"] == 25 and row["status"] == "active"
    assert row["month_requests"] == 0

    listed = (await client.get("/admin/keys", headers=ADMIN)).json()["keys"]
    assert row["virtual_key"] in [k["virtual_key"] for k in listed]

    # the new key works on the data plane immediately
    chat = await client.post("/v1/chat/completions", json=chat_body(),
                             headers=auth_headers(row["virtual_key"]))
    assert chat.status_code == 200


async def test_create_validation(client):
    assert (await create(client, team="Bad Team!")).status_code == 422
    assert (await client.post("/admin/keys", json={}, headers=ADMIN)).status_code == 422
    assert (await create(client, model_allowlist=["nope"])).status_code == 422
    assert (await create(client, cache_similarity_threshold=1.5)).status_code == 422
    assert (await create(client, monthly_budget_usd=-1)).status_code == 422
    assert (await create(client, rpm_limit=0)).status_code == 422
    assert (await create(client, bogus_field=1)).status_code == 422


async def test_cache_enabled_defaults_threshold(client):
    row = (await create(client, cache_enabled=True)).json()
    assert row["cache_enabled"] is True and row["cache_similarity_threshold"] == 0.9


async def test_patch_key(client):
    key = (await create(client)).json()["virtual_key"]
    r = await client.patch(f"/admin/keys/{key}",
                           json={"monthly_budget_usd": 99, "status": "disabled"}, headers=ADMIN)
    assert r.status_code == 200
    assert r.json()["monthly_budget_usd"] == 99 and r.json()["status"] == "disabled"
    # disabled key rejected on the data plane
    chat = await client.post("/v1/chat/completions", json=chat_body(), headers=auth_headers(key))
    assert chat.status_code == 401
    assert (await client.patch("/admin/keys/missing", json={}, headers=ADMIN)).status_code == 404
    bad = await client.patch(f"/admin/keys/{key}", json={"status": "zombie"}, headers=ADMIN)
    assert bad.status_code == 422


async def test_delete_soft_disables(client):
    key = (await create(client)).json()["virtual_key"]
    r = await client.delete(f"/admin/keys/{key}", headers=ADMIN)
    assert r.status_code == 200 and r.json()["status"] == "disabled"
    assert (await client.delete("/admin/keys/missing", headers=ADMIN)).status_code == 404
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `.venv/bin/pytest tests/test_admin_keys.py -v`
Expected: FAIL — the new routes 404/405 (except the 401 assertions on `GET /admin/keys`-style paths, which will 404 instead of 401; that's the failure signal).

- [ ] **Step 3: Implement in `prism/admin.py`**

Add imports at the top:

```python
import re
import secrets
from decimal import Decimal, InvalidOperation

from prism.db import current_month
```

Add module-level helpers (above `build_admin_router`):

```python
_TEAM_RE = re.compile(r"^[a-z0-9-]{1,32}$")
_MUTABLE = {"monthly_budget_usd", "rpm_limit", "model_allowlist",
            "cache_enabled", "cache_similarity_threshold", "status"}


def _valid_models(settings) -> set:
    return set(settings.aliases) | set(settings.pricing) | {"auto"}


def _key_row(row) -> dict:
    return {
        "virtual_key": row["virtual_key"], "team": row["team"],
        "monthly_budget_usd": float(row["monthly_budget_usd"]),
        "rpm_limit": row["rpm_limit"],
        "model_allowlist": list(row["model_allowlist"]),
        "cache_enabled": row["cache_enabled"],
        "cache_similarity_threshold": row["cache_similarity_threshold"],
        "status": row["status"], "created_at": str(row["created_at"]),
        "month_requests": row["month_requests"] if "month_requests" in row else 0,
        "month_cost_usd": float(row["month_cost_usd"]) if "month_cost_usd" in row else 0.0,
    }


def _validate_fields(body: dict, settings, *, extra_allowed=frozenset()) -> dict:
    """Validate mutable tenant fields → dict of column: value. 422 on any problem."""
    if not isinstance(body, dict):
        raise HTTPException(422, "request body must be a JSON object")
    unknown = set(body) - _MUTABLE - extra_allowed
    if unknown:
        raise HTTPException(422, f"unknown fields: {', '.join(sorted(unknown))}")
    out = {}
    if "monthly_budget_usd" in body:
        try:
            budget = Decimal(str(body["monthly_budget_usd"]))
        except (InvalidOperation, TypeError):
            raise HTTPException(422, "'monthly_budget_usd' must be a number")
        if budget < 0:
            raise HTTPException(422, "'monthly_budget_usd' must be >= 0")
        out["monthly_budget_usd"] = budget
    if "rpm_limit" in body:
        if not isinstance(body["rpm_limit"], int) or body["rpm_limit"] < 1:
            raise HTTPException(422, "'rpm_limit' must be an integer >= 1")
        out["rpm_limit"] = body["rpm_limit"]
    if "model_allowlist" in body:
        allow = body["model_allowlist"]
        valid = _valid_models(settings)
        if (not isinstance(allow, list) or not allow
                or not all(isinstance(m, str) for m in allow)):
            raise HTTPException(422, "'model_allowlist' must be a non-empty list of strings")
        bad = [m for m in allow if m not in valid]
        if bad:
            raise HTTPException(
                422, f"unknown models: {', '.join(bad)} (valid: {', '.join(sorted(valid))})")
        out["model_allowlist"] = allow
    if "cache_enabled" in body:
        if not isinstance(body["cache_enabled"], bool):
            raise HTTPException(422, "'cache_enabled' must be a boolean")
        out["cache_enabled"] = body["cache_enabled"]
    if "cache_similarity_threshold" in body:
        thr = body["cache_similarity_threshold"]
        if thr is not None and (not isinstance(thr, (int, float)) or not 0 < thr <= 1):
            raise HTTPException(422, "'cache_similarity_threshold' must be in (0, 1]")
        out["cache_similarity_threshold"] = thr
    if "status" in body:
        if body["status"] not in ("active", "disabled"):
            raise HTTPException(422, "'status' must be 'active' or 'disabled'")
        out["status"] = body["status"]
    return out
```

Add routes inside `build_admin_router()` (before the `/console` route):

```python
    _KEYS_SQL = """SELECT t.*, coalesce(u.requests, 0) AS month_requests,
                          coalesce(u.cost_usd, 0) AS month_cost_usd
                   FROM tenants t
                   LEFT JOIN usage_monthly u
                     ON u.virtual_key = t.virtual_key AND u.month = $1"""

    @router.get("/admin/models")
    async def models(request: Request):
        _check(request)
        return {"models": sorted(_valid_models(request.app.state.settings))}

    @router.get("/admin/keys")
    async def list_keys(request: Request):
        _check(request)
        rows = await request.app.state.pool.fetch(
            _KEYS_SQL + " ORDER BY t.created_at", current_month())
        return {"keys": [_key_row(r) for r in rows]}

    @router.post("/admin/keys", status_code=201)
    async def create_key(request: Request):
        _check(request)
        try:
            body = await request.json()
        except Exception:
            raise HTTPException(422, "request body must be valid JSON")
        team = body.get("team") if isinstance(body, dict) else None
        if not isinstance(team, str) or not _TEAM_RE.fullmatch(team):
            raise HTTPException(422, "'team' is required and must match [a-z0-9-]{1,32}")
        fields = _validate_fields(body, request.app.state.settings, extra_allowed={"team"})
        cache_enabled = fields.get("cache_enabled", False)
        threshold = fields.get("cache_similarity_threshold")
        if cache_enabled and threshold is None:
            threshold = 0.9
        virtual_key = f"prism-sk-{team}-{secrets.token_hex(4)}"
        row = await request.app.state.pool.fetchrow(
            """INSERT INTO tenants (virtual_key, team, monthly_budget_usd, rpm_limit,
                   model_allowlist, cache_enabled, cache_similarity_threshold, status)
               VALUES ($1,$2,$3,$4,$5,$6,$7,'active') RETURNING *""",
            virtual_key, team,
            fields.get("monthly_budget_usd", Decimal("10")),
            fields.get("rpm_limit", 60),
            fields.get("model_allowlist", ["fast"]),
            cache_enabled, threshold)
        return _key_row(row)

    async def _load_key(request: Request, key: str):
        row = await request.app.state.pool.fetchrow(
            "SELECT * FROM tenants WHERE virtual_key=$1", key)
        if row is None:
            raise HTTPException(404, f"unknown key '{key}'")
        return row

    @router.patch("/admin/keys/{key}")
    async def patch_key(request: Request, key: str):
        _check(request)
        current = await _load_key(request, key)
        try:
            body = await request.json()
        except Exception:
            raise HTTPException(422, "request body must be valid JSON")
        fields = _validate_fields(body, request.app.state.settings)
        merged = {**dict(current), **fields}
        if merged["cache_enabled"] and merged["cache_similarity_threshold"] is None:
            merged["cache_similarity_threshold"] = 0.9
        pool = request.app.state.pool
        await pool.execute(
            """UPDATE tenants SET monthly_budget_usd=$2, rpm_limit=$3, model_allowlist=$4,
                   cache_enabled=$5, cache_similarity_threshold=$6, status=$7
               WHERE virtual_key=$1""",
            key, merged["monthly_budget_usd"], merged["rpm_limit"],
            list(merged["model_allowlist"]), merged["cache_enabled"],
            merged["cache_similarity_threshold"], merged["status"])
        row = await pool.fetchrow(_KEYS_SQL + " WHERE t.virtual_key=$2", current_month(), key)
        return _key_row(row)

    @router.delete("/admin/keys/{key}")
    async def delete_key(request: Request, key: str):
        _check(request)
        await _load_key(request, key)
        await request.app.state.pool.execute(
            "UPDATE tenants SET status='disabled' WHERE virtual_key=$1", key)
        return {"virtual_key": key, "status": "disabled"}
```

- [ ] **Step 4: Run tests**

Run: `.venv/bin/pytest tests/test_admin_keys.py -v && .venv/bin/pytest -q`
Expected: all pass.

- [ ] **Step 5: Commit**

```bash
git add prism/admin.py tests/test_admin_keys.py
git commit -m "feat: admin key CRUD (create/patch/soft-delete) and valid-model list"
```

---

### Task 3: Daily usage time series + `upstream_ms` in logs

**Files:**
- Modify: `prism/admin.py` (new route; add `upstream_ms` to the logs SELECT)
- Test: `tests/test_admin_keys.py` (append)

**Interfaces:**
- Produces: `GET /admin/usage/daily?days=30&key=<optional>` → `{"days": [{"day": "YYYY-MM-DD", "requests": int, "cost_usd": float, "cache_hits": int}]}` ascending by day, only days with traffic (UI zero-fills); `days` clamped to 1..90. `GET /admin/logs` rows now include `upstream_ms`.

- [ ] **Step 1: Write failing tests**

Append to `tests/test_admin_keys.py`:

```python
async def test_usage_daily(client):
    from tests.conftest import auth_headers, chat_body
    for i in range(3):
        await client.post("/v1/chat/completions", json=chat_body(content=f"daily {i}"),
                          headers=auth_headers("prism-sk-research-4d5e6f"))
    r = await client.get("/admin/usage/daily?days=7", headers=ADMIN)
    assert r.status_code == 200
    days = r.json()["days"]
    assert len(days) == 1 and days[0]["requests"] == 3 and days[0]["cost_usd"] > 0
    filtered = await client.get("/admin/usage/daily?days=7&key=prism-sk-search-1a2b3c",
                                headers=ADMIN)
    assert filtered.json()["days"] == []
    assert (await client.get("/admin/usage/daily")).status_code == 401


async def test_logs_include_upstream_ms(client):
    from tests.conftest import auth_headers, chat_body
    await client.post("/v1/chat/completions", json=chat_body(content="upstream ms probe"),
                      headers=auth_headers("prism-sk-research-4d5e6f"))
    logs = (await client.get("/admin/logs?limit=1", headers=ADMIN)).json()["logs"]
    assert "upstream_ms" in logs[0]
```

- [ ] **Step 2: Run to verify failure**

Run: `.venv/bin/pytest tests/test_admin_keys.py::test_usage_daily tests/test_admin_keys.py::test_logs_include_upstream_ms -v`
Expected: FAIL (404 route; missing `upstream_ms` column).

- [ ] **Step 3: Implement**

In `prism/admin.py`, add the route inside `build_admin_router()`:

```python
    @router.get("/admin/usage/daily")
    async def usage_daily(request: Request, days: int = 30, key: Optional[str] = None):
        _check(request)
        days = max(1, min(days, 90))
        start = datetime.now(timezone.utc).date() - timedelta(days=days - 1)
        q = """SELECT created_at::date AS day, count(*) AS requests,
                      coalesce(sum(cost_usd), 0)::float8 AS cost_usd,
                      count(*) FILTER (WHERE status = 'cache_hit') AS cache_hits
               FROM request_logs
               WHERE status IN ('ok', 'cache_hit') AND created_at >= $1 {}
               GROUP BY 1 ORDER BY 1"""
        pool = request.app.state.pool
        if key:
            rows = await pool.fetch(q.format("AND virtual_key = $2"), start, key)
        else:
            rows = await pool.fetch(q.format(""), start)
        return {"days": [{"day": str(r["day"]), "requests": r["requests"],
                          "cost_usd": r["cost_usd"], "cache_hits": r["cache_hits"]}
                         for r in rows]}
```

In the existing `logs()` route's SQL, change `retries, latency_ms, created_at::text` to `retries, latency_ms, upstream_ms, created_at::text`.

- [ ] **Step 4: Run tests**

Run: `.venv/bin/pytest -q`
Expected: all pass.

- [ ] **Step 5: Commit**

```bash
git add prism/admin.py tests/test_admin_keys.py
git commit -m "feat: daily usage time series endpoint; expose upstream_ms in logs"
```

---

### Task 4: UI scaffold, auth, shell, build pipeline

**Files:**
- Create: `ui/` (Vite react-ts app: `vite.config.ts`, `index.html`, `src/main.tsx`, `src/App.tsx`, `src/index.css`, `src/api.ts`, `src/hooks.ts`, `src/theme.ts`, `src/components/ui.tsx`, `src/components/Layout.tsx`, `src/pages/Login.tsx`, placeholder `src/pages/{Overview,Keys,Logs,Cache}.tsx`)
- Create: `prism/console/dist/` (build output, committed)
- Delete: `prism/console/index.html`
- Modify: `prism/admin.py` (`/console` serves `dist/index.html`), `prism/main.py` (mount `/console/assets`), `.gitignore`

**Interfaces:**
- Produces (later tasks consume): `api<T>(path, init?) -> Promise<T>` + `token` + `toast(message, kind?)` + types `KeyRow, LogRow, DailyPoint, CacheStats` from `src/api.ts`; `usePoll<T>(fetcher, intervalMs, deps?) -> {data, error, loading, refresh}` from `src/hooks.ts`; primitives `Card, StatCard, Badge, Button, Input, Select, Field, SlideOver, Modal, EmptyState, ErrorBox, Skeleton, Th, Td` from `src/components/ui.tsx`.
- Consumes: `/admin/usage` (login probe), `/health`.

- [ ] **Step 1: Scaffold**

```bash
node --version   # must be >= 20; stop and report if not
cd /Users/saahil/Documents/Prism
npm create vite@latest ui -- --template react-ts
cd ui
npm install
npm install react-router-dom recharts
npm install -D tailwindcss @tailwindcss/vite
```

Delete the template's `src/App.css`, `src/assets/`, `public/vite.svg`.

- [ ] **Step 2: Config files**

`ui/vite.config.ts`:

```ts
import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";
import tailwindcss from "@tailwindcss/vite";

export default defineConfig({
  base: "/console/",
  plugins: [react(), tailwindcss()],
  build: { outDir: "../prism/console/dist", emptyOutDir: true },
  server: {
    proxy: {
      "/admin": "http://localhost:8081",
      "/health": "http://localhost:8081",
    },
  },
});
```

`ui/index.html`:

```html
<!doctype html>
<html lang="en">
  <head>
    <meta charset="UTF-8" />
    <meta name="viewport" content="width=device-width, initial-scale=1.0" />
    <link rel="icon" href="data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 100 100'%3E%3Cpolygon points='50,10 90,85 10,85' fill='%23a78bfa'/%3E%3C/svg%3E" />
    <title>Prism Console</title>
  </head>
  <body>
    <div id="root"></div>
    <script type="module" src="/src/main.tsx"></script>
  </body>
</html>
```

`ui/src/index.css`:

```css
@import "tailwindcss";
@custom-variant dark (&:where(.dark, .dark *));
```

Append to root `.gitignore`:

```
ui/node_modules/
```

- [ ] **Step 3: Core modules**

`ui/src/api.ts`:

```ts
export type KeyRow = {
  virtual_key: string; team: string; monthly_budget_usd: number; rpm_limit: number;
  model_allowlist: string[]; cache_enabled: boolean;
  cache_similarity_threshold: number | null; status: "active" | "disabled";
  created_at: string; month_requests: number; month_cost_usd: number;
};
export type LogRow = {
  request_id: string; virtual_key: string; requested_model: string | null;
  resolved_provider: string | null; resolved_model: string | null; status: string;
  prompt_tokens: number; completion_tokens: number; cost_usd: number;
  cache: string | null; fallback: boolean; route_reason: string | null;
  retries: number; latency_ms: number | null; upstream_ms: number | null; created_at: string;
};
export type DailyPoint = { day: string; requests: number; cost_usd: number; cache_hits: number };
export type CacheStats = {
  hits: number; misses: number; hit_rate: number;
  per_key: Record<string, { hits: number; misses: number }>;
};

export class UnauthorizedError extends Error {}

export const token = {
  get: () => localStorage.getItem("prism-admin-token") ?? "",
  set: (t: string) => localStorage.setItem("prism-admin-token", t),
  clear: () => localStorage.removeItem("prism-admin-token"),
};

export async function api<T>(path: string, init?: RequestInit): Promise<T> {
  const r = await fetch(path, {
    ...init,
    headers: {
      "X-Admin-Token": token.get(),
      ...(init?.body ? { "Content-Type": "application/json" } : {}),
      ...init?.headers,
    },
  });
  if (r.status === 401) {
    token.clear();
    window.dispatchEvent(new Event("prism-unauthorized"));
    throw new UnauthorizedError("invalid admin token");
  }
  if (!r.ok) {
    let msg = `HTTP ${r.status}`;
    try {
      const body = await r.json();
      msg = body.detail ?? body.error?.message ?? msg;
    } catch { /* non-JSON error body */ }
    throw new Error(msg);
  }
  return r.json() as Promise<T>;
}

export function toast(message: string, kind: "error" | "success" = "error") {
  window.dispatchEvent(new CustomEvent("prism-toast", { detail: { message, kind } }));
}
```

`ui/src/hooks.ts`:

```ts
import { useCallback, useEffect, useRef, useState } from "react";

/** Poll fetcher every intervalMs (null = fetch once). Backs off to 15s while erroring. */
export function usePoll<T>(
  fetcher: () => Promise<T>,
  intervalMs: number | null,
  deps: unknown[] = [],
) {
  const [data, setData] = useState<T | null>(null);
  const [error, setError] = useState<string | null>(null);
  const fetcherRef = useRef(fetcher);
  fetcherRef.current = fetcher;

  const load = useCallback(async () => {
    try {
      setData(await fetcherRef.current());
      setError(null);
      return true;
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
      return false;
    }
  }, []);

  useEffect(() => {
    let stopped = false;
    let timer: number | undefined;
    const tick = async () => {
      const ok = await load();
      if (stopped || intervalMs == null) return;
      timer = window.setTimeout(tick, ok ? intervalMs : Math.max(intervalMs, 15000));
    };
    setData(null);
    setError(null);
    void tick();
    return () => {
      stopped = true;
      clearTimeout(timer);
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [intervalMs, load, ...deps]);

  return { data, error, loading: data === null && error === null, refresh: load };
}
```

`ui/src/theme.ts`:

```ts
export function initTheme() {
  const saved = localStorage.getItem("prism-theme");
  document.documentElement.classList.toggle("dark", saved ? saved === "dark" : true);
}

export function toggleTheme() {
  const dark = !document.documentElement.classList.contains("dark");
  document.documentElement.classList.toggle("dark", dark);
  localStorage.setItem("prism-theme", dark ? "dark" : "light");
}
```

- [ ] **Step 4: UI primitives**

`ui/src/components/ui.tsx`:

```tsx
import { useEffect, useState, type ReactNode } from "react";

export function Card({ children, className = "" }: { children: ReactNode; className?: string }) {
  return (
    <div className={`rounded-xl border border-slate-200 bg-white p-4 shadow-sm dark:border-slate-800 dark:bg-slate-900 ${className}`}>
      {children}
    </div>
  );
}

export function StatCard({ label, value, sub }: { label: string; value: string; sub?: string }) {
  return (
    <Card>
      <div className="text-xs font-medium uppercase tracking-wide text-slate-500 dark:text-slate-400">{label}</div>
      <div className="mt-1 text-2xl font-semibold text-slate-900 dark:text-slate-50">{value}</div>
      {sub && <div className="mt-0.5 text-xs text-slate-500 dark:text-slate-400">{sub}</div>}
    </Card>
  );
}

const badgeStyles: Record<string, string> = {
  green: "bg-emerald-100 text-emerald-700 dark:bg-emerald-950 dark:text-emerald-400",
  red: "bg-red-100 text-red-700 dark:bg-red-950 dark:text-red-400",
  gray: "bg-slate-100 text-slate-600 dark:bg-slate-800 dark:text-slate-400",
  violet: "bg-violet-100 text-violet-700 dark:bg-violet-950 dark:text-violet-400",
};

export function Badge({ color, children }: { color: keyof typeof badgeStyles; children: ReactNode }) {
  return (
    <span className={`inline-flex items-center rounded-full px-2 py-0.5 text-xs font-medium ${badgeStyles[color]}`}>
      {children}
    </span>
  );
}

export function Button({
  variant = "primary", className = "", ...props
}: React.ButtonHTMLAttributes<HTMLButtonElement> & { variant?: "primary" | "ghost" | "danger" }) {
  const styles = {
    primary: "bg-violet-600 text-white hover:bg-violet-500 disabled:opacity-50",
    ghost: "border border-slate-300 text-slate-700 hover:bg-slate-100 dark:border-slate-700 dark:text-slate-300 dark:hover:bg-slate-800",
    danger: "bg-red-600 text-white hover:bg-red-500",
  }[variant];
  return (
    <button
      className={`rounded-lg px-3 py-1.5 text-sm font-medium transition-colors ${styles} ${className}`}
      {...props}
    />
  );
}

export const inputCls =
  "w-full rounded-lg border border-slate-300 bg-white px-3 py-1.5 text-sm text-slate-900 " +
  "placeholder:text-slate-400 focus:border-violet-500 focus:outline-none " +
  "dark:border-slate-700 dark:bg-slate-950 dark:text-slate-100";

export function Input(props: React.InputHTMLAttributes<HTMLInputElement>) {
  return <input className={inputCls} {...props} />;
}

export function Select(props: React.SelectHTMLAttributes<HTMLSelectElement>) {
  return <select className={inputCls} {...props} />;
}

export function Field({ label, children }: { label: string; children: ReactNode }) {
  return (
    <label className="block">
      <div className="mb-1 text-xs font-medium text-slate-600 dark:text-slate-400">{label}</div>
      {children}
    </label>
  );
}

export function SlideOver({ title, onClose, children }: {
  title: string; onClose: () => void; children: ReactNode;
}) {
  return (
    <div className="fixed inset-0 z-40">
      <div className="absolute inset-0 bg-black/40" onClick={onClose} />
      <div className="absolute inset-y-0 right-0 w-full max-w-md overflow-y-auto bg-white p-6 shadow-xl dark:bg-slate-900">
        <div className="mb-4 flex items-center justify-between">
          <h2 className="text-lg font-semibold text-slate-900 dark:text-slate-50">{title}</h2>
          <button onClick={onClose} className="text-slate-400 hover:text-slate-600 dark:hover:text-slate-200">✕</button>
        </div>
        {children}
      </div>
    </div>
  );
}

export function Modal({ title, onClose, children }: {
  title: string; onClose: () => void; children: ReactNode;
}) {
  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center p-4">
      <div className="absolute inset-0 bg-black/40" onClick={onClose} />
      <div className="relative w-full max-w-md rounded-xl bg-white p-6 shadow-xl dark:bg-slate-900">
        <h2 className="mb-3 text-lg font-semibold text-slate-900 dark:text-slate-50">{title}</h2>
        {children}
      </div>
    </div>
  );
}

export function EmptyState({ title, hint }: { title: string; hint?: string }) {
  return (
    <div className="py-12 text-center">
      <div className="text-sm font-medium text-slate-600 dark:text-slate-300">{title}</div>
      {hint && <div className="mt-1 text-xs text-slate-500 dark:text-slate-500">{hint}</div>}
    </div>
  );
}

export function ErrorBox({ message, onRetry }: { message: string; onRetry?: () => void }) {
  return (
    <div className="flex items-center justify-between rounded-lg border border-red-300 bg-red-50 px-4 py-3 text-sm text-red-700 dark:border-red-900 dark:bg-red-950 dark:text-red-400">
      <span>{message}</span>
      {onRetry && <Button variant="ghost" onClick={onRetry}>Retry</Button>}
    </div>
  );
}

export function Skeleton({ rows = 4 }: { rows?: number }) {
  return (
    <div className="animate-pulse space-y-2 py-2">
      {Array.from({ length: rows }, (_, i) => (
        <div key={i} className="h-8 rounded bg-slate-200 dark:bg-slate-800" />
      ))}
    </div>
  );
}

export function Th({ children }: { children?: ReactNode }) {
  return (
    <th className="border-b border-slate-200 px-3 py-2 text-left text-xs font-semibold uppercase tracking-wide text-slate-500 dark:border-slate-800 dark:text-slate-400">
      {children}
    </th>
  );
}

export function Td({ children, className = "" }: { children?: ReactNode; className?: string }) {
  return (
    <td className={`border-b border-slate-100 px-3 py-2 text-sm text-slate-700 dark:border-slate-800/60 dark:text-slate-300 ${className}`}>
      {children}
    </td>
  );
}

type ToastMsg = { id: number; message: string; kind: "error" | "success" };

export function Toasts() {
  const [items, setItems] = useState<ToastMsg[]>([]);
  useEffect(() => {
    let n = 0;
    const handler = (e: Event) => {
      const { message, kind } = (e as CustomEvent).detail;
      const id = ++n;
      setItems((cur) => [...cur, { id, message, kind }]);
      setTimeout(() => setItems((cur) => cur.filter((t) => t.id !== id)), 4000);
    };
    window.addEventListener("prism-toast", handler);
    return () => window.removeEventListener("prism-toast", handler);
  }, []);
  return (
    <div className="fixed bottom-4 right-4 z-50 space-y-2">
      {items.map((t) => (
        <div
          key={t.id}
          className={`rounded-lg px-4 py-2 text-sm text-white shadow-lg ${t.kind === "error" ? "bg-red-600" : "bg-emerald-600"}`}
        >
          {t.message}
        </div>
      ))}
    </div>
  );
}
```

- [ ] **Step 5: Shell, login, app entry**

`ui/src/components/Layout.tsx`:

```tsx
import { type ReactNode } from "react";
import { NavLink } from "react-router-dom";
import { api, token } from "../api";
import { usePoll } from "../hooks";
import { toggleTheme } from "../theme";
import { Badge, Toasts } from "./ui";

const nav = [
  { to: "/", label: "Overview" },
  { to: "/keys", label: "Keys" },
  { to: "/logs", label: "Logs" },
  { to: "/cache", label: "Cache" },
];

function HealthBadge() {
  const { data, error } = usePoll(() => api<{ status: string }>("/health"), 10000);
  if (error) return <Badge color="red">gateway unreachable</Badge>;
  if (!data) return <Badge color="gray">checking…</Badge>;
  return <Badge color="green">gateway healthy</Badge>;
}

export function Layout({ children }: { children: ReactNode }) {
  return (
    <div className="flex min-h-screen bg-slate-50 text-slate-900 dark:bg-slate-950 dark:text-slate-100">
      <aside className="flex w-52 shrink-0 flex-col border-r border-slate-200 bg-white px-3 py-5 dark:border-slate-800 dark:bg-slate-900">
        <div className="mb-6 flex items-center gap-2 px-2">
          <span className="text-lg text-violet-500">▲</span>
          <span className="text-lg font-bold tracking-tight">Prism</span>
        </div>
        <nav className="space-y-1">
          {nav.map((n) => (
            <NavLink
              key={n.to}
              to={n.to}
              end={n.to === "/"}
              className={({ isActive }) =>
                `block rounded-lg px-3 py-2 text-sm font-medium transition-colors ${
                  isActive
                    ? "bg-violet-100 text-violet-700 dark:bg-violet-950 dark:text-violet-300"
                    : "text-slate-600 hover:bg-slate-100 dark:text-slate-400 dark:hover:bg-slate-800"
                }`
              }
            >
              {n.label}
            </NavLink>
          ))}
        </nav>
        <div className="mt-auto space-y-2 px-2 text-xs text-slate-500">
          <button onClick={toggleTheme} className="block hover:text-slate-700 dark:hover:text-slate-300">
            ◐ theme
          </button>
          <button
            onClick={() => { token.clear(); location.reload(); }}
            className="block hover:text-slate-700 dark:hover:text-slate-300"
          >
            ⏻ disconnect
          </button>
        </div>
      </aside>
      <div className="flex-1">
        <header className="flex items-center justify-end border-b border-slate-200 bg-white px-6 py-3 dark:border-slate-800 dark:bg-slate-900">
          <HealthBadge />
        </header>
        <main className="mx-auto max-w-6xl p-6">{children}</main>
      </div>
      <Toasts />
    </div>
  );
}
```

`ui/src/pages/Login.tsx`:

```tsx
import { useState, type FormEvent } from "react";
import { api, token } from "../api";
import { Button, Card, Input } from "../components/ui";

export function Login({ onLogin }: { onLogin: () => void }) {
  const [value, setValue] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  async function submit(e: FormEvent) {
    e.preventDefault();
    setBusy(true);
    setError(null);
    token.set(value.trim());
    try {
      await api("/admin/usage");
      onLogin();
    } catch (err) {
      token.clear();
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="flex min-h-screen items-center justify-center bg-slate-50 dark:bg-slate-950">
      <Card className="w-full max-w-sm">
        <div className="mb-4 flex items-center gap-2">
          <span className="text-xl text-violet-500">▲</span>
          <span className="text-xl font-bold text-slate-900 dark:text-slate-50">Prism Console</span>
        </div>
        <form onSubmit={submit} className="space-y-3">
          <Input
            type="password"
            placeholder="Admin token"
            value={value}
            onChange={(e) => setValue(e.target.value)}
            autoFocus
          />
          {error && <div className="text-sm text-red-600 dark:text-red-400">{error}</div>}
          <Button type="submit" disabled={busy || !value.trim()} className="w-full">
            {busy ? "Connecting…" : "Connect"}
          </Button>
        </form>
        <p className="mt-3 text-xs text-slate-500">
          The token from <code>PRISM_ADMIN_TOKEN</code> (default <code>prism-admin-demo</code>).
        </p>
      </Card>
    </div>
  );
}
```

`ui/src/App.tsx`:

```tsx
import { useEffect, useState } from "react";
import { HashRouter, Route, Routes } from "react-router-dom";
import { token } from "./api";
import { Layout } from "./components/Layout";
import { Login } from "./pages/Login";
import { Overview } from "./pages/Overview";
import { Keys } from "./pages/Keys";
import { Logs } from "./pages/Logs";
import { Cache } from "./pages/Cache";

export default function App() {
  const [authed, setAuthed] = useState(() => !!token.get());
  useEffect(() => {
    const onUnauthorized = () => setAuthed(false);
    window.addEventListener("prism-unauthorized", onUnauthorized);
    return () => window.removeEventListener("prism-unauthorized", onUnauthorized);
  }, []);

  if (!authed) return <Login onLogin={() => setAuthed(true)} />;
  return (
    <HashRouter>
      <Layout>
        <Routes>
          <Route path="/" element={<Overview />} />
          <Route path="/keys" element={<Keys />} />
          <Route path="/logs" element={<Logs />} />
          <Route path="/cache" element={<Cache />} />
        </Routes>
      </Layout>
    </HashRouter>
  );
}
```

`ui/src/main.tsx`:

```tsx
import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import "./index.css";
import App from "./App";
import { initTheme } from "./theme";

initTheme();
createRoot(document.getElementById("root")!).render(
  <StrictMode>
    <App />
  </StrictMode>,
);
```

Placeholder pages so the app compiles (each replaced in Tasks 5–7). Create `ui/src/pages/Overview.tsx`, `Keys.tsx`, `Logs.tsx`, `Cache.tsx`, each shaped like:

```tsx
export function Overview() {
  return <h1 className="text-xl font-semibold">Overview</h1>;
}
```

(Adjust the exported name and heading per file: `Keys`, `Logs`, `Cache`.)

- [ ] **Step 6: Serve the built SPA**

Delete `prism/console/index.html`.

In `prism/admin.py`, replace `_CONSOLE = Path(__file__).parent / "console" / "index.html"` with:

```python
_CONSOLE = Path(__file__).parent / "console" / "dist" / "index.html"
```

In `prism/main.py`, after `app.include_router(build_admin_router())`, add:

```python
    from pathlib import Path

    from starlette.staticfiles import StaticFiles

    assets = Path(__file__).parent / "console" / "dist" / "assets"
    app.mount("/console/assets", StaticFiles(directory=str(assets), check_dir=False),
              name="console-assets")
```

- [ ] **Step 7: Build and verify**

```bash
cd ui && npm run build && cd ..
ls prism/console/dist/index.html prism/console/dist/assets/
.venv/bin/pytest -q
```

Expected: build succeeds (TS strict is the frontend gate), `dist/` populated, all tests pass — `tests/test_admin.py::test_console_served` now exercises the new `dist/index.html` (it contains "Prism" via the `<title>`).

- [ ] **Step 8: Commit (include dist)**

```bash
git add ui prism/console prism/admin.py prism/main.py .gitignore
git rm --cached prism/console/index.html 2>/dev/null; true
git commit -m "feat: React console scaffold (Vite/TS/Tailwind), login + shell, served from dist"
```

---

### Task 5: Overview page

**Files:**
- Modify: `ui/src/pages/Overview.tsx` (replace placeholder)

**Interfaces:**
- Consumes: `api`, `usePoll`, `StatCard`, `Card`, `Skeleton`, `ErrorBox` (Task 4); `GET /admin/usage/daily?days=30`, `GET /admin/keys`, `GET /admin/cache/stats`.

- [ ] **Step 1: Implement**

`ui/src/pages/Overview.tsx`:

```tsx
import {
  Bar, ComposedChart, Line, ResponsiveContainer, Tooltip, XAxis, YAxis,
} from "recharts";
import { api, type CacheStats, type DailyPoint, type KeyRow } from "../api";
import { Card, ErrorBox, Skeleton, StatCard } from "../components/ui";
import { usePoll } from "../hooks";

function fillDays(n: number, points: DailyPoint[]): DailyPoint[] {
  const byDay = new Map(points.map((p) => [p.day, p]));
  const out: DailyPoint[] = [];
  const d = new Date();
  d.setDate(d.getDate() - (n - 1));
  for (let i = 0; i < n; i++) {
    const day = d.toISOString().slice(0, 10);
    out.push(byDay.get(day) ?? { day, requests: 0, cost_usd: 0, cache_hits: 0 });
    d.setDate(d.getDate() + 1);
  }
  return out;
}

export function Overview() {
  const { data, error, loading, refresh } = usePoll(async () => {
    const [daily, keys, cache] = await Promise.all([
      api<{ days: DailyPoint[] }>("/admin/usage/daily?days=30"),
      api<{ keys: KeyRow[] }>("/admin/keys"),
      api<CacheStats>("/admin/cache/stats"),
    ]);
    return { daily: fillDays(30, daily.days), keys: keys.keys, cache };
  }, 5000);

  if (error) return <ErrorBox message={error} onRetry={refresh} />;
  if (loading || !data) return <Skeleton rows={6} />;

  const requests = data.keys.reduce((s, k) => s + k.month_requests, 0);
  const cost = data.keys.reduce((s, k) => s + k.month_cost_usd, 0);
  const active = data.keys.filter((k) => k.status === "active").length;

  return (
    <div className="space-y-6">
      <h1 className="text-xl font-semibold">Overview</h1>
      <div className="grid grid-cols-2 gap-4 lg:grid-cols-4">
        <StatCard label="Requests this month" value={requests.toLocaleString()} />
        <StatCard label="Cost this month" value={`$${cost.toFixed(4)}`} />
        <StatCard
          label="Cache hit rate"
          value={`${(data.cache.hit_rate * 100).toFixed(1)}%`}
          sub={`${data.cache.hits} hits / ${data.cache.misses} misses`}
        />
        <StatCard label="Active keys" value={String(active)} sub={`${data.keys.length} total`} />
      </div>
      <Card>
        <div className="mb-3 text-sm font-medium text-slate-600 dark:text-slate-400">
          Last 30 days — requests and cost
        </div>
        <div className="h-64">
          <ResponsiveContainer width="100%" height="100%">
            <ComposedChart data={data.daily}>
              <XAxis dataKey="day" tick={{ fontSize: 10 }} tickFormatter={(d: string) => d.slice(5)} />
              <YAxis yAxisId="req" tick={{ fontSize: 10 }} allowDecimals={false} />
              <YAxis yAxisId="usd" orientation="right" tick={{ fontSize: 10 }} />
              <Tooltip
                formatter={(value: number, name: string) =>
                  name === "cost_usd" ? [`$${value.toFixed(6)}`, "cost"] : [value, name]}
              />
              <Bar yAxisId="req" dataKey="requests" fill="#8b5cf6" radius={[3, 3, 0, 0]} />
              <Line yAxisId="usd" dataKey="cost_usd" stroke="#10b981" dot={false} strokeWidth={2} />
            </ComposedChart>
          </ResponsiveContainer>
        </div>
      </Card>
    </div>
  );
}
```

- [ ] **Step 2: Build, rebuild dist, commit**

```bash
cd ui && npm run build && cd ..
git add ui/src/pages/Overview.tsx prism/console/dist
git commit -m "feat(console): overview page with stat cards and 30-day chart"
```

---

### Task 6: Keys page (list, create, edit, disable)

**Files:**
- Modify: `ui/src/pages/Keys.tsx` (replace placeholder)

**Interfaces:**
- Consumes: `api`, `toast`, `usePoll`, primitives (Task 4); `GET/POST /admin/keys`, `PATCH/DELETE /admin/keys/{key}`, `GET /admin/models` (Task 2 contract).

- [ ] **Step 1: Implement**

`ui/src/pages/Keys.tsx`:

```tsx
import { useState, type FormEvent } from "react";
import { api, toast, type KeyRow } from "../api";
import {
  Badge, Button, Card, EmptyState, ErrorBox, Field, Input, Modal, Skeleton,
  SlideOver, Td, Th,
} from "../components/ui";
import { usePoll } from "../hooks";

function maskKey(k: string) {
  return `${k.slice(0, 9)}…${k.slice(-4)}`;
}

function copy(text: string) {
  void navigator.clipboard.writeText(text);
  toast("Copied to clipboard", "success");
}

function BudgetBar({ used, limit }: { used: number; limit: number }) {
  const pct = limit > 0 ? Math.min(100, (used / limit) * 100) : 0;
  return (
    <div>
      <div className="h-1.5 w-28 overflow-hidden rounded-full bg-slate-200 dark:bg-slate-800">
        <div
          className={`h-full ${pct >= 90 ? "bg-red-500" : "bg-violet-500"}`}
          style={{ width: `${pct}%` }}
        />
      </div>
      <div className="mt-1 text-xs text-slate-500">
        ${used.toFixed(4)} / ${limit}
      </div>
    </div>
  );
}

type FormState = {
  team: string; monthly_budget_usd: string; rpm_limit: string;
  model_allowlist: string[]; cache_enabled: boolean; cache_similarity_threshold: string;
};

function KeyForm({ initial, models, onClose, onSaved }: {
  initial: KeyRow | null;
  models: string[];
  onClose: () => void;
  onSaved: (createdKey: string | null) => void;
}) {
  const [form, setForm] = useState<FormState>({
    team: initial?.team ?? "",
    monthly_budget_usd: String(initial?.monthly_budget_usd ?? 10),
    rpm_limit: String(initial?.rpm_limit ?? 60),
    model_allowlist: initial?.model_allowlist ?? ["fast"],
    cache_enabled: initial?.cache_enabled ?? false,
    cache_similarity_threshold: String(initial?.cache_similarity_threshold ?? 0.9),
  });
  const [busy, setBusy] = useState(false);

  async function submit(e: FormEvent) {
    e.preventDefault();
    setBusy(true);
    const payload = {
      monthly_budget_usd: Number(form.monthly_budget_usd),
      rpm_limit: Number(form.rpm_limit),
      model_allowlist: form.model_allowlist,
      cache_enabled: form.cache_enabled,
      cache_similarity_threshold: form.cache_enabled
        ? Number(form.cache_similarity_threshold)
        : null,
    };
    try {
      if (initial) {
        await api<KeyRow>(`/admin/keys/${initial.virtual_key}`, {
          method: "PATCH", body: JSON.stringify(payload),
        });
        toast("Key updated", "success");
        onSaved(null);
      } else {
        const row = await api<KeyRow>("/admin/keys", {
          method: "POST", body: JSON.stringify({ team: form.team, ...payload }),
        });
        onSaved(row.virtual_key);
      }
    } catch (err) {
      toast(err instanceof Error ? err.message : String(err));
    } finally {
      setBusy(false);
    }
  }

  return (
    <SlideOver title={initial ? `Edit ${initial.team}` : "Create key"} onClose={onClose}>
      <form onSubmit={submit} className="space-y-4">
        {!initial && (
          <Field label="Team (a–z, 0–9, dashes)">
            <Input
              value={form.team}
              onChange={(e) => setForm({ ...form, team: e.target.value })}
              placeholder="acme"
              required
            />
          </Field>
        )}
        <Field label="Monthly budget (USD)">
          <Input
            type="number" min="0" step="any" value={form.monthly_budget_usd}
            onChange={(e) => setForm({ ...form, monthly_budget_usd: e.target.value })}
          />
        </Field>
        <Field label="Requests per minute">
          <Input
            type="number" min="1" value={form.rpm_limit}
            onChange={(e) => setForm({ ...form, rpm_limit: e.target.value })}
          />
        </Field>
        <Field label="Model allowlist">
          <div className="flex flex-wrap gap-3">
            {models.map((m) => (
              <label key={m} className="flex items-center gap-1.5 text-sm">
                <input
                  type="checkbox"
                  checked={form.model_allowlist.includes(m)}
                  onChange={(e) =>
                    setForm({
                      ...form,
                      model_allowlist: e.target.checked
                        ? [...form.model_allowlist, m]
                        : form.model_allowlist.filter((x) => x !== m),
                    })
                  }
                />
                {m}
              </label>
            ))}
          </div>
        </Field>
        <Field label="Semantic cache">
          <label className="flex items-center gap-1.5 text-sm">
            <input
              type="checkbox"
              checked={form.cache_enabled}
              onChange={(e) => setForm({ ...form, cache_enabled: e.target.checked })}
            />
            enabled
          </label>
        </Field>
        {form.cache_enabled && (
          <Field label="Similarity threshold (0–1]">
            <Input
              type="number" min="0.01" max="1" step="0.01"
              value={form.cache_similarity_threshold}
              onChange={(e) => setForm({ ...form, cache_similarity_threshold: e.target.value })}
            />
          </Field>
        )}
        <div className="flex gap-2 pt-2">
          <Button type="submit" disabled={busy || form.model_allowlist.length === 0}>
            {busy ? "Saving…" : initial ? "Save changes" : "Create key"}
          </Button>
          <Button type="button" variant="ghost" onClick={onClose}>Cancel</Button>
        </div>
      </form>
    </SlideOver>
  );
}

export function Keys() {
  const [editing, setEditing] = useState<KeyRow | null>(null);
  const [creating, setCreating] = useState(false);
  const [createdKey, setCreatedKey] = useState<string | null>(null);

  const { data, error, loading, refresh } = usePoll(async () => {
    const [keys, models] = await Promise.all([
      api<{ keys: KeyRow[] }>("/admin/keys"),
      api<{ models: string[] }>("/admin/models"),
    ]);
    return { keys: keys.keys, models: models.models };
  }, 15000);

  async function toggleStatus(k: KeyRow) {
    const next = k.status === "active" ? "disabled" : "active";
    if (next === "disabled" && !confirm(`Disable ${k.team}'s key? Requests will get 401.`)) return;
    try {
      await api(`/admin/keys/${k.virtual_key}`, {
        method: "PATCH", body: JSON.stringify({ status: next }),
      });
      toast(`Key ${next}`, "success");
      void refresh();
    } catch (err) {
      toast(err instanceof Error ? err.message : String(err));
    }
  }

  if (error) return <ErrorBox message={error} onRetry={() => void refresh()} />;

  return (
    <div className="space-y-4">
      <div className="flex items-center justify-between">
        <h1 className="text-xl font-semibold">Virtual keys</h1>
        <Button onClick={() => setCreating(true)}>+ Create key</Button>
      </div>
      <Card className="overflow-x-auto p-0">
        {loading || !data ? (
          <Skeleton rows={5} />
        ) : data.keys.length === 0 ? (
          <EmptyState title="No keys yet" hint="Create one to get started." />
        ) : (
          <table className="w-full">
            <thead>
              <tr>
                <Th>Team</Th><Th>Key</Th><Th>Status</Th><Th>Budget</Th>
                <Th>RPM</Th><Th>Models</Th><Th>Cache</Th><Th></Th>
              </tr>
            </thead>
            <tbody>
              {data.keys.map((k) => (
                <tr key={k.virtual_key} className="hover:bg-slate-50 dark:hover:bg-slate-800/40">
                  <Td className="font-medium">{k.team}</Td>
                  <Td>
                    <span className="font-mono text-xs">{maskKey(k.virtual_key)}</span>{" "}
                    <button
                      onClick={() => copy(k.virtual_key)}
                      className="text-xs text-violet-500 hover:underline"
                    >
                      copy
                    </button>
                  </Td>
                  <Td>
                    <Badge color={k.status === "active" ? "green" : "gray"}>{k.status}</Badge>
                  </Td>
                  <Td><BudgetBar used={k.month_cost_usd} limit={k.monthly_budget_usd} /></Td>
                  <Td>{k.rpm_limit}</Td>
                  <Td>
                    <div className="flex flex-wrap gap-1">
                      {k.model_allowlist.map((m) => (
                        <Badge key={m} color="violet">{m}</Badge>
                      ))}
                    </div>
                  </Td>
                  <Td>
                    {k.cache_enabled
                      ? <Badge color="green">on · {k.cache_similarity_threshold}</Badge>
                      : <Badge color="gray">off</Badge>}
                  </Td>
                  <Td>
                    <div className="flex gap-2 text-xs">
                      <button className="text-violet-500 hover:underline" onClick={() => setEditing(k)}>
                        edit
                      </button>
                      <button className="text-slate-500 hover:underline" onClick={() => void toggleStatus(k)}>
                        {k.status === "active" ? "disable" : "enable"}
                      </button>
                    </div>
                  </Td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </Card>

      {(creating || editing) && data && (
        <KeyForm
          initial={editing}
          models={data.models}
          onClose={() => { setCreating(false); setEditing(null); }}
          onSaved={(newKey) => {
            setCreating(false);
            setEditing(null);
            setCreatedKey(newKey);
            void refresh();
          }}
        />
      )}

      {createdKey && (
        <Modal title="Key created" onClose={() => setCreatedKey(null)}>
          <p className="mb-2 text-sm text-slate-600 dark:text-slate-400">
            Store this key now — it's shown in full here and masked everywhere else.
          </p>
          <div className="flex items-center gap-2 rounded-lg bg-slate-100 p-3 font-mono text-sm dark:bg-slate-950">
            <span className="break-all">{createdKey}</span>
          </div>
          <div className="mt-4 flex gap-2">
            <Button onClick={() => copy(createdKey)}>Copy</Button>
            <Button variant="ghost" onClick={() => setCreatedKey(null)}>Done</Button>
          </div>
        </Modal>
      )}
    </div>
  );
}
```

- [ ] **Step 2: Build, rebuild dist, commit**

```bash
cd ui && npm run build && cd ..
git add ui/src/pages/Keys.tsx prism/console/dist
git commit -m "feat(console): keys page with create/edit/disable and one-time key reveal"
```

---

### Task 7: Logs and Cache pages

**Files:**
- Modify: `ui/src/pages/Logs.tsx`, `ui/src/pages/Cache.tsx` (replace placeholders)

**Interfaces:**
- Consumes: `api`, `usePoll`, primitives (Task 4); `GET /admin/logs?key=&limit=` (rows include `upstream_ms` after Task 3), `GET /admin/cache/stats`, `GET /admin/keys` (for the key filter dropdown).

- [ ] **Step 1: Implement Logs**

`ui/src/pages/Logs.tsx`:

```tsx
import { Fragment, useState } from "react";
import { api, type KeyRow, type LogRow } from "../api";
import {
  Badge, Card, EmptyState, ErrorBox, Select, Skeleton, Td, Th,
} from "../components/ui";
import { usePoll } from "../hooks";

const OK_STATUSES = new Set(["ok", "cache_hit"]);

export function Logs() {
  const [keyFilter, setKeyFilter] = useState("");
  const [statusFilter, setStatusFilter] = useState("");
  const [limit, setLimit] = useState(50);
  const [auto, setAuto] = useState(true);
  const [expanded, setExpanded] = useState<string | null>(null);

  const { data, error, loading, refresh } = usePoll(async () => {
    const qs = new URLSearchParams({ limit: String(limit) });
    if (keyFilter) qs.set("key", keyFilter);
    const [logs, keys] = await Promise.all([
      api<{ logs: LogRow[] }>(`/admin/logs?${qs}`),
      api<{ keys: KeyRow[] }>("/admin/keys"),
    ]);
    return { logs: logs.logs, keys: keys.keys };
  }, auto ? 5000 : null, [keyFilter, limit]);

  if (error) return <ErrorBox message={error} onRetry={() => void refresh()} />;

  const rows = (data?.logs ?? []).filter(
    (l) => !statusFilter || l.status === statusFilter,
  );
  const statuses = [...new Set((data?.logs ?? []).map((l) => l.status))].sort();

  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <h1 className="text-xl font-semibold">Request logs</h1>
        <div className="flex flex-wrap items-center gap-2">
          <Select value={keyFilter} onChange={(e) => setKeyFilter(e.target.value)}>
            <option value="">all keys</option>
            {(data?.keys ?? []).map((k) => (
              <option key={k.virtual_key} value={k.virtual_key}>{k.team}</option>
            ))}
          </Select>
          <Select value={statusFilter} onChange={(e) => setStatusFilter(e.target.value)}>
            <option value="">all statuses</option>
            {statuses.map((s) => <option key={s} value={s}>{s}</option>)}
          </Select>
          <Select value={limit} onChange={(e) => setLimit(Number(e.target.value))}>
            {[25, 50, 100, 200].map((n) => <option key={n} value={n}>last {n}</option>)}
          </Select>
          <label className="flex items-center gap-1.5 text-sm text-slate-600 dark:text-slate-400">
            <input type="checkbox" checked={auto} onChange={(e) => setAuto(e.target.checked)} />
            auto-refresh
          </label>
        </div>
      </div>
      <Card className="overflow-x-auto p-0">
        {loading || !data ? (
          <Skeleton rows={8} />
        ) : rows.length === 0 ? (
          <EmptyState
            title="No requests yet"
            hint="Send one through the gateway — see the quickstart curl in the README."
          />
        ) : (
          <table className="w-full">
            <thead>
              <tr>
                <Th>Time</Th><Th>Key</Th><Th>Model</Th><Th>Provider</Th><Th>Status</Th>
                <Th>Cache</Th><Th>Cost</Th><Th>ms</Th>
              </tr>
            </thead>
            <tbody>
              {rows.map((l) => (
                <Fragment key={l.request_id}>
                  <tr
                    className="cursor-pointer hover:bg-slate-50 dark:hover:bg-slate-800/40"
                    onClick={() => setExpanded(expanded === l.request_id ? null : l.request_id)}
                  >
                    <Td className="whitespace-nowrap font-mono text-xs">
                      {l.created_at.slice(0, 19).replace("T", " ")}
                    </Td>
                    <Td className="font-mono text-xs">{l.virtual_key.slice(9, 20)}…</Td>
                    <Td>{l.requested_model ?? "—"}</Td>
                    <Td>
                      {l.resolved_provider ?? "—"}
                      {l.fallback && <Badge color="violet">fallback</Badge>}
                    </Td>
                    <Td>
                      <Badge color={OK_STATUSES.has(l.status) ? "green" : "red"}>{l.status}</Badge>
                    </Td>
                    <Td>{l.cache ?? "—"}</Td>
                    <Td className="font-mono text-xs">${l.cost_usd.toFixed(8)}</Td>
                    <Td>{l.latency_ms ?? "—"}</Td>
                  </tr>
                  {expanded === l.request_id && (
                    <tr>
                      <Td className="bg-slate-50 dark:bg-slate-950/60" colSpan={8}>
                        <pre className="overflow-x-auto p-2 text-xs">
                          {JSON.stringify(l, null, 2)}
                        </pre>
                      </Td>
                    </tr>
                  )}
                </Fragment>
              ))}
            </tbody>
          </table>
        )}
      </Card>
    </div>
  );
}
```

Note: `Td` must accept `colSpan` — extend it in `ui/src/components/ui.tsx`:

```tsx
export function Td({ children, className = "", colSpan }: {
  children?: ReactNode; className?: string; colSpan?: number;
}) {
  return (
    <td colSpan={colSpan} className={`border-b border-slate-100 px-3 py-2 text-sm text-slate-700 dark:border-slate-800/60 dark:text-slate-300 ${className}`}>
      {children}
    </td>
  );
}
```

- [ ] **Step 2: Implement Cache**

`ui/src/pages/Cache.tsx`:

```tsx
import { api, type CacheStats } from "../api";
import { Card, EmptyState, ErrorBox, Skeleton, StatCard, Td, Th } from "../components/ui";
import { usePoll } from "../hooks";

export function Cache() {
  const { data, error, loading, refresh } = usePoll(
    () => api<CacheStats>("/admin/cache/stats"), 10000);

  if (error) return <ErrorBox message={error} onRetry={() => void refresh()} />;
  if (loading || !data) return <Skeleton rows={4} />;

  const perKey = Object.entries(data.per_key);
  return (
    <div className="space-y-4">
      <h1 className="text-xl font-semibold">Semantic cache</h1>
      <div className="grid grid-cols-3 gap-4">
        <StatCard label="Hits" value={data.hits.toLocaleString()} />
        <StatCard label="Misses" value={data.misses.toLocaleString()} />
        <StatCard label="Hit rate" value={`${(data.hit_rate * 100).toFixed(1)}%`} />
      </div>
      <Card className="p-0">
        {perKey.length === 0 ? (
          <EmptyState title="No cache activity yet" hint="Only cache-enabled keys appear here." />
        ) : (
          <table className="w-full">
            <thead>
              <tr><Th>Key</Th><Th>Hits</Th><Th>Misses</Th><Th>Hit rate</Th></tr>
            </thead>
            <tbody>
              {perKey.map(([key, s]) => (
                <tr key={key}>
                  <Td className="font-mono text-xs">{key}</Td>
                  <Td>{s.hits}</Td>
                  <Td>{s.misses}</Td>
                  <Td>{s.hits + s.misses > 0
                    ? `${((s.hits / (s.hits + s.misses)) * 100).toFixed(1)}%` : "—"}</Td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </Card>
    </div>
  );
}
```

- [ ] **Step 3: Build, run full suite, commit**

```bash
cd ui && npm run build && cd ..
.venv/bin/pytest -q
git add ui/src prism/console/dist
git commit -m "feat(console): logs page with filters and expansion; cache stats page"
```

---

### Task 8: CI, docs, and backend review pass

**Files:**
- Create: `.github/workflows/ci.yml`
- Modify: `README.md`, `docs/verification-report.md` (only if commands changed)

**Interfaces:**
- Consumes: everything above; no new interfaces.

- [ ] **Step 1: CI workflow**

`.github/workflows/ci.yml`:

```yaml
name: ci
on: [push, pull_request]
jobs:
  backend:
    runs-on: ubuntu-latest
    services:
      postgres:
        image: pgvector/pgvector:pg16
        env:
          POSTGRES_PASSWORD: prism
          POSTGRES_DB: prism
        ports: ["5432:5432"]
        options: >-
          --health-cmd "pg_isready -U postgres"
          --health-interval 5s --health-timeout 5s --health-retries 10
      redis:
        image: redis:7
        ports: ["6379:6379"]
    steps:
      - uses: actions/checkout@v4
      - uses: actions/setup-python@v5
        with:
          python-version: "3.11"
      - run: pip install -r requirements.txt
      - run: pytest -q
  console:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v4
      - uses: actions/setup-node@v4
        with:
          node-version: 20
      - run: npm ci
        working-directory: ui
      - run: npm run build
        working-directory: ui
      - name: dist must be committed and current
        run: git diff --exit-code prism/console/dist
```

If `requirements.txt` lacks test-only deps (`pytest`, `pytest-asyncio`, `asgi-lifespan`, `httpx`), add them to it — check with `grep -iE "pytest|asgi-lifespan" requirements.txt` first.

- [ ] **Step 2: Backend review pass (checklist, fix inline)**

Work through each; fix small issues directly, note anything larger in README Known Limitations:

1. `grep -rn "print(" prism/` — no stray debug prints in the gateway package.
2. `grep -rn "admin_token\|api_key" prism/ | grep -v "def \|settings\|headers"` — confirm neither the admin token nor provider API keys are ever logged or echoed in responses.
3. Confirm every new admin route calls `_check(request)` first: `grep -n "_check" prism/admin.py` and match against route count.
4. Confirm `PATCH`/`POST` reject non-dict JSON bodies (covered by `_validate_fields`'s isinstance check — verify with a quick curl or test if unsure).
5. `docker compose config` still valid; `pgvector` image version in compose matches CI.
6. Run the four-key demo flow from the README against a locally running gateway (`--port 8081`) once, end to end, including the console in a browser: login, all four pages render, create + disable a key.

- [ ] **Step 3: README updates**

- Replace the "Console is intentionally unpolished" known-limitation bullet with a "Console" section: React/Vite/TS/Tailwind in `ui/`, built into `prism/console/dist` (committed), `cd ui && npm run dev` for development (proxy expects the gateway on `localhost:8081`), `npm run build` before committing UI changes.
- Document the new admin endpoints in the Admin plane table (`/admin/keys` CRUD, `/admin/models`, `/admin/usage/daily`).
- Document the tenant source-of-truth change: seed file bootstraps missing keys only; edits live in Postgres via the console/API.
- Add a "Managing keys" subsection with two curl examples (create + disable).
- Update Known Limitations: remove the console bullet; keep the rest.

- [ ] **Step 4: Full suite + build, commit**

```bash
.venv/bin/pytest -q
cd ui && npm run build && cd .. && git diff --exit-code prism/console/dist
git add .github README.md docs
git commit -m "chore: CI (pytest + console build staleness), README for console and key API"
```

---

## Self-review notes

- Spec coverage: tenant source of truth (Task 1), CRUD + models (Task 2), daily series + upstream_ms (Task 3), scaffold/auth/shell/serving/committed dist (Task 4), Overview (5), Keys (6), Logs+Cache (7), CI + docs + review pass (8). Login-on-401, toasts, polling backoff, empty/loading/error states all live in Task 4's `api.ts`/`hooks.ts`/`ui.tsx` and are consumed by 5–7.
- `window.confirm` for disable and hardcoded 15s error backoff are deliberate ponytail simplifications; upgrade to a styled confirm dialog if a design pass ever happens.
- Deep links use hash routes (`/console#/keys`) — no server-side SPA fallback needed; switch to BrowserRouter + catch-all route if real URLs ever matter.
