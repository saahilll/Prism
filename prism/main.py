import time
import uuid
from contextlib import asynccontextmanager
from decimal import Decimal

import httpx
import redis.asyncio as aioredis
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from prism import errors
from prism.admission import Admission
from prism.config import load_settings
from prism.db import init_pool, record_request, seed_tenants, fetch_tenant
from prism.errors import PrismError, error_body
from prism.metering import compute_cost, format_cost
from prism.providers import OpenAIHTTPProvider, UpstreamError, call_chain

UPSTREAM_TIMEOUT = httpx.Timeout(10.0, connect=3.0)


def _default_providers(settings, client):
    return {name: OpenAIHTTPProvider(cfg, client) for name, cfg in settings.providers.items()}


def _get_provider(app_state):
    """callable(model) -> Provider, keyed via settings.provider_for_model. Reused by Task 7."""
    s = app_state.settings
    return lambda model: app_state.providers[s.provider_for_model(model).name]


def create_app(settings=None, provider_factory=None, embedder=None) -> FastAPI:
    @asynccontextmanager
    async def lifespan(app: FastAPI):
        s = settings or load_settings()
        app.state.settings = s
        app.state.pool = await init_pool(s.database_url)
        await seed_tenants(app.state.pool, s.tenants)
        app.state.redis = aioredis.from_url(s.redis_url, decode_responses=True)
        app.state.admission = Admission(app.state.redis)
        await app.state.admission.rebuild(app.state.pool)
        app.state.client = httpx.AsyncClient(timeout=UPSTREAM_TIMEOUT)
        factory = provider_factory or _default_providers
        app.state.providers = factory(s, app.state.client)
        from prism.embeddings import Embedder
        from prism.routing import Router
        emb = embedder or Embedder()
        app.state.embedder = emb
        app.state.router = Router(emb)
        from prism.cache import SemanticCache
        app.state.cache = SemanticCache(emb)
        yield
        await app.state.client.aclose()
        await app.state.redis.aclose()
        await app.state.pool.close()

    app = FastAPI(title="Prism", lifespan=lifespan)
    from prism.admin import build_admin_router
    app.include_router(build_admin_router())

    from pathlib import Path

    from starlette.staticfiles import StaticFiles

    assets = Path(__file__).parent / "console" / "dist" / "assets"
    app.mount("/console/assets", StaticFiles(directory=str(assets), check_dir=False),
              name="console-assets")

    @app.get("/health")
    async def health():
        await app.state.pool.fetchval("SELECT 1")
        await app.state.redis.ping()
        return {"status": "ok"}

    @app.post("/v1/chat/completions")
    async def chat_completions(request: Request):
        state = request.app.state
        s = state.settings
        t0 = time.monotonic()
        request_id = str(uuid.uuid4())
        virtual_key = ""
        requested_model = None
        route_reason = None

        def elapsed_ms():
            return int((time.monotonic() - t0) * 1000)

        try:
            auth = request.headers.get("authorization", "")
            virtual_key = auth.removeprefix("Bearer ").strip() if auth.startswith("Bearer ") else ""
            tenant = await fetch_tenant(state.pool, virtual_key) if virtual_key else None
            if tenant is None or tenant.status != "active":
                raise errors.auth_error()

            try:
                body = await request.json()
            except Exception:
                raise errors.invalid_request("Request body is not valid JSON")

            if not isinstance(body, dict):
                raise errors.invalid_request("Request body must be a JSON object")
            model_value = body.get("model")
            if not isinstance(model_value, str) or not model_value:
                raise errors.invalid_request("'model' must be a non-empty string")
            requested_model = model_value
            messages = body.get("messages")
            if not isinstance(messages, list) or not messages:
                raise errors.invalid_request("'messages' must be a non-empty list")

            is_auto = requested_model == "auto"
            if not is_auto and s.chain_for(requested_model) is None:
                raise errors.not_found(requested_model)
            if requested_model not in tenant.model_allowlist:
                raise errors.model_not_allowed(requested_model)

            verdict = await state.admission.reserve(
                virtual_key, tenant.rpm_limit, tenant.monthly_budget_usd)
            if verdict == "rate_limited":
                raise errors.rate_limited()
            if verdict == "budget_exceeded":
                raise errors.budget_exceeded(tenant.monthly_budget_usd)

            if is_auto:
                if state.router is None:
                    raise errors.not_found("auto")
                tier, route_reason = state.router.classify(messages)
                effective_alias = tier
            else:
                effective_alias = requested_model
            chain = s.chain_for(effective_alias)

            get_provider = _get_provider(state)

            # --- semantic cache (installed in Task 9; None until then) ---
            cached = None
            embedding = None
            if state.cache is not None and tenant.cache_enabled:
                embedding = state.cache.embed_messages(messages)
                cached = await state.cache.lookup(
                    state.pool, virtual_key, effective_alias, embedding,
                    tenant.cache_similarity_threshold)
            if cached is not None:
                cache_usage = cached["response_json"].get("usage") or {}
                await record_request(
                    state.pool, request_id=request_id, virtual_key=virtual_key,
                    requested_model=requested_model, resolved_provider=None,
                    resolved_model=None, status="cache_hit", cache="hit",
                    prompt_tokens=int(cache_usage.get("prompt_tokens") or 0),
                    completion_tokens=int(cache_usage.get("completion_tokens") or 0),
                    route_reason=route_reason, latency_ms=elapsed_ms())
                headers = {"x-prism-provider": cached["provider_model"],
                           "x-prism-cache": "hit", "x-prism-fallback": "false",
                           "x-prism-cost-usd": "0"}
                if body.get("stream"):
                    from prism.streaming import replay_cached_stream
                    return replay_cached_stream(cached["response_json"], headers)
                return JSONResponse(cached["response_json"], headers=headers)

            if body.get("stream"):
                from prism.streaming import stream_response  # Task 7
                return await stream_response(
                    state, tenant, body, chain, get_provider, request_id,
                    requested_model, route_reason, effective_alias, embedding, t0)

            upstream_t0 = time.monotonic()
            try:
                resp, meta = await call_chain(chain, get_provider, body, s.retry)
            except UpstreamError as e:
                raise errors.upstream_error(e.message)
            upstream_ms = int((time.monotonic() - upstream_t0) * 1000)

            usage = resp.get("usage") or {}
            pt, ct = int(usage.get("prompt_tokens") or 0), int(usage.get("completion_tokens") or 0)
            cost = compute_cost(meta.model, pt, ct, s.pricing)
            await state.admission.record_spend(virtual_key, cost)
            provider_model = f"{meta.provider_name}/{meta.model}"
            await record_request(
                state.pool, request_id=request_id, virtual_key=virtual_key,
                requested_model=requested_model, resolved_provider=meta.provider_name,
                resolved_model=meta.model, status="ok", prompt_tokens=pt,
                completion_tokens=ct, cost_usd=cost, cache="miss",
                fallback=meta.fallback, route_reason=route_reason,
                retries=meta.retries, latency_ms=elapsed_ms(), upstream_ms=upstream_ms)

            if state.cache is not None and tenant.cache_enabled and embedding is not None:
                await state.cache.store(state.pool, virtual_key, effective_alias,
                                        messages, embedding, resp, provider_model)

            return JSONResponse(resp, headers={
                "x-prism-provider": provider_model,
                "x-prism-cache": "miss",
                "x-prism-fallback": "true" if meta.fallback else "false",
                "x-prism-cost-usd": format_cost(cost),
            })

        except PrismError as e:
            await record_request(
                state.pool, request_id=request_id, virtual_key=virtual_key or "(unknown)",
                requested_model=requested_model, resolved_provider=None, resolved_model=None,
                status=e.log_status, route_reason=route_reason, latency_ms=elapsed_ms())
            return JSONResponse(error_body(e), status_code=e.status, headers={
                "x-prism-cache": "miss", "x-prism-fallback": "false", "x-prism-cost-usd": "0"})

    return app


app = create_app()
