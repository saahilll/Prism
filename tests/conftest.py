import os

import asyncpg
import pytest
import redis.asyncio as aioredis

os.environ.setdefault("DATABASE_URL", "postgresql://postgres:prism@localhost:5432/prism_test")
os.environ.setdefault("REDIS_URL", "redis://localhost:6379/1")

from prism.config import load_settings  # noqa: E402
from prism.db import init_pool  # noqa: E402


@pytest.fixture(scope="session")
def settings():
    return load_settings()


@pytest.fixture
async def pool(settings):
    admin = await asyncpg.connect("postgresql://postgres:prism@localhost:5432/prism")
    exists = await admin.fetchval("SELECT 1 FROM pg_database WHERE datname='prism_test'")
    if not exists:
        await admin.execute("CREATE DATABASE prism_test")
    await admin.close()
    p = await init_pool(settings.database_url)
    for t in ("request_logs", "usage_monthly", "cache_entries", "tenants"):
        await p.execute(f"TRUNCATE {t}")
    yield p
    await p.close()


@pytest.fixture
async def redis_client(settings):
    r = aioredis.from_url(settings.redis_url, decode_responses=True)
    await r.flushdb()
    yield r
    await r.aclose()
