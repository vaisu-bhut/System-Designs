"""O(1) Token-Bucket Rate Limiter and Slot-Aware Admission Controller."""
import asyncio
import time
from collections import OrderedDict
from typing import Optional, Tuple

from fastapi.responses import JSONResponse

# Atomic Redis Lua script: lazy-refill token bucket in O(1).
# KEYS[1] = bucket key
# ARGV = [capacity, refill_per_sec, now, cost, ttl_s]
_LUA_TOKEN_BUCKET = """
local key = KEYS[1]
local cap = tonumber(ARGV[1])
local rate = tonumber(ARGV[2])
local now = tonumber(ARGV[3])
local cost = tonumber(ARGV[4])
local ttl = tonumber(ARGV[5])

local data = redis.call('HMGET', key, 'tokens', 'ts')
local tokens = tonumber(data[1])
local last_ts = tonumber(data[2])

if tokens == nil then
    tokens = cap
    last_ts = now
else
    local elapsed = math.max(0, now - last_ts)
    tokens = math.min(cap, tokens + elapsed * rate)
    last_ts = now
end

if tokens >= cost then
    tokens = tokens - cost
    redis.call('HSET', key, 'tokens', tokens, 'ts', last_ts)
    redis.call('EXPIRE', key, ttl)
    return {1, math.floor(tokens)}
else
    local needed = cost - tokens
    local retry_after = math.ceil(needed / math.max(rate, 0.001))
    redis.call('HSET', key, 'tokens', tokens, 'ts', last_ts)
    redis.call('EXPIRE', key, ttl)
    return {0, retry_after}
end
"""

_LUA_REFUND = """
local key = KEYS[1]
local cap = tonumber(ARGV[1])
local refund = tonumber(ARGV[2])
local ttl = tonumber(ARGV[3])

local cur = tonumber(redis.call('HGET', key, 'tokens'))
if cur ~= nil then
    local updated = math.min(cap, cur + refund)
    redis.call('HSET', key, 'tokens', updated)
    redis.call('EXPIRE', key, ttl)
end
return 1
"""


class TokenBucketRateLimiter:
    """Per-user O(1) lazy-refill token bucket with reserve-then-settle semantics.

    Uses Redis Lua scripts when a Redis client is provided; otherwise falls back
    to an O(1) bounded in-memory OrderedDict protected by an asyncio.Lock.
    """

    def __init__(
        self,
        tokens_per_minute: int = 12000,
        burst_capacity: int = 4000,
        max_tokens_per_request: int = 1024,
        redis_client=None,
        max_local_users: int = 10000,
    ):
        self.tokens_per_minute = max(1, tokens_per_minute)
        self.refill_per_sec = self.tokens_per_minute / 60.0
        self.burst_capacity = max(max_tokens_per_request, burst_capacity)
        self.max_tokens_per_request = max_tokens_per_request
        self.redis = redis_client
        self.max_local_users = max_local_users
        self._buckets: OrderedDict[str, Tuple[float, float]] = OrderedDict()
        self._lock = asyncio.Lock()
        self.total_rejected = 0

    def _estimate_input_tokens(self, messages: list) -> int:
        # Fast O(m) heuristic (~4 chars per token) to avoid heavy tokenizer overhead.
        chars = sum(len(str(m.get("content", ""))) for m in messages)
        return max(1, chars // 4)

    async def check_and_reserve(
        self, user_id: str, messages: list, requested_max_tokens: int
    ) -> Tuple[Optional[JSONResponse], int]:
        """Reserve worst-case tokens upfront. Returns (rejection_response, reserved_tokens)."""
        if requested_max_tokens > self.max_tokens_per_request:
            self.total_rejected += 1
            return (
                JSONResponse(
                    {
                        "error": "max_tokens_exceeded",
                        "detail": f"max_tokens ({requested_max_tokens}) exceeds limit ({self.max_tokens_per_request})",
                    },
                    status_code=400,
                ),
                0,
            )

        cost = self._estimate_input_tokens(messages) + requested_max_tokens
        cost = min(cost, self.burst_capacity)
        now = time.time()

        if self.redis is not None:
            try:
                res = await self.redis.eval(
                    _LUA_TOKEN_BUCKET,
                    1,
                    f"rl:{user_id}",
                    self.burst_capacity,
                    self.refill_per_sec,
                    now,
                    cost,
                    120,
                )
                allowed, val = int(res[0]), int(res[1])
                if allowed:
                    return None, cost
                self.total_rejected += 1
                return self._too_many_requests(val), 0
            except Exception:
                # Degrade gracefully to local bucket if Redis hiccups.
                pass

        async with self._lock:
            tokens, last_ts = self._buckets.get(user_id, (float(self.burst_capacity), now))
            elapsed = max(0.0, now - last_ts)
            tokens = min(float(self.burst_capacity), tokens + elapsed * self.refill_per_sec)

            if tokens >= cost:
                tokens -= cost
                self._buckets[user_id] = (tokens, now)
                self._buckets.move_to_end(user_id)
                if len(self._buckets) > self.max_local_users:
                    self._buckets.popitem(last=False)
                return None, cost

            needed = cost - tokens
            retry_after = max(1, int(needed / max(self.refill_per_sec, 0.001)) + 1)
            self._buckets[user_id] = (tokens, now)
            self._buckets.move_to_end(user_id)
            self.total_rejected += 1
            return self._too_many_requests(retry_after), 0

    async def settle(self, user_id: str, reserved: int, actual_output_tokens: int, messages: list):
        """Refund unused reserved tokens once generation completes."""
        if reserved <= 0:
            return
        actual = self._estimate_input_tokens(messages) + actual_output_tokens
        refund = max(0, reserved - actual)
        if refund == 0:
            return

        if self.redis is not None:
            try:
                await self.redis.eval(
                    _LUA_REFUND, 1, f"rl:{user_id}", self.burst_capacity, refund, 120
                )
                return
            except Exception:
                pass

        async with self._lock:
            if user_id in self._buckets:
                tokens, last_ts = self._buckets[user_id]
                self._buckets[user_id] = (min(float(self.burst_capacity), tokens + refund), last_ts)

    @staticmethod
    def _too_many_requests(retry_after: int) -> JSONResponse:
        return JSONResponse(
            {"error": "rate_limited", "retry_after_seconds": retry_after},
            status_code=429,
            headers={"Retry-After": str(retry_after)},
        )


class AdmissionController:
    """O(1) slot-aware backpressure using Semaphore + bounded queue.

    Prevents unbounded queueing and ALB 504 timeouts by failing fast with 429
    when inference slots + bounded queue are saturated.
    """

    def __init__(self, max_concurrent: int = 8, max_queue: int = 8, queue_timeout_s: float = 5.0):
        self.max_concurrent = max(1, max_concurrent)
        self.max_queue = max(0, max_queue)
        self.queue_timeout_s = queue_timeout_s
        self._sem = asyncio.Semaphore(self.max_concurrent)
        self.in_flight = 0
        self.waiting = 0
        self.total_rejected = 0

    async def acquire(self) -> Optional[JSONResponse]:
        """Try to enter an inference slot; return 429 JSONResponse if saturated."""
        if self.waiting >= self.max_queue and self.in_flight >= self.max_concurrent:
            self.total_rejected += 1
            return JSONResponse(
                {"error": "overloaded", "detail": "All inference slots busy; retry shortly."},
                status_code=429,
                headers={"Retry-After": "2"},
            )

        self.waiting += 1
        try:
            await asyncio.wait_for(self._sem.acquire(), timeout=self.queue_timeout_s)
            self.in_flight += 1
            return None
        except asyncio.TimeoutError:
            self.total_rejected += 1
            return JSONResponse(
                {"error": "overloaded", "detail": "Queue wait timeout exceeded."},
                status_code=429,
                headers={"Retry-After": "3"},
            )
        finally:
            self.waiting -= 1

    def release(self):
        self.in_flight = max(0, self.in_flight - 1)
        self._sem.release()
