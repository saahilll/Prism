import uuid
from decimal import Decimal

from prism.db import current_month, month_spend

# Atomic check-and-reserve: sliding-window RPM (ZSET of request timestamps) then
# budget, with RPM rollback on budget rejection. Single script = no read-then-write
# race anywhere. Sliding window (not a fixed epoch-minute bucket) so a burst that
# straddles a minute boundary still can't admit more than `limit` in any 60s span.
_LUA = """
local t = redis.call('TIME')
local now_ms = t[1] * 1000 + math.floor(t[2] / 1000)
redis.call('ZREMRANGEBYSCORE', KEYS[1], 0, now_ms - 60000)
if redis.call('ZCARD', KEYS[1]) >= tonumber(ARGV[1]) then
  return 'rate_limited'
end
redis.call('ZADD', KEYS[1], now_ms, ARGV[3])
redis.call('PEXPIRE', KEYS[1], 120000)
local spend = tonumber(redis.call('GET', KEYS[2]) or '0')
if spend >= tonumber(ARGV[2]) then
  redis.call('ZREM', KEYS[1], ARGV[3])
  return 'budget_exceeded'
end
return 'ok'
"""

_SPEND_TTL_MS = 40 * 24 * 3600 * 1000  # ~40 days: outlives the month, then expires


class Admission:
    def __init__(self, redis):
        self._redis = redis
        self._script = redis.register_script(_LUA)

    @staticmethod
    def _spend_key(virtual_key: str) -> str:
        return f"spend:{virtual_key}:{current_month()}"

    async def reserve(self, virtual_key: str, rpm_limit: int, budget: Decimal) -> str:
        result = await self._script(
            keys=[f"rpm:{virtual_key}", self._spend_key(virtual_key)],
            args=[rpm_limit, str(budget), uuid.uuid4().hex],
        )
        return result if isinstance(result, str) else result.decode()

    async def record_spend(self, virtual_key: str, cost: Decimal):
        if cost:
            key = self._spend_key(virtual_key)
            await self._redis.incrbyfloat(key, float(cost))
            await self._redis.pexpire(key, _SPEND_TTL_MS)

    async def rebuild(self, pool):
        for key, spent in (await month_spend(pool, current_month())).items():
            k = f"spend:{key}:{current_month()}"
            await self._redis.set(k, str(spent), px=_SPEND_TTL_MS)
