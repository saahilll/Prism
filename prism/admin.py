from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Optional

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import FileResponse

_CONSOLE = Path(__file__).parent / "console" / "index.html"


def _month_bounds():
    now = datetime.now(timezone.utc)
    return date(now.year, now.month, 1), now.date() + timedelta(days=1)


def _check(request: Request):
    if request.headers.get("x-admin-token") != request.app.state.settings.admin_token:
        raise HTTPException(401, "invalid admin token")


def _parse_range(frm, to):
    start, end = _month_bounds()
    if frm:
        start = date.fromisoformat(frm)
    if to:
        end = date.fromisoformat(to) + timedelta(days=1)  # inclusive end date
    return start, end


async def _usage_row(pool, key, start, end):
    row = await pool.fetchrow(
        """SELECT count(*) AS requests,
                  coalesce(sum(prompt_tokens), 0) AS prompt_tokens,
                  coalesce(sum(completion_tokens), 0) AS completion_tokens,
                  coalesce(sum(cost_usd), 0) AS cost_usd,
                  count(*) FILTER (WHERE status = 'cache_hit') AS cache_hits
           FROM request_logs
           WHERE virtual_key = $1 AND status IN ('ok', 'cache_hit')
             AND created_at >= $2 AND created_at < $3""",
        key, start, end)
    return {"key": key, "from": str(start), "to": str(end - timedelta(days=1)),
            "requests": row["requests"], "prompt_tokens": row["prompt_tokens"],
            "completion_tokens": row["completion_tokens"],
            "cost_usd": float(row["cost_usd"]), "cache_hits": row["cache_hits"]}


def build_admin_router() -> APIRouter:
    router = APIRouter()

    @router.get("/admin/usage")
    async def usage(request: Request, key: Optional[str] = None,
                    frm: Optional[str] = Query(None, alias="from"), to: Optional[str] = None):
        _check(request)
        pool = request.app.state.pool
        start, end = _parse_range(frm, to)
        if key:
            return await _usage_row(pool, key, start, end)
        keys = [r["virtual_key"] for r in await pool.fetch(
            "SELECT virtual_key FROM tenants ORDER BY virtual_key")]
        return {"keys": [await _usage_row(pool, k, start, end) for k in keys]}

    @router.get("/admin/logs")
    async def logs(request: Request, key: Optional[str] = None, limit: int = 50):
        _check(request)
        pool = request.app.state.pool
        q = """SELECT request_id::text, virtual_key, requested_model, resolved_provider,
                      resolved_model, status, prompt_tokens, completion_tokens,
                      cost_usd::float8 AS cost_usd, cache, fallback, route_reason,
                      retries, latency_ms, created_at::text
               FROM request_logs {} ORDER BY created_at DESC LIMIT $1"""
        if key:
            rows = await pool.fetch(q.format("WHERE virtual_key = $2"), limit, key)
        else:
            rows = await pool.fetch(q.format(""), limit)
        return {"logs": [dict(r) for r in rows]}

    @router.get("/admin/cache/stats")
    async def cache_stats(request: Request):
        _check(request)
        pool = request.app.state.pool
        rows = await pool.fetch(
            """SELECT virtual_key,
                      count(*) FILTER (WHERE cache = 'hit') AS hits,
                      count(*) FILTER (WHERE cache = 'miss') AS misses
               FROM request_logs WHERE cache IS NOT NULL GROUP BY virtual_key""")
        hits = sum(r["hits"] for r in rows)
        misses = sum(r["misses"] for r in rows)
        total = hits + misses
        return {"hits": hits, "misses": misses,
                "hit_rate": round(hits / total, 3) if total else 0.0,
                "per_key": {r["virtual_key"]: {"hits": r["hits"], "misses": r["misses"]}
                            for r in rows}}

    @router.get("/console")
    async def console():
        return FileResponse(_CONSOLE)

    return router
