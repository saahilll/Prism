import asyncio
import json
import time
import uuid
from dataclasses import dataclass

import httpx


class UpstreamError(Exception):
    def __init__(self, provider: str, status, message: str):
        super().__init__(f"{provider}: {status} {message}")
        self.provider = provider
        self.status = status
        self.message = message

    @property
    def transient(self) -> bool:
        return self.status is None or self.status >= 500 or self.status == 429

    @property
    def skip_provider(self) -> bool:
        return self.status in (429, 503) or self.status is None


@dataclass
class ChainResult:
    provider_name: str
    model: str
    retries: int
    fallback: bool


class OpenAIHTTPProvider:
    def __init__(self, cfg, client: httpx.AsyncClient):
        self.name = cfg.name
        self._base = cfg.base_url.rstrip("/")
        self._headers = {"Authorization": f"Bearer {cfg.api_key}"}
        self._client = client

    async def complete(self, model: str, body: dict) -> dict:
        try:
            r = await self._client.post(f"{self._base}/chat/completions",
                                        json={**body, "model": model}, headers=self._headers)
        except httpx.TimeoutException:
            raise UpstreamError(self.name, None, "timeout")
        except httpx.HTTPError as e:
            raise UpstreamError(self.name, None, str(e))
        if r.status_code != 200:
            raise UpstreamError(self.name, r.status_code, r.text[:200])
        return r.json()

    async def stream(self, model: str, body: dict):
        try:
            async with self._client.stream(
                "POST", f"{self._base}/chat/completions",
                json={**body, "model": model}, headers=self._headers,
            ) as r:
                if r.status_code != 200:
                    text = (await r.aread()).decode(errors="replace")[:200]
                    raise UpstreamError(self.name, r.status_code, text)
                async for line in r.aiter_lines():
                    if line:
                        yield line
        except httpx.TimeoutException:
            raise UpstreamError(self.name, None, "timeout")
        except httpx.HTTPError as e:
            raise UpstreamError(self.name, None, str(e))


def _fake_chunk(model, delta, finish=None, usage=None):
    d = {"id": "chatcmpl-fake", "object": "chat.completion.chunk", "created": int(time.time()),
         "model": model, "choices": [{"index": 0, "delta": delta, "finish_reason": finish}]}
    if usage:
        d["usage"] = usage
    return "data: " + json.dumps(d)


class FakeProvider:
    """In-process provider for tests. Script actions: ok|503|500|429|timeout."""

    def __init__(self, name, script=None, reply="fake reply for testing purposes",
                 stream_midfail=False):
        self.name = name
        self.script = list(script or [])
        self.reply = reply
        self.stream_midfail = stream_midfail
        self.calls = []

    def _act(self):
        action = self.script.pop(0) if self.script else "ok"
        if action == "503":
            raise UpstreamError(self.name, 503, "down (injected)")
        if action == "500":
            raise UpstreamError(self.name, 500, "boom (injected)")
        if action == "429":
            raise UpstreamError(self.name, 429, "rate limited (injected)")
        if action == "timeout":
            raise UpstreamError(self.name, None, "timeout (injected)")

    def _usage(self, body):
        pt = sum(len(str(m.get("content", "")).split()) for m in body.get("messages", []))
        ct = len(self.reply.split())
        return {"prompt_tokens": pt, "completion_tokens": ct, "total_tokens": pt + ct}

    async def complete(self, model, body):
        self.calls.append(("complete", model))
        self._act()
        return {"id": f"chatcmpl-{uuid.uuid4().hex[:8]}", "object": "chat.completion",
                "created": int(time.time()), "model": model,
                "choices": [{"index": 0, "message": {"role": "assistant", "content": self.reply},
                             "finish_reason": "stop"}],
                "usage": self._usage(body)}

    async def stream(self, model, body):
        self.calls.append(("stream", model))
        self._act()
        yield _fake_chunk(model, {"role": "assistant", "content": ""})
        for i, word in enumerate(self.reply.split()):
            if self.stream_midfail and i == 2:
                raise UpstreamError(self.name, 500, "died mid-stream (injected)")
            yield _fake_chunk(model, {"content": word + " "})
        yield _fake_chunk(model, {}, finish="stop", usage=self._usage(body))
        yield "data: [DONE]"


async def _walk(chain, get_provider, retry, attempt_fn):
    """Shared chain walk. attempt_fn(provider, model) -> result; UpstreamError drives policy."""
    retries = 0
    last_err = None
    for i, model in enumerate(chain):
        provider = get_provider(model)
        backoff = retry.initial_backoff_ms / 1000
        for attempt in range(retry.max_attempts):
            try:
                result = await attempt_fn(provider, model)
                return result, ChainResult(provider.name, model, retries, i > 0)
            except UpstreamError as e:
                last_err = e
                if not e.transient:
                    raise
                if e.skip_provider:
                    break  # down/rate-limited: straight to next provider, no retries
                retries += 1
                if attempt < retry.max_attempts - 1:
                    await asyncio.sleep(backoff)
                    backoff *= retry.backoff_multiplier
    raise last_err


async def call_chain(chain, get_provider, body, retry):
    async def attempt(provider, model):
        return await provider.complete(model, body)
    return await _walk(chain, get_provider, retry, attempt)


async def open_stream(chain, get_provider, body, retry):
    async def attempt(provider, model):
        gen = provider.stream(model, body)
        first = await gen.__anext__()
        return first, gen
    (first, gen), meta = await _walk(chain, get_provider, retry, attempt)
    return first, gen, meta
