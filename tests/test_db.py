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
