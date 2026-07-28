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
    assert (await create(client, rpm_limit=True)).status_code == 422
    assert (await create(client, cache_similarity_threshold=True)).status_code == 422
    assert (await create(client, monthly_budget_usd=True)).status_code == 422


async def test_create_rejects_status(client):
    assert (await create(client, status="disabled")).status_code == 422


async def test_cache_enabled_defaults_threshold(client):
    row = (await create(client, cache_enabled=True)).json()
    assert row["cache_enabled"] is True and row["cache_similarity_threshold"] == 0.9


async def test_custom_threshold_preserved(client):
    row = (await create(client, cache_enabled=True, cache_similarity_threshold=0.87)).json()
    assert row["cache_similarity_threshold"] == 0.87
    # verify it persists on GET /admin/keys
    listed = (await client.get("/admin/keys", headers=ADMIN)).json()["keys"]
    found = next(k for k in listed if k["virtual_key"] == row["virtual_key"])
    assert found["cache_similarity_threshold"] == 0.87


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


async def test_patch_single_field_preserves_others(client):
    created = (await create(client, monthly_budget_usd=25, rpm_limit=42,
                            model_allowlist=["fast", "smart"], cache_enabled=True,
                            cache_similarity_threshold=0.8)).json()
    key = created["virtual_key"]
    r = await client.patch(f"/admin/keys/{key}", json={"monthly_budget_usd": 77}, headers=ADMIN)
    assert r.status_code == 200
    row = r.json()
    assert row["monthly_budget_usd"] == 77
    assert row["team"] == created["team"]
    assert row["rpm_limit"] == created["rpm_limit"] == 42
    assert row["model_allowlist"] == created["model_allowlist"]
    assert row["cache_enabled"] == created["cache_enabled"] is True
    assert row["cache_similarity_threshold"] == created["cache_similarity_threshold"] == 0.8
    assert row["status"] == created["status"] == "active"


async def test_delete_soft_disables(client):
    key = (await create(client)).json()["virtual_key"]
    r = await client.delete(f"/admin/keys/{key}", headers=ADMIN)
    assert r.status_code == 200 and r.json()["status"] == "disabled"
    assert (await client.delete("/admin/keys/missing", headers=ADMIN)).status_code == 404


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


async def test_logs_clamps_negative_limit(client):
    r = await client.get("/admin/logs?limit=-1", headers=ADMIN)
    assert r.status_code == 200
