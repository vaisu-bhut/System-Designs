"""Exact-match response cache with request coalescing (single-flight).

OPT-IN per request ("use_cache": true). It is off by default on purpose:
measure_throughput.py and the Artillery files send the same few prompts
again and again, so a default-on cache would report ~800x the real capacity
(measured: 140 requests/s instead of 0.17) and the load tests would never
reach the model. With temperature 0.7 a cached answer is also just one of
many possible answers, so a client should ask for it explicitly.

Coalescing: identical opt-in requests that arrive while the first one is
still generating wait for that one answer instead of using more slots
(the cache-stampede fix from Weeks 6-7).
"""
import asyncio
import hashlib
import json
import time
from collections import OrderedDict
from typing import Dict, Optional, Tuple


class ResponseCache:
    def __init__(self, ttl_s: int, max_entries: int = 1000, redis_client=None):
        self.ttl_s = ttl_s
        self.max_entries = max_entries
        self.redis = redis_client
        self._lru: "OrderedDict[str, Tuple[float, dict]]" = OrderedDict()
        self._inflight: Dict[str, asyncio.Future] = {}
        self.hits = 0
        self.misses = 0
        self.coalesced = 0

    @staticmethod
    def make_key(system_prompt: str, messages: list, max_tokens: int, thinking: bool,
                 temperature: float, thinking_budget: int = 0) -> str:
        canonical = json.dumps(
            {"sys": system_prompt,
             "msgs": [{"role": m["role"], "content": m["content"].strip()} for m in messages],
             "max_tokens": max_tokens, "thinking": thinking, "temperature": temperature,
             "thinking_budget": thinking_budget if thinking else 0},
            sort_keys=True, separators=(",", ":"))
        return "rc:" + hashlib.sha256(canonical.encode("utf-8")).hexdigest()

    async def get(self, key: str) -> Optional[dict]:
        if self.redis is not None:
            try:
                raw = await self.redis.get(key)
                if raw is not None:
                    self.hits += 1
                    return json.loads(raw)
            except Exception:  # noqa: BLE001 - cache trouble must never fail a request
                pass
        entry = self._lru.get(key)
        if entry is not None:
            expires, payload = entry
            if time.monotonic() < expires:
                self._lru.move_to_end(key)
                self.hits += 1
                return payload
            del self._lru[key]
        self.misses += 1
        return None

    async def set(self, key: str, payload: dict) -> None:
        if self.redis is not None:
            try:
                await self.redis.setex(key, self.ttl_s, json.dumps(payload))
                return
            except Exception:  # noqa: BLE001
                pass
        self._lru[key] = (time.monotonic() + self.ttl_s, payload)
        self._lru.move_to_end(key)
        while len(self._lru) > self.max_entries:
            self._lru.popitem(last=False)

    # -- single-flight ---------------------------------------------------------
    def leader_future(self, key: str) -> Optional[asyncio.Future]:
        fut = self._inflight.get(key)
        return fut if fut is not None and not fut.done() else None

    def begin(self, key: str) -> asyncio.Future:
        fut = asyncio.get_running_loop().create_future()
        self._inflight[key] = fut
        return fut

    def finish(self, key: str, result: Optional[dict] = None, error: Optional[BaseException] = None) -> None:
        fut = self._inflight.pop(key, None)
        if fut is None or fut.done():
            return
        if error is not None:
            fut.set_exception(error)
            fut.exception()  # mark retrieved so an unawaited future does not warn
        else:
            fut.set_result(result)
