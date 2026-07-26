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
