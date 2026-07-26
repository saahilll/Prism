import json
import time
from decimal import Decimal

from fastapi.responses import StreamingResponse
from starlette.background import BackgroundTask

from prism.db import record_request
from prism.metering import compute_cost
from prism.providers import UpstreamError, open_stream

SSE = {"Cache-Control": "no-cache", "Connection": "keep-alive"}


def _parse(line: str):
    if line.startswith("data: ") and line != "data: [DONE]":
        try:
            return json.loads(line[6:])
        except json.JSONDecodeError:
            return None
    return None


async def stream_response(state, tenant, body, chain, get_provider, request_id,
                          requested_model, route_reason, effective_alias, embedding, t0):
    s = state.settings
    upstream_t0 = time.monotonic()
    try:
        first, gen, meta = await open_stream(chain, get_provider, body, s.retry)
    except UpstreamError as e:
        from prism import errors
        raise errors.upstream_error(e.message)

    # Mutated by the generator, read by the background recorder after close.
    tally = {"usage": None, "content": [], "failed": False}

    def note(line):
        payload = _parse(line)
        if payload:
            if payload.get("usage"):
                tally["usage"] = payload["usage"]
            for choice in payload.get("choices", []):
                delta = choice.get("delta") or {}
                if delta.get("content"):
                    tally["content"].append(delta["content"])

    async def gen_out():
        note(first)
        yield f"{first}\n\n".encode()
        try:
            async for line in gen:
                note(line)
                yield f"{line}\n\n".encode()
        except UpstreamError as e:
            tally["failed"] = True
            err = {"error": {"message": f"stream failed upstream: {e.message}",
                             "type": "upstream_error", "code": "upstream_error"}}
            yield f"data: {json.dumps(err)}\n\n".encode()

    async def record():
        usage = tally["usage"] or {}
        pt = int(usage.get("prompt_tokens") or 0)
        ct = int(usage.get("completion_tokens") or 0)
        cost = compute_cost(meta.model, pt, ct, s.pricing)
        await state.admission.record_spend(tenant.virtual_key, cost)
        provider_model = f"{meta.provider_name}/{meta.model}"
        status = "upstream_error" if tally["failed"] else "ok"
        await record_request(
            state.pool, request_id=request_id, virtual_key=tenant.virtual_key,
            requested_model=requested_model, resolved_provider=meta.provider_name,
            resolved_model=meta.model, status=status, prompt_tokens=pt,
            completion_tokens=ct, cost_usd=cost, cache="miss", fallback=meta.fallback,
            route_reason=route_reason, retries=meta.retries,
            latency_ms=int((time.monotonic() - t0) * 1000),
            upstream_ms=int((time.monotonic() - upstream_t0) * 1000))
        if (status == "ok" and state.cache is not None and tenant.cache_enabled
                and embedding is not None and tally["usage"]):
            assembled = {
                "id": request_id, "object": "chat.completion", "model": meta.model,
                "choices": [{"index": 0, "finish_reason": "stop",
                             "message": {"role": "assistant",
                                         "content": "".join(tally["content"])}}],
                "usage": tally["usage"],
            }
            await state.cache.store(state.pool, tenant.virtual_key, effective_alias,
                                    body["messages"], embedding, assembled, provider_model)

    headers = {**SSE,
               "x-prism-provider": f"{meta.provider_name}/{meta.model}",
               "x-prism-cache": "miss",
               "x-prism-fallback": "true" if meta.fallback else "false"}
    return StreamingResponse(gen_out(), media_type="text/event-stream",
                             headers=headers, background=BackgroundTask(record))


def replay_cached_stream(response_json: dict, headers: dict):
    def chunk(delta, finish=None, usage=None):
        d = {"id": response_json.get("id", "chatcmpl-cached"),
             "object": "chat.completion.chunk",
             "model": response_json.get("model", ""),
             "choices": [{"index": 0, "delta": delta, "finish_reason": finish}]}
        if usage:
            d["usage"] = usage
        return f"data: {json.dumps(d)}\n\n".encode()

    content = response_json["choices"][0]["message"]["content"]

    async def gen():
        yield chunk({"role": "assistant", "content": content})
        yield chunk({}, finish="stop", usage=response_json.get("usage"))
        yield b"data: [DONE]\n\n"

    return StreamingResponse(gen(), media_type="text/event-stream",
                             headers={**SSE, **headers})
