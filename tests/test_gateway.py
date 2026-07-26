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


async def test_non_dict_body_400_and_logged(client, pool):
    r = await client.post("/v1/chat/completions", json=["not", "a", "dict"],
                          headers=auth_headers(RESEARCH))
    assert r.status_code == 400
    assert r.json()["error"]["type"] == "invalid_request_error"
    assert await pool.fetchval(
        "SELECT count(*) FROM request_logs WHERE status='rejected_malformed'") == 1


async def test_non_string_model_400(client):
    r = await client.post("/v1/chat/completions",
                          json={"model": ["fast"], "messages": [{"role": "user", "content": "x"}]},
                          headers=auth_headers(RESEARCH))
    assert r.status_code == 400


async def test_null_usage_fields_tolerated(client, fakes):
    orig = fakes["alpha"].complete

    async def null_usage_complete(model, body):
        resp = await orig(model, body)
        resp["usage"] = {"prompt_tokens": None, "completion_tokens": None, "total_tokens": None}
        return resp

    fakes["alpha"].complete = null_usage_complete
    r = await client.post("/v1/chat/completions", json=chat_body(),
                          headers=auth_headers(RESEARCH))
    assert r.status_code == 200
    assert r.headers["x-prism-cost-usd"] == "0"


async def test_auto_routes_and_logs_reason(client, pool):
    r = await client.post("/v1/chat/completions",
                          json=chat_body(model="auto",
                                         content="Prove that the square root of 2 is irrational."),
                          headers=auth_headers(RESEARCH))
    assert r.status_code == 200
    assert r.headers["x-prism-provider"] == "alpha/alpha-large"   # smart tier
    reason = await pool.fetchval("SELECT route_reason FROM request_logs WHERE status='ok'")
    assert reason and "tier=smart" in reason
