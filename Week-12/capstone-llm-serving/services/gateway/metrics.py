"""Metrics without dependencies: Prometheus text for /metrics, recent-value
windows for percentiles, and CloudWatch Embedded Metric Format (EMF) log lines
that CloudWatch turns into the dashboard metrics with no SDK calls."""
import json
import math
import time
from collections import deque
from typing import Dict, Iterable, Optional, Tuple

LabelKey = Tuple[Tuple[str, str], ...]


def _key(labels: Dict[str, object]) -> LabelKey:
    return tuple(sorted((k, str(v)) for k, v in labels.items()))


def _fmt_labels(key: LabelKey, extra: Iterable[Tuple[str, str]] = ()) -> str:
    items = list(key) + list(extra)
    if not items:
        return ""
    esc = lambda v: v.replace("\\", "\\\\").replace("\n", "\\n").replace('"', '\\"')  # noqa: E731
    return "{" + ",".join('{}="{}"'.format(k, esc(v)) for k, v in items) + "}"


def _num(v: float) -> str:
    if v == math.inf:
        return "+Inf"
    if float(v).is_integer():
        return str(int(v))
    return repr(round(float(v), 6))


class Counter:
    def __init__(self, name: str, help_text: str):
        self.name, self.help = name, help_text
        self.values: Dict[LabelKey, float] = {}

    def inc(self, amount: float = 1.0, **labels) -> None:
        k = _key(labels)
        self.values[k] = self.values.get(k, 0.0) + amount

    def total(self, **labels) -> float:
        want = set(_key(labels))
        return sum(v for k, v in self.values.items() if want.issubset(set(k)))

    def render(self) -> str:
        lines = ["# HELP {} {}".format(self.name, self.help), "# TYPE {} counter".format(self.name)]
        if not self.values:
            lines.append("{} 0".format(self.name))
        for k, v in sorted(self.values.items()):
            lines.append("{}{} {}".format(self.name, _fmt_labels(k), _num(v)))
        return "\n".join(lines)


class Gauge:
    def __init__(self, name: str, help_text: str):
        self.name, self.help = name, help_text
        self.values: Dict[LabelKey, float] = {}

    def set(self, value: Optional[float], **labels) -> None:
        if value is None:
            self.values.pop(_key(labels), None)
        else:
            self.values[_key(labels)] = float(value)

    def render(self) -> str:
        lines = ["# HELP {} {}".format(self.name, self.help), "# TYPE {} gauge".format(self.name)]
        for k, v in sorted(self.values.items()):
            lines.append("{}{} {}".format(self.name, _fmt_labels(k), _num(v)))
        return "\n".join(lines)


class Histogram:
    def __init__(self, name: str, help_text: str, buckets: Iterable[float]):
        self.name, self.help = name, help_text
        self.buckets = sorted(buckets) + [math.inf]
        self.counts: Dict[LabelKey, list] = {}
        self.sums: Dict[LabelKey, float] = {}

    def observe(self, value: float, **labels) -> None:
        k = _key(labels)
        counts = self.counts.setdefault(k, [0] * len(self.buckets))
        for i, b in enumerate(self.buckets):
            if value <= b:
                counts[i] += 1
        self.sums[k] = self.sums.get(k, 0.0) + value

    def render(self) -> str:
        lines = ["# HELP {} {}".format(self.name, self.help), "# TYPE {} histogram".format(self.name)]
        for k in sorted(self.counts):
            for b, c in zip(self.buckets, self.counts[k]):
                lines.append("{}_bucket{} {}".format(self.name, _fmt_labels(k, [("le", _num(b))]), c))
            lines.append("{}_sum{} {}".format(self.name, _fmt_labels(k), _num(self.sums[k])))
            lines.append("{}_count{} {}".format(self.name, _fmt_labels(k), self.counts[k][-1]))
        return "\n".join(lines)


class Recent:
    """The last N observations, for exact percentiles over recent traffic."""

    def __init__(self, maxlen: int = 1000):
        self.items: deque = deque(maxlen=maxlen)

    def add(self, value: float) -> None:
        self.items.append((time.time(), value))

    def percentile(self, q: float, window_s: Optional[float] = None) -> Optional[float]:
        cutoff = time.time() - window_s if window_s else 0
        vals = sorted(v for t, v in self.items if t >= cutoff)
        if not vals:
            return None
        idx = min(len(vals) - 1, max(0, int(math.ceil(q * len(vals))) - 1))
        return vals[idx]

    def __len__(self) -> int:
        return len(self.items)


class Outcomes:
    """Final HTTP status of recent chat requests, for the UI's "last minute"."""

    def __init__(self, maxlen: int = 50000):
        self.items: deque = deque(maxlen=maxlen)

    def add(self, status: int) -> None:
        self.items.append((time.time(), int(status)))

    def counts(self, window_s: float = 60.0) -> Dict[str, int]:
        cutoff = time.time() - window_s
        out = {"answered": 0, "shed": 0, "rejected": 0, "cancelled": 0, "failed": 0}
        for t, status in reversed(self.items):   # appended in time order
            if t < cutoff:
                break
            if status == 200:
                out["answered"] += 1
            elif status == 429:
                out["shed"] += 1
            elif status == 499:
                out["cancelled"] += 1
            elif status >= 500:
                out["failed"] += 1
            else:
                out["rejected"] += 1
        return out


LATENCY_BUCKETS = (0.05, 0.1, 0.25, 0.5, 1, 2, 5, 10, 20, 30, 45, 60, 90, 120)
TTFT_BUCKETS = (0.05, 0.1, 0.25, 0.5, 1, 2, 3, 5, 10, 20, 30, 60)
WAIT_BUCKETS = (0.01, 0.1, 0.5, 1, 2, 5, 10, 20, 30, 60)


class GatewayMetrics:
    def __init__(self, namespace: str, emit_emf: bool):
        self.namespace = namespace
        self.emit_emf = emit_emf
        self.started = time.time()
        self.requests = Counter("gateway_requests_total", "Chat requests by final HTTP status and mode.")
        self.rejections = Counter("gateway_rejections_total", "Requests refused, by reason.")
        self.upstream_errors = Counter("gateway_upstream_errors_total", "Failed upstream attempts, by pool and kind.")
        self.retries = Counter("gateway_retries_total", "Extra attempts after an upstream failure.")
        self.failovers = Counter("gateway_failovers_total", "Requests served by a different pool after a failure.")
        self.output_tokens = Counter("gateway_output_tokens_total", "Generated tokens, by pool.")
        self.disconnects = Counter("gateway_client_disconnects_total", "Clients that left before the answer; generation cancelled.")
        self.cache = Counter("gateway_cache_total", "Response cache lookups (opt-in), by result.")
        self.budget_overrun = Counter("gateway_budget_overrun_tokens_total",
                                      "Tokens charged after an answer beyond its reservation: the input estimate was low.")
        self.duration = Histogram("gateway_request_duration_seconds", "Total time per chat request.", LATENCY_BUCKETS)
        self.ttft = Histogram("gateway_ttft_seconds", "Time to first token, from arrival at the gateway.", TTFT_BUCKETS)
        self.queue_wait = Histogram("gateway_queue_wait_seconds", "Time spent waiting for a decode slot.", WAIT_BUCKETS)
        self.gauges = Gauge("gateway_pool", "Per-pool state: slots, busy, queued, healthy (1/0), decode tokens/s per request.")
        self.recent_ttft = Recent()
        self.recent_total = Recent()
        self.recent_tps = Recent()
        self.recent_queue = Recent()
        self.outcomes = Outcomes()

    def request_done(self, status: int, mode: str) -> None:
        """Count one chat request by its final status (Prometheus + last-minute window)."""
        self.requests.inc(status=str(status), stream=mode)
        self.outcomes.add(status)

    def render(self) -> str:
        parts = [
            "# HELP gateway_uptime_seconds Seconds since the gateway started.",
            "# TYPE gateway_uptime_seconds gauge",
            "gateway_uptime_seconds {}".format(_num(time.time() - self.started)),
        ]
        for m in (self.requests, self.rejections, self.upstream_errors, self.retries, self.failovers,
                  self.output_tokens, self.disconnects, self.cache, self.budget_overrun, self.duration, self.ttft,
                  self.queue_wait, self.gauges):
            parts.append(m.render())
        return "\n".join(parts) + "\n"

    # -- CloudWatch EMF ------------------------------------------------------
    UNITS = {
        "TTFTms": "Milliseconds", "TotalMs": "Milliseconds", "QueueWaitMs": "Milliseconds",
        "OutputTokens": "Count", "OutputTokensPerSecond": "Count/Second",
        "SlotsBusy": "Count", "RequestsQueued": "Count", "GatewayQueued": "Count",
        "SafetyBlocks": "Count", "RateLimitBlocks": "Count", "AdmissionRejects": "Count",
        "CacheHits": "Count", "UpstreamErrors": "Count", "Failovers": "Count",
        "Http5xx": "Count", "Unavailable": "Count",
    }

    def emf(self, dims: Optional[Dict[str, str]] = None, **values) -> None:
        """One EMF log line. Dimension Service=gateway always; add Pool=... for per-pool series."""
        values = {k: v for k, v in values.items() if v is not None}
        if not self.emit_emf or not values:
            return
        dimensions = {"Service": "gateway"}
        dimensions.update(dims or {})
        doc = {
            "_aws": {
                "Timestamp": int(time.time() * 1000),
                "CloudWatchMetrics": [{
                    "Namespace": self.namespace,
                    "Dimensions": [sorted(dimensions)],
                    "Metrics": [{"Name": k, "Unit": self.UNITS.get(k, "None")} for k in values],
                }],
            },
        }
        doc.update(dimensions)
        doc.update(values)
        print(json.dumps(doc), flush=True)
