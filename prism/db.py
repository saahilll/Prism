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
