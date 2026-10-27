"""
redis_client.py - Lightweight, dependency-free Redis client for Option C.
========================================================================
Implements the Redis RESP (REdis Serialization Protocol) directly over Python's
standard library `socket`. No external libraries (like redis-py) required,
avoiding binary compilation and Lambda packaging overhead.

Includes a thread-safe in-memory mock fallback when REDIS_HOST is not provided
or set to 'MOCK', allowing local unit testing (pytest) to run seamlessly without
a live Redis instance.
"""
import logging
import os
import socket
import threading
import time
from typing import Any, List, Optional, Union

logger = logging.getLogger(__name__)

# Atomic leaky-bucket rate limiter in Redis Lua:
# Advances the serving counter smoothly at `rate` per second,
# capped at `joined` count so it never runs away when the line is empty.
ADVANCE_SCRIPT = """
local joined = tonumber(redis.call('GET', KEYS[1]) or '0')
local serving = tonumber(redis.call('GET', KEYS[2]) or '0')
local last_time = tonumber(redis.call('GET', KEYS[3]) or ARGV[2])
local now = tonumber(ARGV[2])
local rate = tonumber(ARGV[1])
local elapsed = math.max(0, now - last_time)
local tokens = elapsed * rate
local new_serving = math.min(serving + tokens, joined)
redis.call('SET', KEYS[2], tostring(new_serving))
redis.call('SET', KEYS[3], tostring(now))
return tostring(new_serving)
"""


class RedisClient:
    def __init__(self, host: Optional[str] = None, port: int = 6379, timeout: float = 2.0):
        self.host = host or os.environ.get("REDIS_HOST")
        port_env = os.environ.get("REDIS_PORT")
        self.port = int(port_env) if port_env and port_env.isdigit() else port
        self.timeout = timeout
        self._sock: Optional[socket.socket] = None
        self._file = None
        self._mock_lock = threading.Lock()
        self._mock_data: dict[str, Any] = {}
        self._use_mock = not self.host or self.host.upper() in ("MOCK", "NONE", "TEST", "LOCAL")

    def _connect(self):
        if self._sock is not None:
            return
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        sock.settimeout(self.timeout)
        try:
            sock.connect((self.host, self.port))
            self._sock = sock
            self._file = sock.makefile("rwb", buffering=0)
        except Exception as e:
            sock.close()
            self._sock = None
            self._file = None
            logger.warning(f"Failed to connect to Redis at {self.host}:{self.port}: {e}. Falling back to mock.")
            self._use_mock = True

    def _disconnect(self):
        try:
            if self._file:
                self._file.close()
            if self._sock:
                self._sock.close()
        except Exception:
            pass
        self._sock = None
        self._file = None

    def _send_command(self, *args) -> Any:
        if self._use_mock:
            return self._execute_mock(*args)

        self._connect()
        if self._use_mock or self._file is None:
            return self._execute_mock(*args)

        # Build RESP command
        parts = [f"*{len(args)}\r\n"]
        for a in args:
            s = str(a)
            b = s.encode("utf-8")
            parts.append(f"${len(b)}\r\n{s}\r\n")
        cmd_bytes = "".join(parts).encode("utf-8")

        try:
            self._file.write(cmd_bytes)
            self._file.flush()
            return self._read_response()
        except Exception as e:
            logger.warning(f"Redis command error on {args[0] if args else ''}: {e}. Retrying once...")
            self._disconnect()
            try:
                self._connect()
                if self._file:
                    self._file.write(cmd_bytes)
                    self._file.flush()
                    return self._read_response()
            except Exception as e2:
                logger.error(f"Redis retry failed: {e2}. Falling back to in-memory mock.")
                self._use_mock = True
                return self._execute_mock(*args)

    def _read_response(self) -> Any:
        line = self._file.readline()
        if not line:
            raise ConnectionResetError("Empty response from Redis server")
        prefix = line[0:1]
        payload = line[1:-2]  # strip prefix and \r\n

        if prefix == b"+":
            return payload.decode("utf-8")
        elif prefix == b"-":
            err_msg = payload.decode("utf-8")
            raise RuntimeError(f"Redis error: {err_msg}")
        elif prefix == b":":
            return int(payload)
        elif prefix == b"$":
            length = int(payload)
            if length == -1:
                return None
            data = self._file.read(length)
            self._file.read(2)  # discard trailing \r\n
            return data.decode("utf-8")
        elif prefix == b"*":
            count = int(payload)
            if count == -1:
                return None
            return [self._read_response() for _ in range(count)]
        else:
            raise ValueError(f"Unknown RESP prefix: {prefix}")

    def _execute_mock(self, *args) -> Any:
        cmd = str(args[0]).upper()
        with self._mock_lock:
            if cmd == "PING":
                return "PONG"
            elif cmd == "GET":
                key = str(args[1])
                return self._mock_data.get(key)
            elif cmd == "SET":
                key = str(args[1])
                val = str(args[2])
                self._mock_data[key] = val
                return "OK"
            elif cmd == "INCR":
                key = str(args[1])
                current = int(self._mock_data.get(key, 0)) + 1
                self._mock_data[key] = str(current)
                return current
            elif cmd == "EVAL":
                # Mock the rate-limiting advance script
                # args: EVAL, script, 3, joined_key, serving_key, last_time_key, rate, now
                joined_key = str(args[3])
                serving_key = str(args[4])
                last_time_key = str(args[5])
                rate = float(args[6])
                now = float(args[7])

                joined = float(self._mock_data.get(joined_key, 0))
                serving = float(self._mock_data.get(serving_key, 0))
                last_time = float(self._mock_data.get(last_time_key, now))
                elapsed = max(0.0, now - last_time)
                tokens = elapsed * rate
                new_serving = min(serving + tokens, joined)
                self._mock_data[serving_key] = str(new_serving)
                self._mock_data[last_time_key] = str(now)
                return str(new_serving)
            else:
                return "OK"

    # Public helper methods
    def get(self, key: str) -> Optional[str]:
        return self._send_command("GET", key)

    def set(self, key: str, value: Any, ex: Optional[int] = None) -> bool:
        if ex:
            res = self._send_command("SET", key, str(value), "EX", ex)
        else:
            res = self._send_command("SET", key, str(value))
        return res == "OK"

    def incr(self, key: str) -> int:
        return int(self._send_command("INCR", key))

    def advance_serving_counter(
        self,
        joined_key: str,
        serving_key: str,
        last_time_key: str,
        rate: float,
        now: float,
    ) -> float:
        res = self._send_command("EVAL", ADVANCE_SCRIPT, 3, joined_key, serving_key, last_time_key, rate, now)
        return float(res)


# Singleton instance reused across warm Lambda invocations
_client = None


def get_redis_client() -> RedisClient:
    global _client
    if _client is None:
        _client = RedisClient()
    return _client
