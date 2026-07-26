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
