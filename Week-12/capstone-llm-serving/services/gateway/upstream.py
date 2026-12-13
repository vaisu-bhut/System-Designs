"""HTTP client for llama-server's OpenAI-compatible streaming endpoint.

Every way the upstream can fail is turned into one UpstreamError with a kind,
so the gateway can decide: retry on another pool, report a client error, or
fail gracefully. No httpx exception escapes this module.
"""
import json
from typing import AsyncIterator, Optional

import httpx

# kind -> (retryable on another attempt, counts against the pool's circuit breaker)
KINDS = {
    "connect": (True, True),      # nothing listening / refused / DNS
    "timeout": (True, True),      # no bytes for read_timeout seconds
    "protocol": (True, True),     # connection dropped mid-response (task died)
    "loading": (True, True),      # llama-server 503 while the model loads
    "server": (True, True),       # llama-server 5xx
    "busy": (True, False),        # llama-server 429 / no free slot
    "context": (False, False),    # prompt does not fit the slot's context: client error
    "bad_request": (False, False),
}


class UpstreamError(Exception):
    def __init__(self, kind: str, message: str, status: Optional[int] = None):
        super().__init__(message)
        self.kind = kind
        self.message = message[:500]
        self.status = status
        self.retryable, self.counts_as_failure = KINDS.get(kind, (False, True))


def _classify(status: int, body: str) -> str:
    text = body.lower()
    if status == 400 and ("context" in text or "exceed" in text):
        return "context"
    if status == 503 and "loading" in text:
        return "loading"
    if status == 429:
        return "busy"
    if status >= 500:
        return "server"
    return "bad_request"


async def stream_chat(client: httpx.AsyncClient, url: str, payload: dict,
                      connect_timeout: float, read_timeout: float) -> AsyncIterator[dict]:
    """Yield the JSON chunks llama-server streams back. Always streams
    upstream, so time to first token is measured and a client that hangs up
    cancels generation (llama-server stops when the socket closes)."""
    timeout = httpx.Timeout(connect=connect_timeout, read=read_timeout, write=10.0, pool=5.0)
    try:
        async with client.stream("POST", url + "/v1/chat/completions", json=payload,
                                 timeout=timeout) as resp:
            if resp.status_code != 200:
                body = (await resp.aread())[:2000].decode("utf-8", errors="replace")
                raise UpstreamError(_classify(resp.status_code, body),
                                    "llama-server returned {}: {}".format(resp.status_code, body),
                                    resp.status_code)
            async for line in resp.aiter_lines():
                if not line.startswith("data:"):
                    continue
                data = line[5:].strip()
                if data == "[DONE]":
                    return
                try:
                    obj = json.loads(data)
                except json.JSONDecodeError:
                    continue
                if isinstance(obj, dict) and obj.get("error"):
                    err = obj["error"]
                    msg = err.get("message", str(err)) if isinstance(err, dict) else str(err)
                    code = err.get("code", 500) if isinstance(err, dict) else 500
                    raise UpstreamError(_classify(int(code) if str(code).isdigit() else 500, msg),
                                        "llama-server error: " + msg)
                yield obj
    except UpstreamError:
        raise
    except (httpx.ConnectError, httpx.ConnectTimeout) as exc:
        raise UpstreamError("connect", "inference unreachable: " + type(exc).__name__)
    except (httpx.ReadTimeout, httpx.WriteTimeout, httpx.PoolTimeout) as exc:
        raise UpstreamError("timeout", "inference timed out: " + type(exc).__name__)
    except (httpx.RemoteProtocolError, httpx.ReadError, httpx.WriteError, httpx.CloseError) as exc:
        raise UpstreamError("protocol", "inference connection dropped: " + type(exc).__name__)
    except httpx.HTTPError as exc:
        raise UpstreamError("server", "inference request failed: " + type(exc).__name__)
