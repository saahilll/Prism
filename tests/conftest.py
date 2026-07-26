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


import httpx
from asgi_lifespan import LifespanManager

from prism.providers import FakeProvider


@pytest.fixture
def fakes():
    return {"alpha": FakeProvider("alpha"), "beta": FakeProvider("beta")}


@pytest.fixture(scope="session")
def embedder():
    from prism.embeddings import Embedder
    return Embedder()


@pytest.fixture
async def client(settings, pool, redis_client, fakes, embedder):
    """Gateway wired to fake providers; pool/redis fixtures guarantee clean state."""
    from prism.main import create_app

    app = create_app(settings=settings, provider_factory=lambda s, c: fakes, embedder=embedder)
    async with LifespanManager(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://gw") as c:
            yield c


def chat_body(model="fast", content="What is a message queue?", stream=False):
    body = {"model": model, "messages": [{"role": "user", "content": content}]}
    if stream:
        body["stream"] = True
    return body


def auth_headers(key="prism-sk-search-1a2b3c"):
    return {"Authorization": f"Bearer {key}"}
