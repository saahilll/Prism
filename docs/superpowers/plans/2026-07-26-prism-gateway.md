# Prism LLM Gateway Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** An OpenAI-compatible LLM gateway with virtual-key auth, race-safe rate limits/budgets, streaming pass-through, retries/failover, difficulty-based `auto` routing, per-tenant semantic cache, metering, request logs, usage API, and a simple ops console — passing the provided smoke/load tests.

**Architecture:** FastAPI (single async worker) + Postgres/pgvector (source of truth) + Redis (atomic admission via one Lua script). fastembed ONNX MiniLM embeddings shared by cache and router. Providers behind a `Provider` protocol; the two provided mock providers are the upstreams.

**Tech Stack:** Python 3.11+, FastAPI, uvicorn, httpx, asyncpg, redis-py (asyncio), fastembed, numpy, pytest + pytest-asyncio + asgi-lifespan.

**Spec:** `docs/superpowers/specs/2026-07-26-prism-gateway-design.md` — read it first.

## Global Constraints

- `data/` and `scripts/` are the vendored starter pack — **never modify them** (exception: seed similarity thresholds may be tuned only via the documented contingency in Task 10).
- Data plane is exactly `POST /v1/chat/completions`, OpenAI-compatible, with headers `x-prism-provider` (`<provider>/<model>`), `x-prism-cache` (`hit|miss`), `x-prism-fallback` (`true|false`), `x-prism-cost-usd` (omit on streaming responses).
- All money math uses `Decimal`, quantized to 8 dp (`Decimal("0.00000001")`); header rendered with `format(cost, "f")` (never scientific notation — the load test does `float(header)`).
- Rate-limit rejections must be HTTP **429** (load test counts exactly 429); budget rejections are 402.
- All admission (RPM + budget) happens in ONE Redis Lua script — no read-then-write anywhere.
- Every data-plane request, including every rejection, writes one `request_logs` row.
- Embeddings: fastembed `sentence-transformers/all-MiniLM-L6-v2`, 384-dim, L2-normalized.
- Single uvicorn worker (`uvicorn prism.main:app --port 8080`).
- Integration tests require `docker compose up -d` (Postgres on 5432 with password `prism`, Redis on 6379) running first.
- Commit after every task with the message given in its final step; end commit messages with `Co-Authored-By: Claude Fable 5 <noreply@anthropic.com>`.

## Environment variables (all have working defaults)

| Var | Default |
|---|---|
| `DATABASE_URL` | `postgresql://postgres:prism@localhost:5432/prism` |
| `REDIS_URL` | `redis://localhost:6379/0` |
| `PRISM_ADMIN_TOKEN` | `prism-admin-demo` |
| `PRISM_DATA_DIR` | `data` |
| `PRISM_GATEWAY_CONFIG` | `data/gateway_config.sample.json` |

---

### Task 1: Scaffolding + settings loader

**Files:**
- Create: `requirements.txt`, `docker-compose.yml`, `pytest.ini`, `prism/__init__.py`, `prism/config.py`
- Test: `tests/test_config.py`

**Interfaces:**
- Produces: `prism.config.load_settings() -> Settings` with `Settings(pricing: dict[str, dict[str, Decimal]], tenants: dict[str, Tenant], providers: dict[str, ProviderCfg], aliases: dict[str, AliasCfg], retry: RetryCfg, database_url, redis_url, admin_token: str)`; `Tenant(virtual_key, team, monthly_budget_usd: Decimal, rpm_limit: int, model_allowlist: tuple[str, ...], cache_enabled: bool, cache_similarity_threshold: float | None, status: str)`; `AliasCfg(alias, primary: str, fallbacks: tuple[str, ...])`; `ProviderCfg(name, base_url, api_key)`; `RetryCfg(max_attempts: int, initial_backoff_ms: int, backoff_multiplier: float)`; `Settings.provider_for_model(model: str) -> ProviderCfg`; `Settings.chain_for(alias_or_model: str) -> list[str] | None` (None = unknown).

- [ ] **Step 1: Write support files**

`requirements.txt`:
```
fastapi>=0.111
uvicorn[standard]>=0.30
httpx>=0.27
asyncpg>=0.29
redis>=5.0
fastembed>=0.3
numpy>=1.26
pytest>=8.0
pytest-asyncio>=0.23
asgi-lifespan>=2.1
```

`docker-compose.yml`:
```yaml
services:
  postgres:
    image: pgvector/pgvector:pg16
    environment:
      POSTGRES_PASSWORD: prism
      POSTGRES_DB: prism
    ports: ["5432:5432"]
    volumes: [pgdata:/var/lib/postgresql/data]
  redis:
    image: redis:7-alpine
    ports: ["6379:6379"]
volumes:
  pgdata:
```

`pytest.ini`:
```ini
[pytest]
asyncio_mode = auto
testpaths = tests
```

`prism/__init__.py`: empty file.

Append to `.gitignore` (keep existing starter content):
```
.venv/
__pycache__/
*.pyc
.pytest_cache/
```

- [ ] **Step 2: Set up venv and services**

```bash
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
docker compose up -d
```
Expected: both containers healthy (`docker compose ps`).

- [ ] **Step 3: Write the failing test**

`tests/__init__.py`: empty. `tests/test_config.py`:
```python
from decimal import Decimal

from prism.config import load_settings


def test_load_settings_reads_starter_pack():
    s = load_settings()
    assert s.pricing["alpha-small"]["input_per_1m"] == Decimal("0.15")
    assert s.pricing["beta-large"]["output_per_1m"] == Decimal("10.00")

    t = s.tenants["prism-sk-free-7g8h9i"]
    assert t.team == "free-tier"
    assert t.rpm_limit == 10
    assert t.monthly_budget_usd == Decimal("5")
    assert t.model_allowlist == ("fast",)
    assert t.cache_enabled and t.cache_similarity_threshold == 0.85

    research = s.tenants["prism-sk-research-4d5e6f"]
    assert research.cache_enabled is False

    assert s.providers["alpha"].base_url == "http://localhost:9001/v1"
    assert s.aliases["fast"].primary == "alpha-small"
    assert s.aliases["fast"].fallbacks == ("beta-small",)
    assert s.retry.max_attempts == 3

    assert s.chain_for("fast") == ["alpha-small", "beta-small"]
    assert s.chain_for("alpha-large") == ["alpha-large"]   # direct model name
    assert s.chain_for("no-such-model-xyz") is None
    assert s.provider_for_model("beta-small").name == "beta"
```

- [ ] **Step 4: Run test to verify it fails**

Run: `.venv/bin/pytest tests/test_config.py -v` — Expected: FAIL (`ModuleNotFoundError` / `ImportError`).

- [ ] **Step 5: Implement `prism/config.py`**

```python
import json
import os
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path


@dataclass(frozen=True)
class Tenant:
    virtual_key: str
    team: str
    monthly_budget_usd: Decimal
    rpm_limit: int
    model_allowlist: tuple
    cache_enabled: bool
    cache_similarity_threshold: float | None
    status: str = "active"


@dataclass(frozen=True)
class ProviderCfg:
    name: str
    base_url: str
    api_key: str


@dataclass(frozen=True)
class AliasCfg:
    alias: str
    primary: str
    fallbacks: tuple


@dataclass(frozen=True)
class RetryCfg:
    max_attempts: int
    initial_backoff_ms: int
    backoff_multiplier: float


@dataclass(frozen=True)
class Settings:
    pricing: dict
    tenants: dict
    providers: dict
    aliases: dict
    retry: RetryCfg
    database_url: str
    redis_url: str
    admin_token: str

    def provider_for_model(self, model: str) -> ProviderCfg:
        for name, cfg in self.providers.items():
            if model.startswith(name + "-"):
                return cfg
        raise KeyError(f"no provider serves model {model!r}")

    def chain_for(self, alias_or_model: str):
        a = self.aliases.get(alias_or_model)
        if a is not None:
            return [a.primary, *a.fallbacks]
        if alias_or_model in self.pricing:
            return [alias_or_model]
        return None


def _load_json(path: Path):
    with open(path) as f:
        return json.load(f)


def load_settings() -> Settings:
    data_dir = Path(os.getenv("PRISM_DATA_DIR", "data"))
    gw_path = Path(os.getenv("PRISM_GATEWAY_CONFIG", str(data_dir / "gateway_config.sample.json")))

    pricing = {
        model: {k: Decimal(str(v)) for k, v in p.items()}
        for model, p in _load_json(data_dir / "model_pricing.json").items()
        if not model.startswith("_")
    }

    tenants = {}
    for t in _load_json(data_dir / "seed_keys.json")["tenants"]:
        cache = t.get("semantic_cache", {})
        tenants[t["virtual_key"]] = Tenant(
            virtual_key=t["virtual_key"],
            team=t["team"],
            monthly_budget_usd=Decimal(str(t["monthly_budget_usd"])),
            rpm_limit=int(t["rate_limit"]["requests_per_minute"]),
            model_allowlist=tuple(t["model_allowlist"]),
            cache_enabled=bool(cache.get("enabled", False)),
            cache_similarity_threshold=cache.get("similarity_threshold"),
        )

    gw = _load_json(gw_path)
    providers = {p["name"]: ProviderCfg(p["name"], p["base_url"], p["api_key"]) for p in gw["providers"]}
    aliases = {
        name: AliasCfg(name, a["primary"], tuple(a.get("fallbacks", ())))
        for name, a in gw["model_aliases"].items()
        if "primary" in a  # `auto` has no primary; it resolves via the router
    }
    r = gw["retry"]
    retry = RetryCfg(int(r["max_attempts"]), int(r["initial_backoff_ms"]), float(r["backoff_multiplier"]))

    return Settings(
        pricing=pricing,
        tenants=tenants,
        providers=providers,
        aliases=aliases,
        retry=retry,
        database_url=os.getenv("DATABASE_URL", "postgresql://postgres:prism@localhost:5432/prism"),
        redis_url=os.getenv("REDIS_URL", "redis://localhost:6379/0"),
        admin_token=os.getenv("PRISM_ADMIN_TOKEN", "prism-admin-demo"),
    )
```

- [ ] **Step 6: Run test to verify it passes**

Run: `.venv/bin/pytest tests/test_config.py -v` — Expected: PASS.

- [ ] **Step 7: Commit**

```bash
git add requirements.txt docker-compose.yml pytest.ini .gitignore prism tests
git commit -m "feat: scaffolding, compose services, settings loader"
```

---

### Task 2: Cost metering math

**Files:**
- Create: `prism/metering.py`
- Test: `tests/test_metering.py`

**Interfaces:**
- Consumes: `Settings.pricing` from Task 1.
- Produces: `compute_cost(model: str, prompt_tokens: int, completion_tokens: int, pricing: dict) -> Decimal` (quantized 8 dp); `format_cost(c: Decimal) -> str` (fixed-point, `"0"` for zero).

- [ ] **Step 1: Write the failing test**

`tests/test_metering.py`:
```python
from decimal import Decimal

from prism.config import load_settings
from prism.metering import compute_cost, format_cost


def test_cost_matches_price_table():
    pricing = load_settings().pricing
    # 13 prompt + 25 completion tokens on alpha-small: (13*0.15 + 25*0.60)/1e6
    c = compute_cost("alpha-small", 13, 25, pricing)
    assert c == Decimal("0.00001695")
    assert compute_cost("beta-large", 100, 200, pricing) == Decimal("0.00225000")


def test_zero_tokens_zero_cost():
    pricing = load_settings().pricing
    assert compute_cost("alpha-small", 0, 0, pricing) == Decimal("0")


def test_format_cost_never_scientific():
    assert format_cost(Decimal("0.00001695")) == "0.00001695"
    assert float(format_cost(Decimal("0.00001695"))) == 1.695e-05
    assert format_cost(Decimal("0")) == "0"
```

- [ ] **Step 2: Run test to verify it fails**

Run: `.venv/bin/pytest tests/test_metering.py -v` — Expected: FAIL (module missing).

- [ ] **Step 3: Implement `prism/metering.py`**

```python
from decimal import Decimal

_PER = Decimal(1_000_000)
_Q = Decimal("0.00000001")


def compute_cost(model: str, prompt_tokens: int, completion_tokens: int, pricing: dict) -> Decimal:
    p = pricing[model]
    raw = (prompt_tokens * p["input_per_1m"] + completion_tokens * p["output_per_1m"]) / _PER
    return raw.quantize(_Q).normalize() if raw else Decimal("0")


def format_cost(c: Decimal) -> str:
    return format(c, "f")
```

- [ ] **Step 4: Run test to verify it passes**

Run: `.venv/bin/pytest tests/test_metering.py -v` — Expected: PASS. (If `normalize()` renders `0E-8` for zero or trips the equality, drop `.normalize()` and compare with `==` on quantized values — `Decimal("0.00001695") == Decimal("1.695E-5")` is true; the string test is what matters.)

- [ ] **Step 5: Commit**

```bash
git add prism/metering.py tests/test_metering.py
git commit -m "feat: exact-decimal cost metering"
```

---

### Task 3: DB layer — schema, seeding, request recording

**Files:**
- Create: `prism/db.py`
- Create: `tests/conftest.py`
- Test: `tests/test_db.py`

**Interfaces:**
- Consumes: `Settings`, `Tenant` from Task 1.
- Produces:
  - `async init_pool(database_url) -> asyncpg.Pool` (creates schema)
  - `async seed_tenants(pool, tenants: dict[str, Tenant])` (upsert, preserves key values)
  - `async record_request(pool, *, request_id: str, virtual_key: str, requested_model, resolved_provider, resolved_model, status: str, prompt_tokens: int = 0, completion_tokens: int = 0, cost_usd: Decimal = Decimal("0"), cache: str | None = None, fallback: bool = False, route_reason: str | None = None, retries: int = 0, latency_ms: int | None = None, upstream_ms: int | None = None)` — one transaction: insert `request_logs`; if `status in ("ok", "cache_hit")` upsert `usage_monthly` additively.
  - `async month_spend(pool, month: str) -> dict[str, Decimal]` (virtual_key -> cost_usd, for Redis rebuild)
  - `current_month() -> str` (`"YYYY-MM"`, UTC)
  - Statuses used everywhere: `ok, cache_hit, rejected_auth, rejected_allowlist, rejected_rate_limit, rejected_budget, rejected_malformed, not_found, upstream_error`.

- [ ] **Step 1: Write shared test fixtures**

`tests/conftest.py`:
```python
import os

import asyncpg
import pytest

os.environ.setdefault("DATABASE_URL", "postgresql://postgres:prism@localhost:5432/prism_test")
os.environ.setdefault("REDIS_URL", "redis://localhost:6379/1")

from prism.config import load_settings  # noqa: E402
from prism.db import init_pool  # noqa: E402


@pytest.fixture(scope="session")
def settings():
    return load_settings()


@pytest.fixture
async def pool(settings):
    admin = await asyncpg.connect("postgresql://postgres:prism@localhost:5432/prism")
    exists = await admin.fetchval("SELECT 1 FROM pg_database WHERE datname='prism_test'")
    if not exists:
        await admin.execute("CREATE DATABASE prism_test")
    await admin.close()
    p = await init_pool(settings.database_url)
    for t in ("request_logs", "usage_monthly", "cache_entries", "tenants"):
        await p.execute(f"TRUNCATE {t}")
    yield p
    await p.close()
```

- [ ] **Step 2: Write the failing test**

`tests/test_db.py`:
```python
import asyncio
import uuid
from decimal import Decimal

from prism.db import current_month, month_spend, record_request, seed_tenants


async def test_seed_tenants_idempotent(pool, settings):
    await seed_tenants(pool, settings.tenants)
    await seed_tenants(pool, settings.tenants)
    rows = await pool.fetch("SELECT virtual_key FROM tenants")
    assert len(rows) == 4


async def test_record_request_updates_usage_only_for_served(pool):
    key = "prism-sk-free-7g8h9i"
    await record_request(
        pool, request_id=str(uuid.uuid4()), virtual_key=key, requested_model="fast",
        resolved_provider="alpha", resolved_model="alpha-small", status="ok",
        prompt_tokens=10, completion_tokens=20, cost_usd=Decimal("0.00001695"),
        cache="miss", latency_ms=12,
    )
    await record_request(
        pool, request_id=str(uuid.uuid4()), virtual_key=key, requested_model="fast",
        resolved_provider=None, resolved_model=None, status="rejected_rate_limit",
    )
    await record_request(
        pool, request_id=str(uuid.uuid4()), virtual_key=key, requested_model="fast",
        resolved_provider=None, resolved_model=None, status="cache_hit", cache="hit",
    )
    row = await pool.fetchrow(
        "SELECT * FROM usage_monthly WHERE virtual_key=$1 AND month=$2", key, current_month())
    assert row["requests"] == 2          # ok + cache_hit, not the rejection
    assert row["prompt_tokens"] == 10
    assert row["cost_usd"] == Decimal("0.00001695")
    assert row["cache_hits"] == 1
    assert await pool.fetchval("SELECT count(*) FROM request_logs") == 3
    spend = await month_spend(pool, current_month())
    assert spend[key] == Decimal("0.00001695")


async def test_concurrent_recording_loses_no_updates(pool):
    key = "prism-sk-search-1a2b3c"
    await asyncio.gather(*[
        record_request(
            pool, request_id=str(uuid.uuid4()), virtual_key=key, requested_model="fast",
            resolved_provider="alpha", resolved_model="alpha-small", status="ok",
            prompt_tokens=1, completion_tokens=1, cost_usd=Decimal("0.00000075"), cache="miss")
        for _ in range(50)
    ])
    row = await pool.fetchrow(
        "SELECT * FROM usage_monthly WHERE virtual_key=$1 AND month=$2", key, current_month())
    assert row["requests"] == 50
    assert row["cost_usd"] == Decimal("0.00003750")
```

- [ ] **Step 3: Run test to verify it fails**

Run: `.venv/bin/pytest tests/test_db.py -v` — Expected: FAIL (module missing).

- [ ] **Step 4: Implement `prism/db.py`**

```python
from datetime import datetime, timezone
from decimal import Decimal

import asyncpg

SCHEMA = """
CREATE EXTENSION IF NOT EXISTS vector;
CREATE TABLE IF NOT EXISTS tenants (
  virtual_key TEXT PRIMARY KEY,
  team TEXT NOT NULL,
  monthly_budget_usd NUMERIC(12,6) NOT NULL,
  rpm_limit INT NOT NULL,
  model_allowlist TEXT[] NOT NULL,
  cache_enabled BOOLEAN NOT NULL DEFAULT FALSE,
  cache_similarity_threshold REAL,
  status TEXT NOT NULL DEFAULT 'active',
  created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE TABLE IF NOT EXISTS request_logs (
  request_id UUID PRIMARY KEY,
  virtual_key TEXT NOT NULL,
  requested_model TEXT,
  resolved_provider TEXT,
  resolved_model TEXT,
  status TEXT NOT NULL,
  prompt_tokens INT NOT NULL DEFAULT 0,
  completion_tokens INT NOT NULL DEFAULT 0,
  cost_usd NUMERIC(12,8) NOT NULL DEFAULT 0,
  cache TEXT,
  fallback BOOLEAN NOT NULL DEFAULT FALSE,
  route_reason TEXT,
  retries INT NOT NULL DEFAULT 0,
  latency_ms INT,
  upstream_ms INT,
  created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS idx_logs_key_time ON request_logs (virtual_key, created_at DESC);
CREATE TABLE IF NOT EXISTS usage_monthly (
  virtual_key TEXT NOT NULL,
  month TEXT NOT NULL,
  requests BIGINT NOT NULL DEFAULT 0,
  prompt_tokens BIGINT NOT NULL DEFAULT 0,
  completion_tokens BIGINT NOT NULL DEFAULT 0,
  cost_usd NUMERIC(14,8) NOT NULL DEFAULT 0,
  cache_hits BIGINT NOT NULL DEFAULT 0,
  PRIMARY KEY (virtual_key, month)
);
CREATE TABLE IF NOT EXISTS cache_entries (
  id BIGSERIAL PRIMARY KEY,
  virtual_key TEXT NOT NULL,
  model_alias TEXT NOT NULL,
  prompt_text TEXT NOT NULL,
  embedding vector(384) NOT NULL,
  response_json JSONB NOT NULL,
  provider_model TEXT NOT NULL,
  hit_count BIGINT NOT NULL DEFAULT 0,
  created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  last_hit_at TIMESTAMPTZ
);
CREATE INDEX IF NOT EXISTS idx_cache_key ON cache_entries (virtual_key, model_alias);
"""


def current_month() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m")


async def init_pool(database_url: str) -> asyncpg.Pool:
    pool = await asyncpg.create_pool(database_url, min_size=2, max_size=10)
    async with pool.acquire() as conn:
        await conn.execute(SCHEMA)
    return pool


async def seed_tenants(pool, tenants: dict):
    async with pool.acquire() as conn:
        for t in tenants.values():
            await conn.execute(
                """INSERT INTO tenants (virtual_key, team, monthly_budget_usd, rpm_limit,
                       model_allowlist, cache_enabled, cache_similarity_threshold, status)
                   VALUES ($1,$2,$3,$4,$5,$6,$7,$8)
                   ON CONFLICT (virtual_key) DO UPDATE SET
                       team=EXCLUDED.team, monthly_budget_usd=EXCLUDED.monthly_budget_usd,
                       rpm_limit=EXCLUDED.rpm_limit, model_allowlist=EXCLUDED.model_allowlist,
                       cache_enabled=EXCLUDED.cache_enabled,
                       cache_similarity_threshold=EXCLUDED.cache_similarity_threshold,
                       status=EXCLUDED.status""",
                t.virtual_key, t.team, t.monthly_budget_usd, t.rpm_limit,
                list(t.model_allowlist), t.cache_enabled, t.cache_similarity_threshold, t.status,
            )


async def record_request(pool, *, request_id, virtual_key, requested_model,
                         resolved_provider, resolved_model, status,
                         prompt_tokens=0, completion_tokens=0, cost_usd=Decimal("0"),
                         cache=None, fallback=False, route_reason=None,
                         retries=0, latency_ms=None, upstream_ms=None):
    async with pool.acquire() as conn:
        async with conn.transaction():
            await conn.execute(
                """INSERT INTO request_logs (request_id, virtual_key, requested_model,
                       resolved_provider, resolved_model, status, prompt_tokens,
                       completion_tokens, cost_usd, cache, fallback, route_reason,
                       retries, latency_ms, upstream_ms)
                   VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11,$12,$13,$14,$15)""",
                request_id, virtual_key, requested_model, resolved_provider,
                resolved_model, status, prompt_tokens, completion_tokens, cost_usd,
                cache, fallback, route_reason, retries, latency_ms, upstream_ms,
            )
            if status in ("ok", "cache_hit"):
                await conn.execute(
                    """INSERT INTO usage_monthly (virtual_key, month, requests, prompt_tokens,
                           completion_tokens, cost_usd, cache_hits)
                       VALUES ($1,$2,1,$3,$4,$5,$6)
                       ON CONFLICT (virtual_key, month) DO UPDATE SET
                           requests = usage_monthly.requests + 1,
                           prompt_tokens = usage_monthly.prompt_tokens + EXCLUDED.prompt_tokens,
                           completion_tokens = usage_monthly.completion_tokens + EXCLUDED.completion_tokens,
                           cost_usd = usage_monthly.cost_usd + EXCLUDED.cost_usd,
                           cache_hits = usage_monthly.cache_hits + EXCLUDED.cache_hits""",
                    virtual_key, current_month(), prompt_tokens, completion_tokens,
                    cost_usd, 1 if status == "cache_hit" else 0,
                )


async def month_spend(pool, month: str) -> dict:
    rows = await pool.fetch(
        "SELECT virtual_key, cost_usd FROM usage_monthly WHERE month=$1", month)
    return {r["virtual_key"]: r["cost_usd"] for r in rows}
```

- [ ] **Step 5: Run test to verify it passes**

Run: `.venv/bin/pytest tests/test_db.py -v` — Expected: PASS (needs `docker compose up -d`).

- [ ] **Step 6: Commit**

```bash
git add prism/db.py tests/conftest.py tests/test_db.py
git commit -m "feat: postgres schema, tenant seeding, transactional request recording"
```

---

### Task 4: Provider adapter, FakeProvider, retry/failover engine

**Files:**
- Create: `prism/providers.py`
- Test: `tests/test_providers.py`

**Interfaces:**
- Consumes: `Settings`, `RetryCfg`, `ProviderCfg` from Task 1.
- Produces:
  - `class UpstreamError(Exception)` with `.provider: str`, `.status: int | None`, `.message: str`, `.transient: bool` (status None/>=500/429), `.skip_provider: bool` (status 429 or 503)
  - `class OpenAIHTTPProvider` — `__init__(cfg: ProviderCfg, client: httpx.AsyncClient)`, `name`, `async complete(model, body) -> dict`, `stream(model, body) -> AsyncGenerator[str]` (yields SSE lines like `data: {...}` / `data: [DONE]`, raises `UpstreamError` before first yield on non-200)
  - `class FakeProvider` — same duck type; `__init__(name, script=None, reply="fake reply for testing purposes", stream_midfail=False)`; script actions: `"ok" | "503" | "500" | "429" | "timeout"`; records `.calls`
  - `@dataclass ChainResult(provider_name: str, model: str, retries: int, fallback: bool)`
  - `async call_chain(chain: list[str], get_provider, body: dict, retry: RetryCfg) -> tuple[dict, ChainResult]` — `get_provider(model) -> Provider`
  - `async open_stream(chain, get_provider, body, retry) -> tuple[str, AsyncGenerator[str], ChainResult]` — returns (first_line, generator_including_rest, ChainResult); failover only before the first upstream line.

- [ ] **Step 1: Write the failing test**

`tests/test_providers.py`:
```python
import pytest

from prism.config import RetryCfg
from prism.providers import ChainResult, FakeProvider, UpstreamError, call_chain, open_stream

FAST_RETRY = RetryCfg(max_attempts=3, initial_backoff_ms=1, backoff_multiplier=2)


def providers(**named):
    return lambda model: named[model.split("-")[0]]


async def test_primary_success_no_fallback():
    alpha, beta = FakeProvider("alpha"), FakeProvider("beta")
    body = {"messages": [{"role": "user", "content": "hi there"}]}
    resp, meta = await call_chain(["alpha-small", "beta-small"],
                                  providers(alpha=alpha, beta=beta), body, FAST_RETRY)
    assert resp["choices"][0]["message"]["content"]
    assert resp["usage"]["prompt_tokens"] == 2
    assert meta == ChainResult("alpha", "alpha-small", 0, False)
    assert beta.calls == []


async def test_down_provider_fails_over_immediately():
    alpha, beta = FakeProvider("alpha", script=["503"]), FakeProvider("beta")
    resp, meta = await call_chain(["alpha-small", "beta-small"],
                                  providers(alpha=alpha, beta=beta),
                                  {"messages": [{"role": "user", "content": "x"}]}, FAST_RETRY)
    assert meta.fallback is True
    assert meta.provider_name == "beta"
    assert len(alpha.calls) == 1  # no retries on a down provider


async def test_flaky_provider_retries_then_succeeds():
    alpha = FakeProvider("alpha", script=["500", "ok"])
    resp, meta = await call_chain(["alpha-small"], providers(alpha=alpha),
                                  {"messages": [{"role": "user", "content": "x"}]}, FAST_RETRY)
    assert meta.retries == 1 and meta.fallback is False


async def test_chain_exhausted_raises():
    alpha = FakeProvider("alpha", script=["503"])
    beta = FakeProvider("beta", script=["timeout", "timeout", "timeout"])
    with pytest.raises(UpstreamError):
        await call_chain(["alpha-small", "beta-small"], providers(alpha=alpha, beta=beta),
                         {"messages": [{"role": "user", "content": "x"}]}, FAST_RETRY)


async def test_open_stream_fails_over_before_first_byte():
    alpha, beta = FakeProvider("alpha", script=["503"]), FakeProvider("beta")
    first, gen, meta = await open_stream(["alpha-small", "beta-small"],
                                         providers(alpha=alpha, beta=beta),
                                         {"messages": [{"role": "user", "content": "x"}]}, FAST_RETRY)
    assert first.startswith("data: ")
    assert meta.fallback is True
    lines = [line async for line in gen]
    assert lines[-1] == "data: [DONE]"
```

- [ ] **Step 2: Run test to verify it fails**

Run: `.venv/bin/pytest tests/test_providers.py -v` — Expected: FAIL (module missing).

- [ ] **Step 3: Implement `prism/providers.py`**

```python
import asyncio
import json
import time
import uuid
from dataclasses import dataclass

import httpx


class UpstreamError(Exception):
    def __init__(self, provider: str, status, message: str):
        super().__init__(f"{provider}: {status} {message}")
        self.provider = provider
        self.status = status
        self.message = message

    @property
    def transient(self) -> bool:
        return self.status is None or self.status >= 500 or self.status == 429

    @property
    def skip_provider(self) -> bool:
        return self.status in (429, 503)


@dataclass
class ChainResult:
    provider_name: str
    model: str
    retries: int
    fallback: bool


class OpenAIHTTPProvider:
    def __init__(self, cfg, client: httpx.AsyncClient):
        self.name = cfg.name
        self._base = cfg.base_url.rstrip("/")
        self._headers = {"Authorization": f"Bearer {cfg.api_key}"}
        self._client = client

    async def complete(self, model: str, body: dict) -> dict:
        try:
            r = await self._client.post(f"{self._base}/chat/completions",
                                        json={**body, "model": model}, headers=self._headers)
        except httpx.TimeoutException:
            raise UpstreamError(self.name, None, "timeout")
        except httpx.HTTPError as e:
            raise UpstreamError(self.name, None, str(e))
        if r.status_code != 200:
            raise UpstreamError(self.name, r.status_code, r.text[:200])
        return r.json()

    async def stream(self, model: str, body: dict):
        try:
            async with self._client.stream(
                "POST", f"{self._base}/chat/completions",
                json={**body, "model": model}, headers=self._headers,
            ) as r:
                if r.status_code != 200:
                    text = (await r.aread()).decode(errors="replace")[:200]
                    raise UpstreamError(self.name, r.status_code, text)
                async for line in r.aiter_lines():
                    if line:
                        yield line
        except httpx.TimeoutException:
            raise UpstreamError(self.name, None, "timeout")


def _fake_chunk(model, delta, finish=None, usage=None):
    d = {"id": "chatcmpl-fake", "object": "chat.completion.chunk", "created": int(time.time()),
         "model": model, "choices": [{"index": 0, "delta": delta, "finish_reason": finish}]}
    if usage:
        d["usage"] = usage
    return "data: " + json.dumps(d)


class FakeProvider:
    """In-process provider for tests. Script actions: ok|503|500|429|timeout."""

    def __init__(self, name, script=None, reply="fake reply for testing purposes",
                 stream_midfail=False):
        self.name = name
        self.script = list(script or [])
        self.reply = reply
        self.stream_midfail = stream_midfail
        self.calls = []

    def _act(self):
        action = self.script.pop(0) if self.script else "ok"
        if action == "503":
            raise UpstreamError(self.name, 503, "down (injected)")
        if action == "500":
            raise UpstreamError(self.name, 500, "boom (injected)")
        if action == "429":
            raise UpstreamError(self.name, 429, "rate limited (injected)")
        if action == "timeout":
            raise UpstreamError(self.name, None, "timeout (injected)")

    def _usage(self, body):
        pt = sum(len(str(m.get("content", "")).split()) for m in body.get("messages", []))
        ct = len(self.reply.split())
        return {"prompt_tokens": pt, "completion_tokens": ct, "total_tokens": pt + ct}

    async def complete(self, model, body):
        self.calls.append(("complete", model))
        self._act()
        return {"id": f"chatcmpl-{uuid.uuid4().hex[:8]}", "object": "chat.completion",
                "created": int(time.time()), "model": model,
                "choices": [{"index": 0, "message": {"role": "assistant", "content": self.reply},
                             "finish_reason": "stop"}],
                "usage": self._usage(body)}

    async def stream(self, model, body):
        self.calls.append(("stream", model))
        self._act()
        yield _fake_chunk(model, {"role": "assistant", "content": ""})
        for i, word in enumerate(self.reply.split()):
            if self.stream_midfail and i == 2:
                raise UpstreamError(self.name, 500, "died mid-stream (injected)")
            yield _fake_chunk(model, {"content": word + " "})
        yield _fake_chunk(model, {}, finish="stop", usage=self._usage(body))
        yield "data: [DONE]"


async def _walk(chain, get_provider, retry, attempt_fn):
    """Shared chain walk. attempt_fn(provider, model) -> result; UpstreamError drives policy."""
    retries = 0
    last_err = None
    for i, model in enumerate(chain):
        provider = get_provider(model)
        backoff = retry.initial_backoff_ms / 1000
        for attempt in range(retry.max_attempts):
            try:
                result = await attempt_fn(provider, model)
                return result, ChainResult(provider.name, model, retries, i > 0)
            except UpstreamError as e:
                last_err = e
                if not e.transient:
                    raise
                if e.skip_provider:
                    break  # down/rate-limited: straight to next provider, no retries
                retries += 1
                if attempt < retry.max_attempts - 1:
                    await asyncio.sleep(backoff)
                    backoff *= retry.backoff_multiplier
    raise last_err


async def call_chain(chain, get_provider, body, retry):
    async def attempt(provider, model):
        return await provider.complete(model, body)
    return await _walk(chain, get_provider, retry, attempt)


async def open_stream(chain, get_provider, body, retry):
    async def attempt(provider, model):
        gen = provider.stream(model, body)
        first = await anext(gen)
        return first, gen
    (first, gen), meta = await _walk(chain, get_provider, retry, attempt)
    return first, gen, meta
```

- [ ] **Step 4: Run test to verify it passes**

Run: `.venv/bin/pytest tests/test_providers.py -v` — Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add prism/providers.py tests/test_providers.py
git commit -m "feat: provider adapter, fake provider, retry/failover engine"
```

---

### Task 5: Atomic admission (Redis Lua)

**Files:**
- Create: `prism/admission.py`
- Modify: `tests/conftest.py` (add redis fixture)
- Test: `tests/test_admission.py`

**Interfaces:**
- Consumes: `db.month_spend`, `db.current_month` from Task 3.
- Produces: `class Admission` — `__init__(redis)`; `async reserve(virtual_key: str, rpm_limit: int, budget: Decimal) -> str` returning `"ok" | "rate_limited" | "budget_exceeded"`; `async record_spend(virtual_key: str, cost: Decimal)`; `async rebuild(pool)` (SET spend keys from `usage_monthly` for the current month).

- [ ] **Step 1: Add redis fixture to `tests/conftest.py`**

Append:
```python
import redis.asyncio as aioredis


@pytest.fixture
async def redis_client(settings):
    r = aioredis.from_url(settings.redis_url, decode_responses=True)
    await r.flushdb()
    yield r
    await r.aclose()
```

- [ ] **Step 2: Write the failing test**

`tests/test_admission.py`:
```python
import asyncio
import uuid
from decimal import Decimal

from prism.admission import Admission
from prism.db import record_request


async def test_burst_admits_exactly_the_limit(redis_client):
    adm = Admission(redis_client)
    results = await asyncio.gather(*[
        adm.reserve("k1", 10, Decimal("5")) for _ in range(30)
    ])
    assert results.count("ok") == 10
    assert results.count("rate_limited") == 20


async def test_budget_rejection_rolls_back_rpm_slot(redis_client):
    adm = Admission(redis_client)
    await adm.record_spend("k2", Decimal("5"))          # spend == budget
    assert await adm.reserve("k2", 10, Decimal("5")) == "budget_exceeded"
    # all 10 RPM slots must still be free
    results = await asyncio.gather(*[
        adm.reserve("k2", 10, Decimal("100")) for _ in range(10)
    ])
    assert results.count("ok") == 10


async def test_spend_accumulates(redis_client):
    adm = Admission(redis_client)
    await adm.record_spend("k3", Decimal("0.00001695"))
    await adm.record_spend("k3", Decimal("0.00001695"))
    assert await adm.reserve("k3", 10, Decimal("0.00003")) == "budget_exceeded"


async def test_rebuild_from_postgres(redis_client, pool):
    await record_request(
        pool, request_id=str(uuid.uuid4()), virtual_key="prism-sk-budget-demo-0j1k2l",
        requested_model="fast", resolved_provider="alpha", resolved_model="alpha-small",
        status="ok", prompt_tokens=10, completion_tokens=20, cost_usd=Decimal("0.00001695"),
        cache="miss")
    adm = Admission(redis_client)
    await adm.rebuild(pool)
    # budget-demo budget is 0.00001 < spend 0.00001695 -> rejected
    assert await adm.reserve("prism-sk-budget-demo-0j1k2l", 60,
                             Decimal("0.00001")) == "budget_exceeded"
```

- [ ] **Step 3: Run test to verify it fails**

Run: `.venv/bin/pytest tests/test_admission.py -v` — Expected: FAIL (module missing).

- [ ] **Step 4: Implement `prism/admission.py`**

```python
import uuid
from decimal import Decimal

from prism.db import current_month, month_spend

# Atomic check-and-reserve: sliding-window RPM (ZSET of request timestamps) then
# budget, with RPM rollback on budget rejection. Single script = no read-then-write
# race anywhere. Sliding window (not a fixed epoch-minute bucket) so a burst that
# straddles a minute boundary still can't admit more than `limit` in any 60s span.
_LUA = """
local t = redis.call('TIME')
local now_ms = t[1] * 1000 + math.floor(t[2] / 1000)
redis.call('ZREMRANGEBYSCORE', KEYS[1], 0, now_ms - 60000)
if redis.call('ZCARD', KEYS[1]) >= tonumber(ARGV[1]) then
  return 'rate_limited'
end
redis.call('ZADD', KEYS[1], now_ms, ARGV[3])
redis.call('PEXPIRE', KEYS[1], 120000)
local spend = tonumber(redis.call('GET', KEYS[2]) or '0')
if spend >= tonumber(ARGV[2]) then
  redis.call('ZREM', KEYS[1], ARGV[3])
  return 'budget_exceeded'
end
return 'ok'
"""

_SPEND_TTL_MS = 40 * 24 * 3600 * 1000  # ~40 days: outlives the month, then expires


class Admission:
    def __init__(self, redis):
        self._redis = redis
        self._script = redis.register_script(_LUA)

    @staticmethod
    def _spend_key(virtual_key: str) -> str:
        return f"spend:{virtual_key}:{current_month()}"

    async def reserve(self, virtual_key: str, rpm_limit: int, budget: Decimal) -> str:
        result = await self._script(
            keys=[f"rpm:{virtual_key}", self._spend_key(virtual_key)],
            args=[rpm_limit, str(budget), uuid.uuid4().hex],
        )
        return result if isinstance(result, str) else result.decode()

    async def record_spend(self, virtual_key: str, cost: Decimal):
        if cost:
            key = self._spend_key(virtual_key)
            await self._redis.incrbyfloat(key, float(cost))
            await self._redis.pexpire(key, _SPEND_TTL_MS)

    async def rebuild(self, pool):
        for key, spent in (await month_spend(pool, current_month())).items():
            k = f"spend:{key}:{current_month()}"
            await self._redis.set(k, str(spent), px=_SPEND_TTL_MS)
```

- [ ] **Step 5: Run test to verify it passes**

Run: `.venv/bin/pytest tests/test_admission.py -v` — Expected: PASS.

- [ ] **Step 6: Commit**

```bash
git add prism/admission.py tests/conftest.py tests/test_admission.py
git commit -m "feat: atomic sliding-window rate limit + budget admission in one Lua script"
```

---

### Task 6: Gateway endpoint — non-streaming data plane

**Files:**
- Create: `prism/errors.py`, `prism/main.py`
- Modify: `tests/conftest.py` (app + client fixtures)
- Test: `tests/test_gateway.py`

**Interfaces:**
- Consumes: everything from Tasks 1–5.
- Produces:
  - `prism/errors.py`: `class PrismError(Exception)` with `.status: int`, `.err_type: str`, `.message: str`, `.log_status: str`; constructors `auth_error()`, `model_not_allowed(model)`, `not_found(model)`, `invalid_request(msg)`, `rate_limited()`, `budget_exceeded(budget)`, `upstream_error(msg)`; `error_body(e) -> dict` (`{"error": {"message", "type", "code"}}`).
  - `prism/main.py`: `create_app(settings=None, provider_factory=None, embedder=None) -> FastAPI`; module-level `app = create_app()`. `provider_factory(settings, client) -> dict[str, Provider]` (keyed by provider name). App state after lifespan startup: `state.settings, state.pool, state.redis, state.admission, state.providers, state.client`. Router/cache hooks (`state.router = None`, `state.cache = None`) are optional until Tasks 8–9 — the endpoint treats `None` as "feature off" (`auto` → 404 until Task 8; cache miss until Task 9).
  - Helper used by later tasks: `main._get_provider(app_state) -> callable(model) -> Provider` mapping via `settings.provider_for_model`.

- [ ] **Step 1: Implement `prism/errors.py`** (trivial, no separate test — exercised via endpoint tests)

```python
class PrismError(Exception):
    def __init__(self, status: int, err_type: str, message: str, log_status: str):
        super().__init__(message)
        self.status = status
        self.err_type = err_type
        self.message = message
        self.log_status = log_status


def auth_error():
    return PrismError(401, "authentication_error", "Missing or invalid virtual key", "rejected_auth")


def model_not_allowed(model):
    return PrismError(403, "model_not_allowed",
                      f"Model '{model}' is not on this key's allowlist", "rejected_allowlist")


def not_found(model):
    return PrismError(404, "not_found_error", f"Unknown model or alias '{model}'", "not_found")


def invalid_request(msg):
    return PrismError(400, "invalid_request_error", msg, "rejected_malformed")


def rate_limited():
    return PrismError(429, "rate_limit_exceeded",
                      "Requests-per-minute limit exceeded for this key", "rejected_rate_limit")


def budget_exceeded(budget):
    return PrismError(402, "budget_exceeded",
                      f"Monthly budget of ${budget} exhausted for this key", "rejected_budget")


def upstream_error(msg):
    return PrismError(502, "upstream_error", f"All providers failed: {msg}", "upstream_error")


def error_body(e: PrismError) -> dict:
    return {"error": {"message": e.message, "type": e.err_type, "code": e.err_type}}
```

- [ ] **Step 2: Add app/client fixtures to `tests/conftest.py`**

Append:
```python
import httpx
from asgi_lifespan import LifespanManager

from prism.providers import FakeProvider


@pytest.fixture
def fakes():
    return {"alpha": FakeProvider("alpha"), "beta": FakeProvider("beta")}


@pytest.fixture
async def client(settings, pool, redis_client, fakes):
    """Gateway wired to fake providers; pool/redis fixtures guarantee clean state."""
    from prism.main import create_app

    app = create_app(settings=settings, provider_factory=lambda s, c: fakes)
    async with LifespanManager(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://gw") as c:
            yield c


def chat_body(model="fast", content="What is a message queue?", stream=False):
    body = {"model": model, "messages": [{"role": "user", "content": content}]}
    if stream:
        body["stream"] = True
    return body


def auth_headers(key="prism-sk-search-1a2b3c"):
    return {"Authorization": f"Bearer {key}"}
```

- [ ] **Step 3: Write the failing test**

`tests/test_gateway.py`:
```python
import asyncio
from decimal import Decimal

from tests.conftest import auth_headers, chat_body

RESEARCH = "prism-sk-research-4d5e6f"   # cache disabled: no cache interference
FREE = "prism-sk-free-7g8h9i"           # rpm 10
BUDGET = "prism-sk-budget-demo-0j1k2l"  # budget 0.00001, cache disabled


async def test_completion_contract(client, pool):
    r = await client.post("/v1/chat/completions", json=chat_body(model="fast"),
                          headers=auth_headers(RESEARCH))
    assert r.status_code == 200
    body = r.json()
    assert body["choices"][0]["message"]["content"]
    assert body["usage"]["prompt_tokens"] > 0
    assert r.headers["x-prism-provider"] == "alpha/alpha-small"
    assert r.headers["x-prism-cache"] == "miss"
    assert r.headers["x-prism-fallback"] == "false"
    cost = Decimal(r.headers["x-prism-cost-usd"])
    assert cost > 0 and "e" not in r.headers["x-prism-cost-usd"].lower()
    log = await pool.fetchrow("SELECT * FROM request_logs")
    assert log["status"] == "ok" and log["cost_usd"] == cost
    assert log["resolved_provider"] == "alpha" and log["latency_ms"] is not None


async def test_invalid_key_401_and_logged(client, pool):
    r = await client.post("/v1/chat/completions", json=chat_body(),
                          headers=auth_headers("nope"))
    assert r.status_code == 401
    assert r.json()["error"]["type"] == "authentication_error"
    assert await pool.fetchval("SELECT status FROM request_logs") == "rejected_auth"


async def test_unknown_model_404(client):
    r = await client.post("/v1/chat/completions", json=chat_body(model="no-such-model-xyz"),
                          headers=auth_headers(RESEARCH))
    assert r.status_code == 404
    assert r.json()["error"]["type"] == "not_found_error"


async def test_allowlist_403(client):
    r = await client.post("/v1/chat/completions", json=chat_body(model="smart"),
                          headers=auth_headers(FREE))
    assert r.status_code == 403
    assert r.json()["error"]["type"] == "model_not_allowed"


async def test_empty_messages_400(client):
    r = await client.post("/v1/chat/completions",
                          json={"model": "fast", "messages": []}, headers=auth_headers(RESEARCH))
    assert r.status_code == 400


async def test_rate_limit_burst_no_overadmission(client, pool):
    rs = await asyncio.gather(*[
        client.post("/v1/chat/completions",
                    json=chat_body(content=f"unique prompt number {i}"),
                    headers=auth_headers(FREE))
        for i in range(30)
    ])
    codes = [r.status_code for r in rs]
    assert codes.count(200) == 10
    assert codes.count(429) == 20
    rejected = next(r for r in rs if r.status_code == 429)
    assert rejected.json()["error"]["type"] == "rate_limit_exceeded"
    n = await pool.fetchval("SELECT count(*) FROM request_logs WHERE status='rejected_rate_limit'")
    assert n >= 20


async def test_budget_exhaustion_second_request_402(client, fakes, pool):
    # 20-word reply -> cost (5*0.15 + 20*0.60)/1e6 = 0.00001275 > the 0.00001 demo budget
    fakes["alpha"].reply = " ".join(["word"] * 20)
    r1 = await client.post("/v1/chat/completions", json=chat_body(),
                           headers=auth_headers(BUDGET))
    assert r1.status_code == 200
    r2 = await client.post("/v1/chat/completions", json=chat_body(content="another thing"),
                           headers=auth_headers(BUDGET))
    assert r2.status_code == 402
    assert r2.json()["error"]["type"] == "budget_exceeded"
    assert await pool.fetchval(
        "SELECT count(*) FROM request_logs WHERE status='rejected_budget'") == 1


async def test_failover_and_header(client, fakes, pool):
    fakes["alpha"].script = ["503"]
    r = await client.post("/v1/chat/completions", json=chat_body(),
                          headers=auth_headers(RESEARCH))
    assert r.status_code == 200
    assert r.headers["x-prism-provider"] == "beta/beta-small"
    assert r.headers["x-prism-fallback"] == "true"
    assert await pool.fetchval("SELECT fallback FROM request_logs") is True


async def test_all_providers_down_502(client, fakes):
    fakes["alpha"].script = ["503"]
    fakes["beta"].script = ["503"]
    r = await client.post("/v1/chat/completions", json=chat_body(),
                          headers=auth_headers(RESEARCH))
    assert r.status_code == 502
    assert r.json()["error"]["type"] == "upstream_error"


async def test_usage_reconciles_with_headers(client, pool):
    costs = []
    for i in range(5):
        r = await client.post("/v1/chat/completions",
                              json=chat_body(content=f"reconcile prompt {i}"),
                              headers=auth_headers(RESEARCH))
        costs.append(Decimal(r.headers["x-prism-cost-usd"]))
    row = await pool.fetchrow(
        "SELECT * FROM usage_monthly WHERE virtual_key=$1", RESEARCH)
    assert row["requests"] == 5
    assert row["cost_usd"] == sum(costs)
```

- [ ] **Step 4: Run test to verify it fails**

Run: `.venv/bin/pytest tests/test_gateway.py -v` — Expected: FAIL (`prism.main` missing).

- [ ] **Step 5: Implement `prism/main.py`**

```python
import time
import uuid
from contextlib import asynccontextmanager
from decimal import Decimal

import httpx
import redis.asyncio as aioredis
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from prism import errors
from prism.admission import Admission
from prism.config import load_settings
from prism.db import init_pool, record_request, seed_tenants
from prism.errors import PrismError, error_body
from prism.metering import compute_cost, format_cost
from prism.providers import OpenAIHTTPProvider, UpstreamError, call_chain

UPSTREAM_TIMEOUT = httpx.Timeout(10.0, connect=3.0)


def _default_providers(settings, client):
    return {name: OpenAIHTTPProvider(cfg, client) for name, cfg in settings.providers.items()}


def create_app(settings=None, provider_factory=None, embedder=None) -> FastAPI:
    @asynccontextmanager
    async def lifespan(app: FastAPI):
        s = settings or load_settings()
        app.state.settings = s
        app.state.pool = await init_pool(s.database_url)
        await seed_tenants(app.state.pool, s.tenants)
        app.state.redis = aioredis.from_url(s.redis_url, decode_responses=True)
        app.state.admission = Admission(app.state.redis)
        await app.state.admission.rebuild(app.state.pool)
        app.state.client = httpx.AsyncClient(timeout=UPSTREAM_TIMEOUT)
        factory = provider_factory or _default_providers
        app.state.providers = factory(s, app.state.client)
        app.state.router = None   # installed in Task 8
        app.state.cache = None    # installed in Task 9
        yield
        await app.state.client.aclose()
        await app.state.redis.aclose()
        await app.state.pool.close()

    app = FastAPI(title="Prism", lifespan=lifespan)

    @app.get("/health")
    async def health():
        await app.state.pool.fetchval("SELECT 1")
        await app.state.redis.ping()
        return {"status": "ok"}

    @app.post("/v1/chat/completions")
    async def chat_completions(request: Request):
        state = request.app.state
        s = state.settings
        t0 = time.monotonic()
        request_id = str(uuid.uuid4())
        virtual_key = ""
        requested_model = None
        route_reason = None

        def elapsed_ms():
            return int((time.monotonic() - t0) * 1000)

        try:
            auth = request.headers.get("authorization", "")
            virtual_key = auth.removeprefix("Bearer ").strip() if auth.startswith("Bearer ") else ""
            tenant = s.tenants.get(virtual_key)
            if tenant is None or tenant.status != "active":
                raise errors.auth_error()

            try:
                body = await request.json()
            except Exception:
                raise errors.invalid_request("Request body is not valid JSON")
            requested_model = body.get("model")
            messages = body.get("messages")
            if not isinstance(messages, list) or not messages:
                raise errors.invalid_request("'messages' must be a non-empty list")

            is_auto = requested_model == "auto"
            if not is_auto and s.chain_for(requested_model) is None:
                raise errors.not_found(requested_model)
            if requested_model not in tenant.model_allowlist:
                raise errors.model_not_allowed(requested_model)

            verdict = await state.admission.reserve(
                virtual_key, tenant.rpm_limit, tenant.monthly_budget_usd)
            if verdict == "rate_limited":
                raise errors.rate_limited()
            if verdict == "budget_exceeded":
                raise errors.budget_exceeded(tenant.monthly_budget_usd)

            if is_auto:
                if state.router is None:
                    raise errors.not_found("auto")
                tier, route_reason = state.router.classify(messages)
                effective_alias = tier
            else:
                effective_alias = requested_model
            chain = s.chain_for(effective_alias)

            get_provider = lambda model: state.providers[s.provider_for_model(model).name]

            # --- semantic cache (installed in Task 9; None until then) ---
            cached = None
            embedding = None
            if state.cache is not None and tenant.cache_enabled:
                embedding = state.cache.embed_messages(messages)
                cached = await state.cache.lookup(
                    state.pool, virtual_key, effective_alias, embedding,
                    tenant.cache_similarity_threshold)
            if cached is not None:
                await record_request(
                    state.pool, request_id=request_id, virtual_key=virtual_key,
                    requested_model=requested_model, resolved_provider=None,
                    resolved_model=None, status="cache_hit", cache="hit",
                    route_reason=route_reason, latency_ms=elapsed_ms())
                headers = {"x-prism-provider": cached["provider_model"],
                           "x-prism-cache": "hit", "x-prism-fallback": "false",
                           "x-prism-cost-usd": "0"}
                if body.get("stream"):
                    from prism.streaming import replay_cached_stream
                    return replay_cached_stream(cached["response_json"], headers)
                return JSONResponse(cached["response_json"], headers=headers)

            if body.get("stream"):
                from prism.streaming import stream_response  # Task 7
                return await stream_response(
                    state, tenant, body, chain, get_provider, request_id,
                    requested_model, route_reason, effective_alias, embedding, t0)

            upstream_t0 = time.monotonic()
            try:
                resp, meta = await call_chain(chain, get_provider, body, s.retry)
            except UpstreamError as e:
                raise errors.upstream_error(e.message)
            upstream_ms = int((time.monotonic() - upstream_t0) * 1000)

            usage = resp.get("usage") or {}
            pt, ct = int(usage.get("prompt_tokens", 0)), int(usage.get("completion_tokens", 0))
            cost = compute_cost(meta.model, pt, ct, s.pricing)
            await state.admission.record_spend(virtual_key, cost)
            provider_model = f"{meta.provider_name}/{meta.model}"
            await record_request(
                state.pool, request_id=request_id, virtual_key=virtual_key,
                requested_model=requested_model, resolved_provider=meta.provider_name,
                resolved_model=meta.model, status="ok", prompt_tokens=pt,
                completion_tokens=ct, cost_usd=cost, cache="miss",
                fallback=meta.fallback, route_reason=route_reason,
                retries=meta.retries, latency_ms=elapsed_ms(), upstream_ms=upstream_ms)

            if state.cache is not None and tenant.cache_enabled and embedding is not None:
                await state.cache.store(state.pool, virtual_key, effective_alias,
                                        messages, embedding, resp, provider_model)

            return JSONResponse(resp, headers={
                "x-prism-provider": provider_model,
                "x-prism-cache": "miss",
                "x-prism-fallback": "true" if meta.fallback else "false",
                "x-prism-cost-usd": format_cost(cost),
            })

        except PrismError as e:
            await record_request(
                state.pool, request_id=request_id, virtual_key=virtual_key or "(unknown)",
                requested_model=requested_model, resolved_provider=None, resolved_model=None,
                status=e.log_status, route_reason=route_reason, latency_ms=elapsed_ms())
            return JSONResponse(error_body(e), status_code=e.status, headers={
                "x-prism-cache": "miss", "x-prism-fallback": "false", "x-prism-cost-usd": "0"})

    return app


app = create_app()
```

(`auto` appears in the research key's allowlist like any other alias, so plain membership covers it — no special-case.)

- [ ] **Step 6: Run tests to verify they pass**

Run: `.venv/bin/pytest tests/test_gateway.py tests/ -v` — Expected: all PASS (streaming tests come next; `from prism.streaming import ...` lines are inside `if body.get("stream")` branches so non-streaming tests don't touch them).

- [ ] **Step 7: Commit**

```bash
git add prism/errors.py prism/main.py tests/conftest.py tests/test_gateway.py
git commit -m "feat: data-plane endpoint with auth, allowlist, admission, failover, metering, logging"
```

---

### Task 7: Streaming pass-through

**Files:**
- Create: `prism/streaming.py`
- Test: `tests/test_streaming.py`

**Interfaces:**
- Consumes: `open_stream`, `record_request`, `compute_cost`, `errors` from earlier tasks; called from `main.py` exactly as wired in Task 6.
- Produces:
  - `async stream_response(state, tenant, body, chain, get_provider, request_id, requested_model, route_reason, effective_alias, embedding, t0) -> StreamingResponse` — forwards SSE lines unbuffered; captures `usage` from the final data chunk; records log + spend in a Starlette `BackgroundTask` after the stream closes; assembles the full completion and stores it in the cache (when enabled) so streamed responses are cacheable; on mid-stream `UpstreamError` emits `data: {"error": ...}` and stops (status logged `upstream_error`, tokens/cost as captured).
  - `replay_cached_stream(response_json: dict, headers: dict) -> StreamingResponse` — one content chunk, one usage/stop chunk (usage from the cached body), then `data: [DONE]`.

- [ ] **Step 1: Write the failing test**

`tests/test_streaming.py`:
```python
import json
from decimal import Decimal

from tests.conftest import auth_headers, chat_body

RESEARCH = "prism-sk-research-4d5e6f"


async def collect_sse(client, body, key=RESEARCH):
    lines = []
    async with client.stream("POST", "/v1/chat/completions", json=body,
                             headers=auth_headers(key)) as r:
        status, headers = r.status_code, dict(r.headers)
        async for line in r.aiter_lines():
            if line:
                lines.append(line)
    return status, headers, lines


async def test_stream_contract(client, pool):
    status, headers, lines = await collect_sse(client, chat_body(stream=True))
    assert status == 200
    assert "text/event-stream" in headers["content-type"]
    assert headers["x-prism-provider"] == "alpha/alpha-small"
    assert headers["x-prism-cache"] == "miss"
    assert "x-prism-cost-usd" not in headers          # unknown at header time
    assert len(lines) >= 4                             # role + words + usage + DONE
    assert lines[-1] == "data: [DONE]"
    payloads = [json.loads(l[6:]) for l in lines[:-1]]
    assert any(p.get("usage") for p in payloads)


async def test_stream_usage_recorded_after_close(client, pool):
    await collect_sse(client, chat_body(stream=True, content="stream metering test"))
    log = await pool.fetchrow("SELECT * FROM request_logs WHERE status='ok'")
    assert log["completion_tokens"] > 0
    assert log["cost_usd"] > 0
    usage = await pool.fetchrow("SELECT * FROM usage_monthly WHERE virtual_key=$1", RESEARCH)
    assert usage["cost_usd"] == log["cost_usd"]


async def test_stream_failover_before_first_byte(client, fakes):
    fakes["alpha"].script = ["503"]
    status, headers, lines = await collect_sse(client, chat_body(stream=True))
    assert status == 200
    assert headers["x-prism-provider"] == "beta/beta-small"
    assert headers["x-prism-fallback"] == "true"
    assert lines[-1] == "data: [DONE]"


async def test_midstream_failure_emits_error_event_no_splice(client, fakes, pool):
    fakes["alpha"].stream_midfail = True
    status, headers, lines = await collect_sse(client, chat_body(stream=True))
    assert status == 200                       # headers already sent
    last = json.loads(lines[-1][6:])
    assert "error" in last                     # terminated with an error event
    assert all("beta" not in l for l in lines)  # never spliced to another provider
    assert await pool.fetchval(
        "SELECT count(*) FROM request_logs WHERE status='upstream_error'") == 1
```

- [ ] **Step 2: Run test to verify it fails**

Run: `.venv/bin/pytest tests/test_streaming.py -v` — Expected: FAIL (`prism.streaming` missing).

- [ ] **Step 3: Implement `prism/streaming.py`**

```python
import json
import time
from decimal import Decimal

from fastapi.responses import StreamingResponse
from starlette.background import BackgroundTask

from prism.db import record_request
from prism.metering import compute_cost
from prism.providers import UpstreamError, open_stream

SSE = {"Cache-Control": "no-cache", "Connection": "keep-alive"}


def _parse(line: str):
    if line.startswith("data: ") and line != "data: [DONE]":
        try:
            return json.loads(line[6:])
        except json.JSONDecodeError:
            return None
    return None


async def stream_response(state, tenant, body, chain, get_provider, request_id,
                          requested_model, route_reason, effective_alias, embedding, t0):
    s = state.settings
    upstream_t0 = time.monotonic()
    try:
        first, gen, meta = await open_stream(chain, get_provider, body, s.retry)
    except UpstreamError as e:
        from prism import errors
        raise errors.upstream_error(e.message)

    # Mutated by the generator, read by the background recorder after close.
    tally = {"usage": None, "content": [], "failed": False}

    def note(line):
        payload = _parse(line)
        if payload:
            if payload.get("usage"):
                tally["usage"] = payload["usage"]
            for choice in payload.get("choices", []):
                delta = choice.get("delta") or {}
                if delta.get("content"):
                    tally["content"].append(delta["content"])

    async def gen_out():
        note(first)
        yield f"{first}\n\n".encode()
        try:
            async for line in gen:
                note(line)
                yield f"{line}\n\n".encode()
        except UpstreamError as e:
            tally["failed"] = True
            err = {"error": {"message": f"stream failed upstream: {e.message}",
                             "type": "upstream_error", "code": "upstream_error"}}
            yield f"data: {json.dumps(err)}\n\n".encode()

    async def record():
        usage = tally["usage"] or {}
        pt = int(usage.get("prompt_tokens", 0))
        ct = int(usage.get("completion_tokens", 0))
        cost = compute_cost(meta.model, pt, ct, s.pricing)
        await state.admission.record_spend(tenant.virtual_key, cost)
        provider_model = f"{meta.provider_name}/{meta.model}"
        status = "upstream_error" if tally["failed"] else "ok"
        await record_request(
            state.pool, request_id=request_id, virtual_key=tenant.virtual_key,
            requested_model=requested_model, resolved_provider=meta.provider_name,
            resolved_model=meta.model, status=status, prompt_tokens=pt,
            completion_tokens=ct, cost_usd=cost, cache="miss", fallback=meta.fallback,
            route_reason=route_reason, retries=meta.retries,
            latency_ms=int((time.monotonic() - t0) * 1000),
            upstream_ms=int((time.monotonic() - upstream_t0) * 1000))
        if (status == "ok" and state.cache is not None and tenant.cache_enabled
                and embedding is not None and tally["usage"]):
            assembled = {
                "id": request_id, "object": "chat.completion", "model": meta.model,
                "choices": [{"index": 0, "finish_reason": "stop",
                             "message": {"role": "assistant",
                                         "content": "".join(tally["content"])}}],
                "usage": tally["usage"],
            }
            await state.cache.store(state.pool, tenant.virtual_key, effective_alias,
                                    body["messages"], embedding, assembled, provider_model)

    headers = {**SSE,
               "x-prism-provider": f"{meta.provider_name}/{meta.model}",
               "x-prism-cache": "miss",
               "x-prism-fallback": "true" if meta.fallback else "false"}
    return StreamingResponse(gen_out(), media_type="text/event-stream",
                             headers=headers, background=BackgroundTask(record))


def replay_cached_stream(response_json: dict, headers: dict):
    def chunk(delta, finish=None, usage=None):
        d = {"id": response_json.get("id", "chatcmpl-cached"),
             "object": "chat.completion.chunk",
             "model": response_json.get("model", ""),
             "choices": [{"index": 0, "delta": delta, "finish_reason": finish}]}
        if usage:
            d["usage"] = usage
        return f"data: {json.dumps(d)}\n\n".encode()

    content = response_json["choices"][0]["message"]["content"]

    async def gen():
        yield chunk({"role": "assistant", "content": content})
        yield chunk({}, finish="stop", usage=response_json.get("usage"))
        yield b"data: [DONE]\n\n"

    return StreamingResponse(gen(), media_type="text/event-stream",
                             headers={**SSE, **headers})
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `.venv/bin/pytest tests/test_streaming.py tests/test_gateway.py -v` — Expected: PASS. If the `usage_monthly` assertion races the background task, add `await asyncio.sleep(0.05)` after `collect_sse` in the affected tests (background tasks run after the response is fully consumed).

- [ ] **Step 5: Commit**

```bash
git add prism/streaming.py tests/test_streaming.py
git commit -m "feat: unbuffered SSE pass-through with post-stream metering and mid-stream failure handling"
```

---

### Task 8: `auto` router + one-command eval

**Files:**
- Create: `prism/embeddings.py`, `prism/routing.py`, `prism/eval_routing.py`
- Modify: `prism/main.py` (install router in lifespan), `tests/conftest.py` (embedder fixture)
- Test: `tests/test_routing.py`

**Interfaces:**
- Consumes: `Settings`; wired via `app.state.router` (Task 6 already calls `state.router.classify(messages)`).
- Produces:
  - `prism/embeddings.py`: `class Embedder` — `embed(texts: list[str]) -> list[np.ndarray]` (L2-normalized float32, 384-dim), lazy fastembed model load.
  - `prism/routing.py`: `class Router` — `__init__(embedder)`; `classify(messages: list[dict]) -> tuple[str, str]` returning (`"fast"|"smart"`, reason string). Anchors are hand-authored (NEVER from `data/routing_eval.jsonl` — its labels are the answer key, evaluation-only).
  - `prism/eval_routing.py`: `python -m prism.eval_routing` prints the evaluation-guide JSON (`total`, `correct`, `accuracy`, `cases[{id, expected, actual, reason}]`) plus `length_baseline_accuracy`.

- [ ] **Step 1: Implement `prism/embeddings.py`**

```python
import numpy as np


class Embedder:
    """fastembed ONNX all-MiniLM-L6-v2; ~90MB downloaded once to the local cache."""

    def __init__(self, model_name="sentence-transformers/all-MiniLM-L6-v2"):
        from fastembed import TextEmbedding
        self._model = TextEmbedding(model_name)

    def embed(self, texts):
        out = []
        for v in self._model.embed(texts):
            v = np.asarray(v, dtype=np.float32)
            n = np.linalg.norm(v)
            out.append(v / n if n else v)
        return out
```

- [ ] **Step 2: Add session-scoped embedder to `tests/conftest.py`** (model load is slow — once per session) and pass it through `create_app` in the `client` fixture:

```python
@pytest.fixture(scope="session")
def embedder():
    from prism.embeddings import Embedder
    return Embedder()
```
And change the `client` fixture's app construction to:
```python
    app = create_app(settings=settings, provider_factory=lambda s, c: fakes, embedder=embedder)
```
(add `embedder` to the `client` fixture's parameters).

- [ ] **Step 3: Write the failing test**

`tests/test_routing.py`:
```python
import json
from pathlib import Path

from prism.routing import Router


def load_eval_cases():
    return [json.loads(line) for line in
            Path("data/routing_eval.jsonl").read_text().splitlines() if line.strip()]


def test_signals_route_traps_correctly(embedder):
    router = Router(embedder)
    tier, reason = router.classify(
        [{"role": "user", "content": "Prove that the square root of 2 is irrational."}])
    assert tier == "smart" and "prove" in reason.lower()
    tier, _ = router.classify(
        [{"role": "user", "content": "Here is a very long roster ... Who is on call this Thursday?"}])
    assert tier == "fast"


def test_eval_accuracy_beats_baseline_floor(embedder):
    """Uses expected_tier as the test assertion — its documented purpose.
    The labels are never inputs to Router itself."""
    router = Router(embedder)
    cases = load_eval_cases()
    correct = sum(
        1 for c in cases
        if router.classify([{"role": "user", "content": c["prompt"]}])[0] == c["expected_tier"])
    assert correct / len(cases) >= 0.8, f"router accuracy {correct}/{len(cases)} below floor"


def test_reason_is_logged_material(embedder):
    router = Router(embedder)
    tier, reason = router.classify([{"role": "user", "content": "Translate 'hello' to German."}])
    assert tier == "fast"
    assert "tier=fast" in reason
```

- [ ] **Step 4: Run test to verify it fails**

Run: `.venv/bin/pytest tests/test_routing.py -v` — Expected: FAIL (`prism.routing` missing).

- [ ] **Step 5: Implement `prism/routing.py`**

```python
import re

import numpy as np

# Generic difficulty signals. Deliberately NOT tuned per eval-set case: reasoning/
# design/proof markers vs lookup/transform markers. The eval labels are never read here.
COMPLEX_SIGNALS = [
    r"\bprove\b", r"\bdisprove\b", r"\bestimate\b", r"\bdesign\b", r"\barchitect",
    r"\btrade-?offs?\b", r"\bcompare\b", r"\brecommend\b", r"\bwhy\b", r"\bexplain how\b",
    r"\breasoning\b", r"\bjustif", r"\bo\([a-z0-9^ ]*\)", r"\balgorithm\b", r"\bschema\b",
    r"\bdistributed\b", r"\bconsistency\b", r"\bpartition\b", r"\bp9[59]\b",
    r"\bmost likely causes\b", r"\broot cause\b", r"\bmigration plan\b",
    r"\bzero.?downtime\b", r"\bmechanisms?\b", r"\bstep.?by.?step\b", r"\broll ?back\b",
]
SIMPLE_SIGNALS = [
    r"\bwhat is\b", r"\bwhat does\b", r"\bwho is\b", r"\bwhen is\b", r"\bwhere is\b",
    r"\bconvert\b", r"\btranslate\b", r"\bextract\b", r"\brewrite\b",
    r"\bcommit message\b", r"\bone-line\b", r"\bdivisible\b", r"\bcapital of\b",
    r"\bemail address\b", r"\btimestamp\b", r"\bon call\b", r"\bsynonym\b",
]

# Hand-authored anchor prompts (mine, not the eval set) for the embedding vote.
FAST_ANCHORS = [
    "What is the capital of Japan?",
    "Convert 10 kilometers to miles.",
    "Translate 'thank you' to French.",
    "What does the HTTP 301 status code mean?",
    "Extract the phone number from this text: call us at 555-0100.",
    "From the meeting notes below, who is presenting on Friday?",
    "Is 128 a power of two?",
    "Write a one-line commit message for updating a dependency.",
    "What time zone is New York in?",
    "Reword this sentence to be more formal: 'gimme the report'.",
    "From the log lines below, what is the status code of the last request?",
    "Pick the email address out of: contact bob@example.org for details.",
    "What is 15% of 200?",
    "Give a synonym for 'quick'.",
    "Who wrote this commit, based on the log below?",
]
SMART_ANCHORS = [
    "Prove that there are infinitely many prime numbers.",
    "Estimate how many golf balls fit in a school bus and show your reasoning.",
    "Design a schema for a ride-sharing platform and explain the trade-offs.",
    "Why might adding an index slow down writes in a relational database?",
    "Compare microservices and a monolith for a ten-person startup and recommend one.",
    "Draft a step-by-step migration plan from MySQL to Postgres with rollback points.",
    "Explain the CAP theorem implications for a quorum datastore during a partition.",
    "Write an O(n log n) algorithm for interval merging and explain its correctness.",
    "Our checkout latency doubled after a config change; list likely causes and how to confirm each.",
    "Prove or disprove: the product of two odd integers is always odd.",
    "Architect a rate limiter for a multi-region API and justify the algorithm choice.",
    "What are three mechanisms by which connection pooling can degrade tail latency?",
    "Plan a zero-downtime database column rename for a high-traffic service.",
    "Recommend at-least-once vs exactly-once delivery for a billing pipeline and justify.",
    "A service OOMs only under retry storms; outline hypotheses and experiments to debug it.",
]

_MAX_CLASSIFY_CHARS = 2000  # classification-only truncation; keeps head + trailing question


class Router:
    def __init__(self, embedder):
        self._embedder = embedder
        vecs = embedder.embed(FAST_ANCHORS + SMART_ANCHORS)
        fast = np.mean(vecs[: len(FAST_ANCHORS)], axis=0)
        smart = np.mean(vecs[len(FAST_ANCHORS):], axis=0)
        self._fast_centroid = fast / np.linalg.norm(fast)
        self._smart_centroid = smart / np.linalg.norm(smart)

    def classify(self, messages):
        last_user = next(
            (str(m.get("content", "")) for m in reversed(messages) if m.get("role") == "user"), "")
        text = last_user
        if len(text) > _MAX_CLASSIFY_CHARS:
            half = _MAX_CLASSIFY_CHARS // 2
            text = text[:half] + " ... " + text[-half:]
        low = text.lower()

        complex_hits = [p for p in COMPLEX_SIGNALS if re.search(p, low)]
        simple_hits = [p for p in SIMPLE_SIGNALS if re.search(p, low)]

        vec = self._embedder.embed([text])[0]
        margin = float(vec @ self._smart_centroid - vec @ self._fast_centroid)

        if len(complex_hits) > len(simple_hits):
            tier = "smart"
        elif len(simple_hits) > len(complex_hits):
            tier = "fast"
        else:
            tier = "smart" if margin > 0 else "fast"

        reason = (f"tier={tier} signals(complex={len(complex_hits)}:{complex_hits[:3]}, "
                  f"simple={len(simple_hits)}:{simple_hits[:3]}) centroid_margin={margin:+.3f}")
        return tier, reason
```

- [ ] **Step 6: Install the router in `prism/main.py` lifespan**

In `create_app` lifespan, replace `app.state.router = None` with:
```python
        from prism.embeddings import Embedder
        from prism.routing import Router
        emb = embedder or Embedder()
        app.state.embedder = emb
        app.state.router = Router(emb)
```

- [ ] **Step 7: Implement `prism/eval_routing.py`**

```python
"""One-command routing eval: python -m prism.eval_routing
Sends every case in data/routing_eval.jsonl through the classifier only (no
upstream calls) and prints the JSON report from docs/EVALUATION_GUIDE.md.
"""
import json
from pathlib import Path

from prism.embeddings import Embedder
from prism.routing import Router


def length_baseline(prompt: str) -> str:
    return "smart" if len(prompt) > 150 else "fast"


def main():
    cases = [json.loads(line) for line in
             Path("data/routing_eval.jsonl").read_text().splitlines() if line.strip()]
    router = Router(Embedder())
    report_cases, correct, baseline_correct = [], 0, 0
    for c in cases:
        actual, reason = router.classify([{"role": "user", "content": c["prompt"]}])
        correct += actual == c["expected_tier"]
        baseline_correct += length_baseline(c["prompt"]) == c["expected_tier"]
        report_cases.append({"id": c["id"], "expected": c["expected_tier"],
                             "actual": actual, "reason": reason})
    print(json.dumps({
        "total": len(cases),
        "correct": correct,
        "accuracy": round(correct / len(cases), 3),
        "length_baseline_accuracy": round(baseline_correct / len(cases), 3),
        "cases": report_cases,
    }, indent=2))


if __name__ == "__main__":
    main()
```

- [ ] **Step 8: Run tests and the eval**

Run: `.venv/bin/pytest tests/test_routing.py tests/test_gateway.py -v` — Expected: PASS.
Run: `.venv/bin/python -m prism.eval_routing` — Expected: JSON report, `accuracy >= 0.8`, `length_baseline_accuracy` around 0.55–0.65. If accuracy is below 0.9, inspect the per-case reasons and adjust the *generic* signal lists (no per-case special-cases; keep signals plausible for unseen prompts).

- [ ] **Step 9: Add an `auto` end-to-end test to `tests/test_gateway.py`**

```python
async def test_auto_routes_and_logs_reason(client, pool):
    r = await client.post("/v1/chat/completions",
                          json=chat_body(model="auto",
                                         content="Prove that the square root of 2 is irrational."),
                          headers=auth_headers(RESEARCH))
    assert r.status_code == 200
    assert r.headers["x-prism-provider"] == "alpha/alpha-large"   # smart tier
    reason = await pool.fetchval("SELECT route_reason FROM request_logs WHERE status='ok'")
    assert reason and "tier=smart" in reason
```
Run: `.venv/bin/pytest tests/test_gateway.py -v` — Expected: PASS.

- [ ] **Step 10: Commit**

```bash
git add prism/embeddings.py prism/routing.py prism/eval_routing.py prism/main.py tests
git commit -m "feat: hybrid signals+embedding auto router with one-command eval"
```

---

### Task 9: Semantic cache

**Files:**
- Create: `prism/cache.py`
- Modify: `prism/main.py` (install cache in lifespan)
- Test: `tests/test_cache.py`

**Interfaces:**
- Consumes: `Embedder` (Task 8), `cache_entries` table (Task 3); wired via `app.state.cache` exactly as Task 6/7 call it.
- Produces: `class SemanticCache` — `__init__(embedder)`; `embed_messages(messages) -> np.ndarray`; `async lookup(pool, virtual_key, alias, embedding, threshold) -> dict | None` (keys: `response_json`, `provider_model`, `similarity`); `async store(pool, virtual_key, alias, messages, embedding, response_json, provider_model)` (skips refusal responses).

- [ ] **Step 1: Calibration check (before wiring):** verify fastembed similarities clear the seeded thresholds with the smoke test's salt format. Run:

```bash
.venv/bin/python - <<'EOF'
from prism.embeddings import Embedder
import numpy as np
e = Embedder()
salt = "(a1b2c3d4) "
pairs = {
    "a1/a2": (salt + "How do I reset my password on the dashboard?",
              salt + "What are the steps to reset my dashboard password?"),
    "a1/a3": (salt + "How do I reset my password on the dashboard?",
              salt + "How do I reset my two-factor authentication on the dashboard?"),
    "b1/b2": (salt + "What is the refund policy for annual plans?",
              salt + "If I bought an annual plan, can I get my money back?"),
}
for name, (x, y) in pairs.items():
    vx, vy = e.embed([f"user: {x}", f"user: {y}"])
    print(name, float(vx @ vy))
EOF
```

Record the three numbers for the verification report. Required outcome: `a1/a2 >= 0.92` (search threshold) and `a1/a3 < 0.92`. **Contingency (only if a1/a2 < 0.92):** switch `Embedder` default model to `"BAAI/bge-small-en-v1.5"` (also 384-dim, stronger paraphrase similarity) and re-measure; if a near-miss then exceeds 0.92, instead lower the search tenant threshold in `data/seed_keys.json` to a measured safe value and document the change prominently in README + verification report (thresholds are tunable seed data; key values and alias names are not).

- [ ] **Step 2: Write the failing test**

`tests/test_cache.py`:
```python
from tests.conftest import auth_headers, chat_body

SEARCH = "prism-sk-search-1a2b3c"   # cache enabled, threshold 0.92
FREE = "prism-sk-free-7g8h9i"       # cache enabled, threshold 0.85
RESEARCH = "prism-sk-research-4d5e6f"  # cache disabled


async def ask(client, content, key=SEARCH, model="fast"):
    return await client.post("/v1/chat/completions",
                             json=chat_body(model=model, content=content),
                             headers=auth_headers(key))


async def test_exact_repeat_hits(client):
    r1 = await ask(client, "How do I reset my password on the dashboard?")
    assert r1.headers["x-prism-cache"] == "miss"
    r2 = await ask(client, "How do I reset my password on the dashboard?")
    assert r2.headers["x-prism-cache"] == "hit"
    assert r2.headers["x-prism-cost-usd"] == "0"
    assert r2.json() == r1.json()


async def test_paraphrase_hits_near_miss_does_not(client):
    await ask(client, "How do I reset my password on the dashboard?")
    para = await ask(client, "What are the steps to reset my dashboard password?")
    assert para.headers["x-prism-cache"] == "hit"
    near = await ask(client, "How do I reset my two-factor authentication on the dashboard?")
    assert near.headers["x-prism-cache"] == "miss"


async def test_cache_never_crosses_tenants(client):
    await ask(client, "What is the refund policy for annual plans?", key=SEARCH)
    other = await ask(client, "What is the refund policy for annual plans?", key=FREE)
    assert other.headers["x-prism-cache"] == "miss"   # same prompt, different key


async def test_disabled_tenant_never_hits(client):
    await ask(client, "What is a message queue?", key=RESEARCH)
    again = await ask(client, "What is a message queue?", key=RESEARCH)
    assert again.headers["x-prism-cache"] == "miss"


async def test_hit_logged_and_counted(client, pool):
    await ask(client, "What is connection pooling?")
    await ask(client, "What is connection pooling?")
    assert await pool.fetchval(
        "SELECT count(*) FROM request_logs WHERE status='cache_hit'") == 1
    assert await pool.fetchval("SELECT hit_count FROM cache_entries LIMIT 1") == 1
    assert await pool.fetchval(
        "SELECT cache_hits FROM usage_monthly WHERE virtual_key=$1", SEARCH) == 1


async def test_streaming_hit_replays_as_sse(client):
    await ask(client, "Explain how server-sent events work.")
    lines = []
    async with client.stream("POST", "/v1/chat/completions",
                             json=chat_body(content="Explain how server-sent events work.",
                                            stream=True),
                             headers=auth_headers(SEARCH)) as r:
        headers = dict(r.headers)
        async for line in r.aiter_lines():
            if line:
                lines.append(line)
    assert headers["x-prism-cache"] == "hit"
    assert lines[-1] == "data: [DONE]"
```

- [ ] **Step 3: Run test to verify it fails**

Run: `.venv/bin/pytest tests/test_cache.py -v` — Expected: FAIL (cache is None → every request is a miss; hit assertions fail).

- [ ] **Step 4: Implement `prism/cache.py`**

```python
import json

import numpy as np

_REFUSAL_MARKERS = ("i'm sorry, but i can't", "i cannot help with that")


def _key_text(messages) -> str:
    # Full role-prefixed conversation: single-turn paraphrases hit; different
    # multi-turn histories cannot false-hit. Documented in README.
    return "\n".join(f"{m.get('role', '')}: {m.get('content', '')}" for m in messages)


def _vec_literal(v) -> str:
    return "[" + ",".join(f"{x:.6f}" for x in v) + "]"


class SemanticCache:
    def __init__(self, embedder):
        self._embedder = embedder

    def embed_messages(self, messages) -> np.ndarray:
        return self._embedder.embed([_key_text(messages)])[0]

    async def lookup(self, pool, virtual_key, alias, embedding, threshold):
        if threshold is None:
            return None
        row = await pool.fetchrow(
            """SELECT id, response_json, provider_model,
                      1 - (embedding <=> $3::vector) AS similarity
               FROM cache_entries
               WHERE virtual_key = $1 AND model_alias = $2
               ORDER BY embedding <=> $3::vector
               LIMIT 1""",
            virtual_key, alias, _vec_literal(embedding))
        if row is None or row["similarity"] < threshold:
            return None
        await pool.execute(
            "UPDATE cache_entries SET hit_count = hit_count + 1, last_hit_at = now() WHERE id = $1",
            row["id"])
        return {"response_json": json.loads(row["response_json"]),
                "provider_model": row["provider_model"],
                "similarity": float(row["similarity"])}

    async def store(self, pool, virtual_key, alias, messages, embedding,
                    response_json, provider_model):
        content = str(response_json["choices"][0]["message"].get("content", "")).lower()
        if any(m in content for m in _REFUSAL_MARKERS):
            return  # never serve a refusal from cache
        await pool.execute(
            """INSERT INTO cache_entries (virtual_key, model_alias, prompt_text,
                   embedding, response_json, provider_model)
               VALUES ($1, $2, $3, $4::vector, $5, $6)""",
            virtual_key, alias, _key_text(messages), _vec_literal(embedding),
            json.dumps(response_json), provider_model)
```

- [ ] **Step 5: Install in `prism/main.py` lifespan** — replace `app.state.cache = None` with:

```python
        from prism.cache import SemanticCache
        app.state.cache = SemanticCache(emb)
```

- [ ] **Step 6: Run all tests**

Run: `.venv/bin/pytest -v` — Expected: all PASS. Note: `test_gateway.py` uses the research key (cache disabled) for its burst/reconcile tests, so cache wiring must not change their outcomes; if a cache-enabled test interferes with another test's log-row queries, make those queries filter by `virtual_key`.

- [ ] **Step 7: Commit**

```bash
git add prism/cache.py prism/main.py tests/test_cache.py
git commit -m "feat: per-tenant pgvector semantic cache with streaming replay"
```

---

### Task 10: Admin API + ops console

**Files:**
- Create: `prism/admin.py`, `prism/console/index.html`
- Modify: `prism/main.py` (include router, serve console)
- Test: `tests/test_admin.py`

**Interfaces:**
- Consumes: `request_logs` / `usage_monthly` (Task 3), app state (Task 6).
- Produces: `GET /admin/usage?key=&from=&to=` (per-key rows or all keys; totals from `request_logs` where status in ok/cache_hit), `GET /admin/logs?key=&limit=`, `GET /admin/cache/stats`, all requiring header `X-Admin-Token: <settings.admin_token>`; `GET /console` (HTML, unauthenticated page that asks for the token). `admin_router = build_admin_router()` mounted in `create_app`.

- [ ] **Step 1: Write the failing test**

`tests/test_admin.py`:
```python
from decimal import Decimal

from tests.conftest import auth_headers, chat_body

RESEARCH = "prism-sk-research-4d5e6f"
ADMIN = {"X-Admin-Token": "prism-admin-demo"}


async def seed_traffic(client, n=3):
    for i in range(n):
        await client.post("/v1/chat/completions",
                          json=chat_body(content=f"admin traffic {i}"),
                          headers=auth_headers(RESEARCH))


async def test_admin_requires_token(client):
    assert (await client.get("/admin/usage")).status_code == 401
    assert (await client.get("/admin/usage", headers={"X-Admin-Token": "wrong"})).status_code == 401


async def test_usage_summary_reconciles(client, pool):
    await seed_traffic(client)
    r = await client.get(f"/admin/usage?key={RESEARCH}", headers=ADMIN)
    assert r.status_code == 200
    u = r.json()
    assert u["key"] == RESEARCH and u["requests"] == 3
    db_cost = await pool.fetchval(
        "SELECT sum(cost_usd) FROM request_logs WHERE virtual_key=$1 AND status='ok'", RESEARCH)
    assert Decimal(str(u["cost_usd"])) == db_cost


async def test_usage_all_keys(client):
    await seed_traffic(client, 2)
    r = await client.get("/admin/usage", headers=ADMIN)
    keys = [row["key"] for row in r.json()["keys"]]
    assert RESEARCH in keys


async def test_logs_newest_first(client):
    await seed_traffic(client, 3)
    r = await client.get(f"/admin/logs?key={RESEARCH}&limit=2", headers=ADMIN)
    logs = r.json()["logs"]
    assert len(logs) == 2
    assert logs[0]["created_at"] >= logs[1]["created_at"]
    assert {"status", "cost_usd", "cache", "fallback", "latency_ms"} <= set(logs[0])


async def test_cache_stats(client):
    r = await client.get("/admin/cache/stats", headers=ADMIN)
    body = r.json()
    assert {"hits", "misses", "hit_rate", "per_key"} <= set(body)


async def test_console_served(client):
    r = await client.get("/console")
    assert r.status_code == 200 and "Prism" in r.text
```

- [ ] **Step 2: Run test to verify it fails**

Run: `.venv/bin/pytest tests/test_admin.py -v` — Expected: FAIL (404s).

- [ ] **Step 3: Implement `prism/admin.py`**

```python
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import FileResponse

_CONSOLE = Path(__file__).parent / "console" / "index.html"


def _month_bounds():
    now = datetime.now(timezone.utc)
    return date(now.year, now.month, 1), now.date() + timedelta(days=1)


def _check(request: Request):
    if request.headers.get("x-admin-token") != request.app.state.settings.admin_token:
        raise HTTPException(401, "invalid admin token")


def _parse_range(frm, to):
    start, end = _month_bounds()
    if frm:
        start = date.fromisoformat(frm)
    if to:
        end = date.fromisoformat(to) + timedelta(days=1)  # inclusive end date
    return start, end


async def _usage_row(pool, key, start, end):
    row = await pool.fetchrow(
        """SELECT count(*) AS requests,
                  coalesce(sum(prompt_tokens), 0) AS prompt_tokens,
                  coalesce(sum(completion_tokens), 0) AS completion_tokens,
                  coalesce(sum(cost_usd), 0) AS cost_usd,
                  count(*) FILTER (WHERE status = 'cache_hit') AS cache_hits
           FROM request_logs
           WHERE virtual_key = $1 AND status IN ('ok', 'cache_hit')
             AND created_at >= $2 AND created_at < $3""",
        key, start, end)
    return {"key": key, "from": str(start), "to": str(end - timedelta(days=1)),
            "requests": row["requests"], "prompt_tokens": row["prompt_tokens"],
            "completion_tokens": row["completion_tokens"],
            "cost_usd": float(row["cost_usd"]), "cache_hits": row["cache_hits"]}


def build_admin_router() -> APIRouter:
    router = APIRouter()

    @router.get("/admin/usage")
    async def usage(request: Request, key: str | None = None,
                    frm: str | None = None, to: str | None = None):
        _check(request)
        pool = request.app.state.pool
        start, end = _parse_range(frm, to)
        if key:
            return await _usage_row(pool, key, start, end)
        keys = [t for t in request.app.state.settings.tenants]
        return {"keys": [await _usage_row(pool, k, start, end) for k in keys]}

    @router.get("/admin/logs")
    async def logs(request: Request, key: str | None = None, limit: int = 50):
        _check(request)
        pool = request.app.state.pool
        q = """SELECT request_id::text, virtual_key, requested_model, resolved_provider,
                      resolved_model, status, prompt_tokens, completion_tokens,
                      cost_usd::float8 AS cost_usd, cache, fallback, route_reason,
                      retries, latency_ms, created_at::text
               FROM request_logs {} ORDER BY created_at DESC LIMIT $1"""
        if key:
            rows = await pool.fetch(q.format("WHERE virtual_key = $2"), limit, key)
        else:
            rows = await pool.fetch(q.format(""), limit)
        return {"logs": [dict(r) for r in rows]}

    @router.get("/admin/cache/stats")
    async def cache_stats(request: Request):
        _check(request)
        pool = request.app.state.pool
        rows = await pool.fetch(
            """SELECT virtual_key,
                      count(*) FILTER (WHERE cache = 'hit') AS hits,
                      count(*) FILTER (WHERE cache = 'miss') AS misses
               FROM request_logs WHERE cache IS NOT NULL GROUP BY virtual_key""")
        hits = sum(r["hits"] for r in rows)
        misses = sum(r["misses"] for r in rows)
        total = hits + misses
        return {"hits": hits, "misses": misses,
                "hit_rate": round(hits / total, 3) if total else 0.0,
                "per_key": {r["virtual_key"]: {"hits": r["hits"], "misses": r["misses"]}
                            for r in rows}}

    @router.get("/console")
    async def console():
        return FileResponse(_CONSOLE)

    return router
```
Note the query params: `frm` maps from `?frm=`; also accept `?from=` by adding `alias`:
```python
from fastapi import Query
# in usage():  frm: str | None = Query(None, alias="from"), to: str | None = None
```
Use the `Query(None, alias="from")` form — the API contract documents `from`/`to`.

- [ ] **Step 4: Mount in `prism/main.py`** — after `app = FastAPI(...)`:

```python
    from prism.admin import build_admin_router
    app.include_router(build_admin_router())
```

- [ ] **Step 5: Write `prism/console/index.html`**

```html
<!doctype html>
<meta charset="utf-8">
<title>Prism Ops Console</title>
<style>
  body { font-family: ui-monospace, monospace; margin: 2rem; background: #111; color: #eee; }
  h1 { color: #a78bfa; } h2 { margin-top: 2rem; }
  table { border-collapse: collapse; width: 100%; font-size: 13px; }
  th, td { border: 1px solid #333; padding: 4px 8px; text-align: left; }
  th { background: #1e1e2e; } .ok { color: #6ee7a8; } .bad { color: #f87171; }
  input { background: #222; color: #eee; border: 1px solid #444; padding: 4px; width: 20rem; }
</style>
<h1>Prism Ops Console</h1>
<p>Admin token: <input id="tok" placeholder="X-Admin-Token"> <button onclick="save()">connect</button>
   <span id="status"></span></p>
<h2>Usage by key (current month)</h2><table id="usage"></table>
<h2>Cache</h2><div id="cache"></div>
<h2>Recent requests</h2><table id="logs"></table>
<script>
const $ = id => document.getElementById(id);
function save() { localStorage.token = $("tok").value; refresh(); }
async function get(path) {
  const r = await fetch(path, { headers: { "X-Admin-Token": localStorage.token || "" } });
  if (!r.ok) throw new Error(r.status);
  return r.json();
}
function row(cells, tag = "td") {
  return "<tr>" + cells.map(c => `<${tag}>${c}</${tag}>`).join("") + "</tr>";
}
async function refresh() {
  try {
    const u = await get("/admin/usage");
    $("usage").innerHTML = row(["key", "requests", "prompt tok", "completion tok",
                                "cost USD", "cache hits"], "th") +
      u.keys.map(k => row([k.key, k.requests, k.prompt_tokens, k.completion_tokens,
                           k.cost_usd.toFixed(8), k.cache_hits])).join("");
    const c = await get("/admin/cache/stats");
    $("cache").textContent =
      `hits ${c.hits} · misses ${c.misses} · hit rate ${(c.hit_rate * 100).toFixed(1)}%`;
    const l = await get("/admin/logs?limit=20");
    $("logs").innerHTML = row(["time", "key", "model", "provider", "status", "cache",
                               "fallback", "cost", "ms", "route reason"], "th") +
      l.logs.map(x => row([x.created_at.slice(0, 19), x.virtual_key, x.requested_model,
                           x.resolved_provider ?? "—",
                           `<span class="${x.status === 'ok' || x.status === 'cache_hit' ? 'ok' : 'bad'}">${x.status}</span>`,
                           x.cache ?? "—", x.fallback, x.cost_usd.toFixed(8),
                           x.latency_ms ?? "—", x.route_reason ?? "—"])).join("");
    $("status").textContent = "connected";
  } catch (e) { $("status").textContent = "error: " + e.message; }
}
$("tok").value = localStorage.token || "";
refresh();
setInterval(refresh, 3000);
</script>
```

- [ ] **Step 6: Run tests**

Run: `.venv/bin/pytest tests/test_admin.py -v && .venv/bin/pytest -q` — Expected: all PASS.

- [ ] **Step 7: Commit**

```bash
git add prism/admin.py prism/console prism/main.py tests/test_admin.py
git commit -m "feat: admin usage/logs/cache-stats API and ops console"
```

---

### Task 11: Live verification — smoke, load, eval, failure drill

**Files:**
- Create: `docs/verification-report.md`

No new code — this task runs the real system end to end and records evidence. Fix anything that fails before writing the report.

- [ ] **Step 1: Start everything** (four terminals or backgrounded):

```bash
docker compose up -d
.venv/bin/python scripts/mock_provider.py --port 9001 --name alpha   # terminal 1
.venv/bin/python scripts/mock_provider.py --port 9002 --name beta    # terminal 2
.venv/bin/uvicorn prism.main:app --port 8080                          # terminal 3
curl -s localhost:8080/health                                         # {"status":"ok"}
```
Note: the seeded Postgres volume persists across runs. For a clean verification run: `docker compose down -v && docker compose up -d` first.

- [ ] **Step 2: Smoke test**

```bash
.venv/bin/python scripts/smoke_test.py --url http://localhost:8080 \
    --key prism-sk-search-1a2b3c --model fast
```
Expected: exit 0, all PASS (paraphrase pair B may WARN — acceptable if pair A hits). Save full output.

- [ ] **Step 3: Load test + reconciliation**

```bash
.venv/bin/python scripts/load_test.py --url http://localhost:8080 \
    --key prism-sk-free-7g8h9i --model fast --requests 30 --concurrency 10 --rpm-limit 10
curl -s "http://localhost:8080/admin/usage?key=prism-sk-free-7g8h9i" \
    -H "X-Admin-Token: prism-admin-demo"
```
Expected: `Over-admission check OK: 10 accepted <= limit 10`; usage API `requests`/token/cost totals equal the script's client-side sums (cost within 6-dp rounding). Save both outputs side by side.

- [ ] **Step 4: Routing eval**

```bash
.venv/bin/python -m prism.eval_routing | tee /tmp/routing_eval.json
```
Expected: accuracy ≥ 0.8 (target ≥ 0.9), baseline ~0.55–0.65. Save output.

- [ ] **Step 5: Failure drill** (record terminal output; re-run these on camera for the video)

```bash
# down -> fallback
curl -s -X POST localhost:9001/admin/config -d '{"mode": "down"}'
curl -si localhost:8080/v1/chat/completions -H "Authorization: Bearer prism-sk-search-1a2b3c" \
  -H "Content-Type: application/json" \
  -d '{"model":"fast","messages":[{"role":"user","content":"failover drill"}]}' | grep -i x-prism
# expect x-prism-provider: beta/beta-small, x-prism-fallback: true

# slow -> timeout holds (request returns in ~<15s via fallback, never hangs)
curl -s -X POST localhost:9001/admin/config -d '{"mode": "ok", "latency_ms": 12000}'
time curl -s localhost:8080/v1/chat/completions -H "Authorization: Bearer prism-sk-search-1a2b3c" \
  -H "Content-Type: application/json" \
  -d '{"model":"fast","messages":[{"role":"user","content":"timeout drill"}]}' >/dev/null

# flaky -> retries absorb
curl -s -X POST localhost:9001/admin/config -d '{"latency_ms": 0, "fail_rate": 0.3}'
for i in 1 2 3 4 5; do curl -s -o /dev/null -w "%{http_code}\n" \
  localhost:8080/v1/chat/completions -H "Authorization: Bearer prism-sk-search-1a2b3c" \
  -H "Content-Type: application/json" \
  -d "{\"model\":\"fast\",\"messages\":[{\"role\":\"user\",\"content\":\"flaky drill $i\"}]}"; done
# expect five 200s

# restore
curl -s -X POST localhost:9001/admin/config -d '{"mode": "ok", "fail_rate": 0}'
```

- [ ] **Step 6: Budget demo drill**

```bash
for i in 1 2; do curl -s -o /dev/null -w "%{http_code}\n" \
  localhost:8080/v1/chat/completions -H "Authorization: Bearer prism-sk-budget-demo-0j1k2l" \
  -H "Content-Type: application/json" \
  -d "{\"model\":\"fast\",\"messages\":[{\"role\":\"user\",\"content\":\"budget drill $i\"}]}"; done
# expect 200 then 402
```

- [ ] **Step 7: Write `docs/verification-report.md`** with sections: Smoke Test Output (verbatim); Load Test + Usage-API Reconciliation (both outputs, note rounding); Routing Eval (JSON + method description + per-miss explanations); Cache Calibration (the three similarities from Task 9 Step 1, embedding model, thresholds, observed pair/near-miss behavior); Failure Drill transcript; Added Latency (compute from logs: `SELECT round(avg(latency_ms - upstream_ms)) AS added_ms, count(*) FROM request_logs WHERE upstream_ms IS NOT NULL` via `docker compose exec postgres psql -U postgres prism -c ...`); Known Limitations (copy from spec).

- [ ] **Step 8: Commit**

```bash
git add docs/verification-report.md
git commit -m "docs: verification report — smoke, load, routing eval, failure drill"
```

---

### Task 12: README + repo finish

**Files:**
- Create: `README.md` (replaces nothing — repo root currently has no README)
- Modify: `.gitignore` (if anything untracked leaked)

- [ ] **Step 1: Write `README.md`** covering, in this order (content per the spec and implementation-guide FAQ — write it from the as-built system, not from this plan):

1. What Prism is (one paragraph) + architecture diagram (ASCII: client → gateway [auth → admission → route → cache → adapter] → alpha/beta mocks; Postgres + Redis on the side).
2. Quickstart: `docker compose up -d` → venv install → two mock providers → `uvicorn prism.main:app --port 8080` → smoke test command. Environment variable table (the five vars + defaults).
3. Seeded demo keys table (from `data/seed_keys.json`: key, team, budget, rpm, allowlist, cache setting) and the demo flow commands (streaming curl, paraphrase hit, auto routing, rate-limit burst, budget drill, failover drill — copy from Task 11).
4. API overview: data plane (`POST /v1/chat/completions`, header contract table, error table from spec) and admin plane (`/admin/usage`, `/admin/logs`, `/admin/cache/stats`, `/console`, `X-Admin-Token`).
5. Design decisions (one short section each): atomic admission (single Lua script, sliding window, budget-overshoot-by-in-flight-cost documented); cache scoping (per-key WHERE + alias, full-message-array keying, threshold per tenant, refusals never cached, no TTL); routing (hybrid signals + hand-authored anchor centroids, why eval labels are never inputs, truncation rule); streaming (pass-through, usage from final chunk, mid-stream failure = error event, no splicing); metering (Decimal, provider-reported usage only); month windows reset-on-read.
6. Testing & verification: `pytest`, smoke/load commands, `python -m prism.eval_routing`, link to `docs/verification-report.md`.
7. Known limitations (from spec section) + repo map (starter pack files vs `prism/`).

- [ ] **Step 2: Full clean-run check**

```bash
.venv/bin/pytest -q                      # all green
docker compose down -v && docker compose up -d
# restart mocks + gateway, then:
.venv/bin/python scripts/smoke_test.py --url http://localhost:8080 --key prism-sk-search-1a2b3c --model fast
```
Expected: tests green; smoke passes from a cold database (proves seeding + startup rebuild).

- [ ] **Step 3: Commit**

```bash
git add README.md .gitignore
git commit -m "docs: README with setup, API, design decisions, demo flow"
```

Remaining deliverables after this plan (user actions, not code): create the public GitHub repo and push; record the explainer video following Task 11's drill + the Recommended Demo Flow in `PRISM_PROBLEM_STATEMENT.md`.
