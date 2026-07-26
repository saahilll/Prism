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


async def test_cache_hit_records_served_tokens(client, pool):
    await ask(client, "What is a dead letter queue?")
    await ask(client, "What is a dead letter queue?")
    row = await pool.fetchrow(
        "SELECT prompt_tokens, completion_tokens, cost_usd FROM request_logs WHERE status='cache_hit'")
    assert row["prompt_tokens"] > 0 and row["completion_tokens"] > 0
    assert row["cost_usd"] == 0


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


async def test_store_tolerates_malformed_choices(pool, embedder):
    from prism.cache import SemanticCache
    cache = SemanticCache(embedder)
    emb = cache.embed_messages([{"role": "user", "content": "malformed choices probe"}])
    await cache.store(pool, "prism-sk-search-1a2b3c", "fast",
                      [{"role": "user", "content": "malformed choices probe"}],
                      emb, {"choices": []}, "alpha/alpha-small")
