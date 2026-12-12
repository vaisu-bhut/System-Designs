"""O(1) SHA-256 Prompt/Response Cache with Redis + bounded LRU/TTL fallback."""
import asyncio
import hashlib
import json
import time
from collections import OrderedDict
from typing import Optional, Tuple


class PromptCache:
    """Exact-match normalized prompt cache in O(1) lookup time."""

    def __init__(
        self,
        ttl_seconds: int = 300,
        max_entries: int = 1000,
        redis_client=None,
    ):
        self.ttl_seconds = ttl_seconds
        self.max_entries = max_entries
        self.redis = redis_client
        self._lru: OrderedDict[str, Tuple[float, dict]] = OrderedDict()
        self._lock = asyncio.Lock()
        self.hits = 0
        self.misses = 0

    @staticmethod
    def make_key(system_prompt: str, messages: list, max_tokens: int, enable_thinking: bool) -> str:
        canonical = json.dumps(
            {
                "sys": system_prompt,
                "msgs": [
                    {"role": m["role"], "content": m["content"].strip()}
                    for m in messages
                ],
                "max_tokens": max_tokens,
                "thinking": enable_thinking,
            },
            sort_keys=True,
            separators=(",", ":"),
        )
        return "pc:" + hashlib.sha256(canonical.encode("utf-8")).hexdigest()

    async def get(self, key: str) -> Optional[dict]:
        if self.redis is not None:
            try:
                raw = await self.redis.get(key)
                if raw is not None:
                    self.hits += 1
                    return json.loads(raw)
            except Exception:
                pass

        now = time.time()
        async with self._lock:
            entry = self._lru.get(key)
            if entry is not None:
                expires_at, payload = entry
                if now < expires_at:
                    self._lru.move_to_end(key)
                    self.hits += 1
                    return payload
                del self._lru[key]

        self.misses += 1
        return None

    async def set(self, key: str, payload: dict):
        if self.redis is not None:
            try:
                await self.redis.setex(key, self.ttl_seconds, json.dumps(payload))
                return
            except Exception:
                pass

        expires_at = time.time() + self.ttl_seconds
        async with self._lock:
            self._lru[key] = (expires_at, payload)
            self._lru.move_to_end(key)
            if len(self._lru) > self.max_entries:
                self._lru.popitem(last=False)
