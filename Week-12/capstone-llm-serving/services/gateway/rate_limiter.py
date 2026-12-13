"""Per-user token bucket counted in TOKENS, not requests (Week 10, applied to LLMs).

One request can cost 50 tokens or 5,000, so the bucket is charged
input estimate + max_tokens up front (reserve), and squared with the real
count when the answer is done (settle): the unused part is refunded, and
an overrun is charged. The input estimate is characters / 4, and digits or
code tokenize far worse (Qwen splits numbers into single digits), so
without the charge a user of numbers would get several times their budget.
A request that fails or is rejected after reserving gets everything back:
users are not charged for answers they did not receive.

Storage: Redis (atomic Lua) when REDIS_URL is set, so every gateway task
shares one bucket per user; otherwise an in-memory LRU per task. Redis errors
fall back to the local bucket (fail open per task, a stated design choice).
"""
import math
import time
from collections import OrderedDict
from typing import Optional, Tuple

_LUA_TAKE = """
local cap = tonumber(ARGV[1])
local rate = tonumber(ARGV[2])
local now = tonumber(ARGV[3])
local cost = tonumber(ARGV[4])
local ttl = tonumber(ARGV[5])
local data = redis.call('HMGET', KEYS[1], 'tokens', 'ts')
local tokens = tonumber(data[1])
local ts = tonumber(data[2])
if tokens == nil then tokens = cap; ts = now end
tokens = math.min(cap, tokens + math.max(0, now - ts) * rate)
local ok = 0
if tokens >= cost then tokens = tokens - cost; ok = 1 end
redis.call('HSET', KEYS[1], 'tokens', tokens, 'ts', now)
redis.call('EXPIRE', KEYS[1], ttl)
if ok == 1 then return {1, 0} end
return {0, math.ceil((cost - tokens) / math.max(rate, 0.001))}
"""

_LUA_SETTLE = """
local cap = tonumber(ARGV[1])
local delta = tonumber(ARGV[2])
local cur = tonumber(redis.call('HGET', KEYS[1], 'tokens'))
if cur ~= nil then
  redis.call('HSET', KEYS[1], 'tokens', math.max(-cap, math.min(cap, cur + delta)))
end
return 1
"""


def estimate_tokens(text_chars: int) -> int:
    """~4 characters per token. Cheap, and right for prose; numbers and code
    tokenize worse (Qwen splits digits), which settle() corrects afterwards."""
    return max(1, int(math.ceil(text_chars / 4.0)))


class Reservation:
    __slots__ = ("user", "amount", "settled")

    def __init__(self, user: str, amount: int):
        self.user = user
        self.amount = amount
        self.settled = False


class TokenBucketRateLimiter:
    def __init__(self, tokens_per_minute: int, burst: int, max_tokens_per_request: int,
                 redis_client=None, max_local_users: int = 20000):
        self.tokens_per_minute = max(1, tokens_per_minute)
        self.refill_per_s = self.tokens_per_minute / 60.0
        # The bucket must hold at least one maximal request, or it could never pass.
        self.capacity = max(burst, max_tokens_per_request + 512)
        self.redis = redis_client
        self.max_local_users = max_local_users
        self._buckets: "OrderedDict[str, Tuple[float, float]]" = OrderedDict()
        self.total_rejected = 0
        self.total_overrun = 0          # tokens charged after the answer, beyond the reservation
        self.redis_errors = 0

    async def reserve(self, user: str, input_tokens: int, max_tokens: int) -> Tuple[Optional[Reservation], int]:
        """(reservation, 0) if allowed, else (None, retry_after_seconds)."""
        cost = int(min(self.capacity, input_tokens + max_tokens))
        if self.redis is not None:
            try:
                ok, retry = await self.redis.eval(_LUA_TAKE, 1, "rl:" + user, self.capacity,
                                                  self.refill_per_s, time.time(), cost, 180)
                if int(ok) == 1:
                    return Reservation(user, cost), 0
                self.total_rejected += 1
                return None, max(1, int(retry))
            except Exception:  # noqa: BLE001 - any Redis problem: use the local bucket
                self.redis_errors += 1

        t = time.monotonic()
        tokens, ts = self._buckets.get(user, (float(self.capacity), t))
        tokens = min(float(self.capacity), tokens + max(0.0, t - ts) * self.refill_per_s)
        if tokens >= cost:
            self._put(user, tokens - cost, t)
            return Reservation(user, cost), 0
        self._put(user, tokens, t)
        self.total_rejected += 1
        return None, max(1, int(math.ceil((cost - tokens) / self.refill_per_s)))

    async def settle(self, res: Optional[Reservation], used_tokens: int) -> int:
        """Square a reservation with what the answer really cost: refund what
        was reserved but not used, charge what was used beyond it. Returns the
        overrun charged. used_tokens=0 refunds all. A charge may take the
        bucket below zero (down to minus one bucket): the user then waits for
        the refill, exactly as if the real cost had been reserved up front."""
        if res is None or res.settled:
            return 0
        res.settled = True
        delta = res.amount - max(0, used_tokens)          # > 0: refund, < 0: charge
        if delta == 0:
            return 0
        overrun = max(0, -delta)
        self.total_overrun += overrun
        if self.redis is not None:
            try:
                await self.redis.eval(_LUA_SETTLE, 1, "rl:" + res.user, self.capacity, delta)
                return overrun
            except Exception:  # noqa: BLE001
                self.redis_errors += 1
        if res.user in self._buckets:
            tokens, ts = self._buckets[res.user]
            cap = float(self.capacity)
            self._buckets[res.user] = (max(-cap, min(cap, tokens + delta)), ts)
        return overrun

    def _put(self, user: str, tokens: float, ts: float) -> None:
        self._buckets[user] = (tokens, ts)
        self._buckets.move_to_end(user)
        while len(self._buckets) > self.max_local_users:
            self._buckets.popitem(last=False)
