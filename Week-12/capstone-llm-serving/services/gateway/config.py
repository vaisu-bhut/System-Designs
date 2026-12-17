"""Gateway settings, read once from environment variables.

Every value the CDK stack sets is read here, so the whole configuration is in
one place and `/debug/config` can show it. Names from the class core
(INFERENCE_URL, SAFETY_MODE, ...) keep their meaning.
"""
import os
from dataclasses import dataclass, field
from typing import List, Optional


# Content-Security-Policy of the chat UI. The UI renders model output, which
# is untrusted text: the renderer escapes it, and this policy is the second
# line of defence (no inline or third-party script can run). The gateway
# sends it with the UI files locally; CloudFront sends the same on AWS
# (cdk/stack.py, kept equal by tests/test_stack.py).
UI_CONTENT_SECURITY_POLICY = (
    "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; "
    "connect-src 'self'; font-src 'self'; object-src 'none'; base-uri 'none'; "
    "form-action 'self'; frame-ancestors 'none'"
)


def _str(name: str, default: str) -> str:
    value = os.environ.get(name)
    return value if value not in (None, "") else default


def _int(name: str, default: int) -> int:
    try:
        return int(_str(name, str(default)))
    except ValueError:
        return default


def _float(name: str, default: float) -> float:
    try:
        return float(_str(name, str(default)))
    except ValueError:
        return default


def _bool(name: str, default: bool) -> bool:
    return _str(name, "true" if default else "false").strip().lower() in ("1", "true", "yes", "on")


@dataclass(frozen=True)
class PoolConfig:
    """One inference pool: a set of llama-server tasks behind one URL."""

    name: str
    url: str
    slots: int              # decode slots THIS gateway task may use in the pool
    ctx_per_slot: int       # context tokens per slot (--ctx-size / --parallel)
    prior_decode_tps: float  # tokens/s per request with ALL slots busy, until measured
    prior_prefill_tps: float  # prompt tokens/s, until measured
    prior_overhead_s: float  # fixed per-request time (network, scheduling), until measured
    prior_solo_tps: float = 0.0  # tokens/s for a request running ALONE (0: same as prior_decode_tps)
    servers: int = 1        # llama-server tasks behind the URL (the load balancer spreads requests)
    label: str = ""         # display name for the UI, e.g. "GPU (g5.xlarge)"; empty: the name


def _pool(prefix: str, default_name: str, url: str, defaults: dict) -> PoolConfig:
    slots = _int(prefix + "_SLOTS", defaults["slots"])
    return PoolConfig(
        name=_str(prefix + "_POOL_NAME", default_name),
        url=url.rstrip("/"),
        slots=max(1, slots),
        ctx_per_slot=max(256, _int(prefix + "_CTX_PER_SLOT", defaults["ctx"])),
        prior_decode_tps=max(0.5, _float(prefix + "_PRIOR_DECODE_TPS", defaults["decode"])),
        prior_prefill_tps=max(1.0, _float(prefix + "_PRIOR_PREFILL_TPS", defaults["prefill"])),
        prior_overhead_s=max(0.0, _float(prefix + "_PRIOR_OVERHEAD_S", 0.3)),
        prior_solo_tps=max(0.0, _float(prefix + "_PRIOR_SOLO_TPS", 0.0)),
        servers=max(1, _int(prefix + "_SERVERS", 1)),
        label=_str(prefix + "_POOL_LABEL", ""),
    )


@dataclass(frozen=True)
class Settings:
    pools: List[PoolConfig] = field(default_factory=list)

    # Upstream HTTP
    connect_timeout_s: float = 2.0
    read_timeout_s: float = 60.0          # max silence between upstream chunks

    # Admission control and deadlines (seconds)
    queue_max_wait_s: float = 30.0        # admit only if the predicted wait is at most this
    # Once admitted, a request keeps its place for up to queue_grace x
    # queue_max_wait_s (a JSON one only while it can still finish by its
    # deadline): the prediction uses average speeds, slow answers make the
    # start slip, and a late start beats a 429 after the client already waited.
    queue_grace: float = 2.0
    # Non-streaming: total time budget. MUST stay below the load balancer's
    # idle timeout (no bytes flow until the JSON answer is ready). The default
    # is safe with the ALB default of 60 s; raise both together.
    request_deadline_s: float = 50.0
    # Same rule for requests that came through CloudFront (X-Amz-Cf-Id header),
    # whose origin read timeout is at most 60 s whatever the ALB allows.
    cdn_deadline_s: float = 50.0
    deadline_safety: float = 1.15         # admit a queued JSON request only if wait+service fits deadline/1.15
    max_queue_per_slot: int = 8           # hard cap on queue length = slots x this
    heartbeat_s: float = 5.0              # SSE keep-alive while queued
    unavailable_wait_s: float = 5.0       # wait this long for a pool to recover before 503
    retry_attempts: int = 2               # total attempts per request (first try included)
    fair_queuing: bool = True

    # Circuit breaker
    breaker_failures: int = 3
    breaker_open_s: float = 10.0
    health_poll_s: float = 2.0
    metrics_poll_s: float = 2.0           # llama-server /metrics poll (the UI's live panel shows it)

    # Request limits
    max_tokens_cap: int = 1024
    max_messages: int = 100
    max_message_chars: int = 32000
    max_total_chars: int = 64000
    max_body_bytes: int = 512 * 1024

    # Per-user token bucket (abuse cap; fairness under load is the fair queue's job)
    rate_limit_tpm: int = 24000
    rate_limit_burst: int = 6000

    # Features
    safety_mode: str = "input_output"
    safety_secret: str = "BLUEFALCON42"
    enable_thinking: bool = False
    cache_mode: str = "opt_in"            # off | opt_in
    cache_ttl_s: int = 300
    temperature: float = 0.7
    expose_debug: bool = True
    model_name: str = "Qwen3.5-2B (Q4_K_M)"   # shown by the UI

    # Observability
    metric_namespace: str = "INFO7375/LLM"
    emit_metrics: bool = True
    gateway_count: int = 1                # tasks sharing the pools (for capacity math)
    redis_url: str = ""

    def pool(self, name: str) -> Optional[PoolConfig]:
        for p in self.pools:
            if p.name == name:
                return p
        return None


def load_settings() -> Settings:
    # Primary pool. INFERENCE_URL is the class core's name for it.
    # MAX_CONCURRENT_SLOTS is the older name for its slot count.
    legacy_slots = _int("MAX_CONCURRENT_SLOTS", 4)
    pools = [
        _pool(
            "INFERENCE",
            "primary",
            _str("INFERENCE_URL", "http://localhost:8080"),
            {"slots": legacy_slots, "ctx": 2048, "decode": 8.0, "prefill": 60.0},
        )
    ]
    fallback_url = _str("FALLBACK_URL", "")
    if fallback_url:
        pools.append(
            _pool("FALLBACK", "fallback", fallback_url, {"slots": 2, "ctx": 2048, "decode": 8.0, "prefill": 60.0})
        )

    return Settings(
        pools=pools,
        connect_timeout_s=_float("INFERENCE_CONNECT_TIMEOUT_S", 2.0),
        read_timeout_s=_float("INFERENCE_READ_TIMEOUT_S", 60.0),
        queue_max_wait_s=_float("QUEUE_MAX_WAIT_S", 30.0),
        queue_grace=max(1.0, _float("QUEUE_GRACE", 2.0)),
        request_deadline_s=_float("REQUEST_DEADLINE_S", 50.0),
        cdn_deadline_s=_float("CDN_DEADLINE_S", 50.0),
        deadline_safety=max(1.0, _float("DEADLINE_SAFETY", 1.15)),
        max_queue_per_slot=max(1, _int("MAX_QUEUE_PER_SLOT", 8)),
        heartbeat_s=max(1.0, _float("STREAM_HEARTBEAT_S", 5.0)),
        unavailable_wait_s=max(0.0, _float("UNAVAILABLE_WAIT_S", 5.0)),
        retry_attempts=max(1, _int("RETRY_ATTEMPTS", 2)),
        fair_queuing=_bool("FAIR_QUEUING", True),
        breaker_failures=max(1, _int("BREAKER_FAILURES", 3)),
        breaker_open_s=max(1.0, _float("BREAKER_OPEN_S", 10.0)),
        health_poll_s=max(0.5, _float("HEALTH_POLL_S", 2.0)),
        metrics_poll_s=max(1.0, _float("METRICS_POLL_S", 2.0)),
        max_tokens_cap=max(1, _int("MAX_TOKENS_CAP", 1024)),
        max_messages=max(1, _int("MAX_MESSAGES", 100)),
        max_message_chars=max(100, _int("MAX_MESSAGE_CHARS", 32000)),
        max_total_chars=max(100, _int("MAX_TOTAL_CHARS", 64000)),
        max_body_bytes=max(1024, _int("MAX_BODY_BYTES", 512 * 1024)),
        rate_limit_tpm=max(1, _int("RATE_LIMIT_TPM", 24000)),
        rate_limit_burst=max(1, _int("RATE_LIMIT_BURST", 6000)),
        safety_mode=_str("SAFETY_MODE", "input_output"),
        safety_secret=_str("SAFETY_SECRET", "BLUEFALCON42"),
        enable_thinking=_bool("ENABLE_THINKING", False),
        cache_mode=_str("CACHE_MODE", "opt_in"),
        cache_ttl_s=max(1, _int("CACHE_TTL_S", 300)),
        temperature=_float("TEMPERATURE", 0.7),
        expose_debug=_bool("EXPOSE_DEBUG", True),
        model_name=_str("MODEL_NAME", "Qwen3.5-2B (Q4_K_M)"),
        metric_namespace=_str("METRIC_NAMESPACE", "INFO7375/LLM"),
        emit_metrics=_bool("EMIT_METRICS", True),
        gateway_count=max(1, _int("GATEWAY_COUNT", 1)),
        redis_url=_str("REDIS_URL", ""),
    )
