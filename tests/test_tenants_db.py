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
