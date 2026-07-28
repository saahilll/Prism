import re
import secrets
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Optional

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import FileResponse

from prism.db import current_month

_CONSOLE = Path(__file__).parent / "console" / "dist" / "index.html"
_TEAM_RE = re.compile(r"^[a-z0-9-]{1,32}$")
_MUTABLE = {"monthly_budget_usd", "rpm_limit", "model_allowlist",
            "cache_enabled", "cache_similarity_threshold", "status"}


def _valid_models(settings) -> set:
    return set(settings.aliases) | set(settings.pricing) | {"auto"}


def _key_row(row) -> dict:
    threshold = row["cache_similarity_threshold"]
    return {
        "virtual_key": row["virtual_key"], "team": row["team"],
        "monthly_budget_usd": float(row["monthly_budget_usd"]),
        "rpm_limit": row["rpm_limit"],
        "model_allowlist": list(row["model_allowlist"]),
        "cache_enabled": row["cache_enabled"],
        "cache_similarity_threshold": round(threshold, 6) if threshold is not None else None,
        "status": row["status"], "created_at": str(row["created_at"]),
        "month_requests": row["month_requests"] if "month_requests" in row else 0,
        "month_cost_usd": float(row["month_cost_usd"]) if "month_cost_usd" in row else 0.0,
    }


def _validate_fields(body: dict, settings, *, extra_allowed=frozenset()) -> dict:
    """Validate mutable tenant fields → dict of column: value. 422 on any problem."""
    if not isinstance(body, dict):
        raise HTTPException(422, "request body must be a JSON object")
    unknown = set(body) - _MUTABLE - extra_allowed
    if unknown:
        raise HTTPException(422, f"unknown fields: {', '.join(sorted(unknown))}")
    out = {}
    if "monthly_budget_usd" in body:
        if isinstance(body["monthly_budget_usd"], bool):
            raise HTTPException(422, "'monthly_budget_usd' must be a number")
        try:
            budget = Decimal(str(body["monthly_budget_usd"]))
        except (InvalidOperation, TypeError):
            raise HTTPException(422, "'monthly_budget_usd' must be a number")
        if budget < 0:
            raise HTTPException(422, "'monthly_budget_usd' must be >= 0")
        out["monthly_budget_usd"] = budget
    if "rpm_limit" in body:
        if (isinstance(body["rpm_limit"], bool) or not isinstance(body["rpm_limit"], int)
                or body["rpm_limit"] < 1):
            raise HTTPException(422, "'rpm_limit' must be an integer >= 1")
        out["rpm_limit"] = body["rpm_limit"]
    if "model_allowlist" in body:
        allow = body["model_allowlist"]
        valid = _valid_models(settings)
        if (not isinstance(allow, list) or not allow
                or not all(isinstance(m, str) for m in allow)):
            raise HTTPException(422, "'model_allowlist' must be a non-empty list of strings")
        bad = [m for m in allow if m not in valid]
        if bad:
            raise HTTPException(
                422, f"unknown models: {', '.join(bad)} (valid: {', '.join(sorted(valid))})")
        out["model_allowlist"] = allow
    if "cache_enabled" in body:
        if not isinstance(body["cache_enabled"], bool):
            raise HTTPException(422, "'cache_enabled' must be a boolean")
        out["cache_enabled"] = body["cache_enabled"]
    if "cache_similarity_threshold" in body:
        thr = body["cache_similarity_threshold"]
        if thr is not None and (isinstance(thr, bool) or not isinstance(thr, (int, float))
                                 or not 0 < thr <= 1):
            raise HTTPException(422, "'cache_similarity_threshold' must be in (0, 1]")
        out["cache_similarity_threshold"] = thr
    if "status" in body:
        if body["status"] not in ("active", "disabled"):
            raise HTTPException(422, "'status' must be 'active' or 'disabled'")
        out["status"] = body["status"]
    return out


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

    @router.get("/admin/usage/daily")
    async def usage_daily(request: Request, days: int = 30, key: Optional[str] = None):
        _check(request)
        days = max(1, min(days, 90))
        start = datetime.now(timezone.utc).date() - timedelta(days=days - 1)
        q = """SELECT created_at::date AS day, count(*) AS requests,
                      coalesce(sum(cost_usd), 0)::float8 AS cost_usd,
                      count(*) FILTER (WHERE status = 'cache_hit') AS cache_hits
               FROM request_logs
               WHERE status IN ('ok', 'cache_hit') AND created_at >= $1 {}
               GROUP BY 1 ORDER BY 1"""
        pool = request.app.state.pool
        if key:
            rows = await pool.fetch(q.format("AND virtual_key = $2"), start, key)
        else:
            rows = await pool.fetch(q.format(""), start)
        return {"days": [{"day": str(r["day"]), "requests": r["requests"],
                          "cost_usd": r["cost_usd"], "cache_hits": r["cache_hits"]}
                         for r in rows]}

    @router.get("/admin/logs")
    async def logs(request: Request, key: Optional[str] = None, limit: int = 50):
        _check(request)
        limit = max(1, min(limit, 500))
        pool = request.app.state.pool
        q = """SELECT request_id::text, virtual_key, requested_model, resolved_provider,
                      resolved_model, status, prompt_tokens, completion_tokens,
                      cost_usd::float8 AS cost_usd, cache, fallback, route_reason,
                      retries, latency_ms, upstream_ms, created_at::text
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

    _KEYS_SQL = """SELECT t.*, coalesce(u.requests, 0) AS month_requests,
                          coalesce(u.cost_usd, 0) AS month_cost_usd
                   FROM tenants t
                   LEFT JOIN usage_monthly u
                     ON u.virtual_key = t.virtual_key AND u.month = $1"""

    @router.get("/admin/models")
    async def models(request: Request):
        _check(request)
        return {"models": sorted(_valid_models(request.app.state.settings))}

    @router.get("/admin/keys")
    async def list_keys(request: Request):
        _check(request)
        rows = await request.app.state.pool.fetch(
            _KEYS_SQL + " ORDER BY t.created_at", current_month())
        return {"keys": [_key_row(r) for r in rows]}

    @router.post("/admin/keys", status_code=201)
    async def create_key(request: Request):
        _check(request)
        try:
            body = await request.json()
        except Exception:
            raise HTTPException(422, "request body must be valid JSON")
        team = body.get("team") if isinstance(body, dict) else None
        if not isinstance(team, str) or not _TEAM_RE.fullmatch(team):
            raise HTTPException(422, "'team' is required and must match [a-z0-9-]{1,32}")
        if "status" in body:
            raise HTTPException(422, "unknown fields: status")
        fields = _validate_fields(body, request.app.state.settings, extra_allowed={"team"})
        cache_enabled = fields.get("cache_enabled", False)
        threshold = fields.get("cache_similarity_threshold")
        if cache_enabled and threshold is None:
            threshold = 0.9
        virtual_key = f"prism-sk-{team}-{secrets.token_hex(4)}"
        row = await request.app.state.pool.fetchrow(
            """INSERT INTO tenants (virtual_key, team, monthly_budget_usd, rpm_limit,
                   model_allowlist, cache_enabled, cache_similarity_threshold, status)
               VALUES ($1,$2,$3,$4,$5,$6,$7,'active') RETURNING *""",
            virtual_key, team,
            fields.get("monthly_budget_usd", Decimal("10")),
            fields.get("rpm_limit", 60),
            fields.get("model_allowlist", ["fast"]),
            cache_enabled, threshold)
        return _key_row(row)

    async def _load_key(request: Request, key: str):
        row = await request.app.state.pool.fetchrow(
            "SELECT * FROM tenants WHERE virtual_key=$1", key)
        if row is None:
            raise HTTPException(404, f"unknown key '{key}'")
        return row

    @router.patch("/admin/keys/{key}")
    async def patch_key(request: Request, key: str):
        _check(request)
        current = await _load_key(request, key)
        try:
            body = await request.json()
        except Exception:
            raise HTTPException(422, "request body must be valid JSON")
        fields = _validate_fields(body, request.app.state.settings)
        merged = {**dict(current), **fields}
        if merged["cache_enabled"] and merged["cache_similarity_threshold"] is None:
            merged["cache_similarity_threshold"] = 0.9
        pool = request.app.state.pool
        await pool.execute(
            """UPDATE tenants SET monthly_budget_usd=$2, rpm_limit=$3, model_allowlist=$4,
                   cache_enabled=$5, cache_similarity_threshold=$6, status=$7
               WHERE virtual_key=$1""",
            key, merged["monthly_budget_usd"], merged["rpm_limit"],
            list(merged["model_allowlist"]), merged["cache_enabled"],
            merged["cache_similarity_threshold"], merged["status"])
        row = await pool.fetchrow(_KEYS_SQL + " WHERE t.virtual_key=$2", current_month(), key)
        return _key_row(row)

    @router.delete("/admin/keys/{key}")
    async def delete_key(request: Request, key: str):
        _check(request)
        await _load_key(request, key)
        await request.app.state.pool.execute(
            "UPDATE tenants SET status='disabled' WHERE virtual_key=$1", key)
        return {"virtual_key": key, "status": "disabled"}

    @router.get("/console")
    async def console():
        return FileResponse(_CONSOLE)

    return router
