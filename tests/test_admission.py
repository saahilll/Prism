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
