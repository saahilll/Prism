import pytest
import httpx

from prism.config import ProviderCfg, RetryCfg
from prism.providers import ChainResult, FakeProvider, UpstreamError, OpenAIHTTPProvider, call_chain, open_stream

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


async def test_timeout_skips_to_next_provider():
    alpha = FakeProvider("alpha", script=["timeout"])
    beta = FakeProvider("beta")
    resp, meta = await call_chain(["alpha-small", "beta-small"],
                                  providers(alpha=alpha, beta=beta),
                                  {"messages": [{"role": "user", "content": "x"}]}, FAST_RETRY)
    assert meta.fallback is True and len(alpha.calls) == 1


async def test_open_stream_fails_over_before_first_byte():
    alpha, beta = FakeProvider("alpha", script=["503"]), FakeProvider("beta")
    first, gen, meta = await open_stream(["alpha-small", "beta-small"],
                                         providers(alpha=alpha, beta=beta),
                                         {"messages": [{"role": "user", "content": "x"}]}, FAST_RETRY)
    assert first.startswith("data: ")
    assert meta.fallback is True
    lines = [line async for line in gen]
    assert lines[-1] == "data: [DONE]"


async def test_http_stream_transport_error_becomes_upstream_error():
    client = httpx.AsyncClient(timeout=httpx.Timeout(1.0, connect=0.2))
    prov = OpenAIHTTPProvider(ProviderCfg("dead", "http://127.0.0.1:9/v1", "k"), client)
    with pytest.raises(UpstreamError):
        async for _ in prov.stream("dead-small", {"messages": [{"role": "user", "content": "x"}]}):
            break
    await client.aclose()
