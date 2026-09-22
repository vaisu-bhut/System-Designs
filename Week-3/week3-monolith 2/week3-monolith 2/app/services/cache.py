"""
In-process LRU cache — the intentional Break-phase bottleneck.

This cache exists so students can see two failure modes:
  1. Cache stampede on restart: all entries gone → all requests hit DB
  2. Shared-nothing under horizontal scale: each EC2 instance has its
     own cache. Doubling instances does NOT halve DB load — each instance
     only caches what it personally served.

This is why ElastiCache (Week 6) exists. Not as a performance optimisation
but as a correctness requirement once you have more than one instance.
"""
import logging
import time
from cachetools import LRUCache
from threading import Lock

log = logging.getLogger(__name__)

# 500 product entries max, 5-minute TTL
_CACHE_MAX_SIZE = 500
_CACHE_TTL_SECONDS = 300

_cache: LRUCache = LRUCache(maxsize=_CACHE_MAX_SIZE)
_timestamps: dict[str, float] = {}
_lock = Lock()

# Metrics — exposed via /health
_hits   = 0
_misses = 0


def get(key: str):
    global _hits, _misses
    with _lock:
        ts = _timestamps.get(key)
        if ts and (time.time() - ts) < _CACHE_TTL_SECONDS:
            value = _cache.get(key)
            if value is not None:
                _hits += 1
                return value
        _misses += 1
        return None


def set(key: str, value) -> None:
    with _lock:
        _cache[key] = value
        _timestamps[key] = time.time()


def invalidate(key: str) -> None:
    with _lock:
        _cache.pop(key, None)
        _timestamps.pop(key, None)


def stats() -> dict:
    total = _hits + _misses
    return {
        "hits":      _hits,
        "misses":    _misses,
        "hit_rate":  round(_hits / total, 3) if total else 0,
        "size":      len(_cache),
        "max_size":  _CACHE_MAX_SIZE,
        "ttl_s":     _CACHE_TTL_SECONDS,
    }
