"""Inference pools, admission control, fair queuing and circuit breakers.

Why this exists: llama-server queues extra requests internally ("deferred"),
where nobody can see them, bound them, or tell the client how long they will
wait. Behind a load balancer with a 60 s idle timeout, those hidden waits end
as 504s. This module keeps the queue in the gateway instead:

  * Each pool (GPU, CPU fallback, ...) gets exactly as many concurrent
    requests as it has decode slots. Everything else waits HERE.
  * Before a request is accepted, its start time is predicted with a small
    event-driven simulation of the slots (the Little's Law rule from Week 3
    and Week 12, applied request by request), using service times measured
    live from llama-server's own timings.
  * If the predicted wait is longer than the queue budget, or a non-streaming
    answer could not finish before its deadline, the request is rejected
    immediately with 429 and a Retry-After computed from the same prediction.
  * Requests are routed to the pool with the earliest predicted completion
    ("join the shortest expected delay"), so the GPU pool takes most traffic
    and the CPU pool absorbs the overflow.
  * Waiting requests are served per user in order of tokens consumed (a
    virtual token counter), so one heavy user cannot starve light users.
  * A circuit breaker per pool stops sending traffic to a failing pool, and
    queued requests move to a healthy pool when theirs goes down.
"""
import asyncio
import heapq
import itertools
import math
import time
from collections import deque
from typing import Dict, List, Optional, Tuple

from config import PoolConfig, Settings

now = time.monotonic


# ----------------------------------------------------------------------------
# Errors the scheduler raises (mapped to HTTP status codes by main.py)
# ----------------------------------------------------------------------------
class GatewayError(Exception):
    status = 500
    code = "internal_error"

    def __init__(self, message: str, retry_after: Optional[int] = None):
        super().__init__(message)
        self.message = message
        self.retry_after = retry_after


class Overloaded(GatewayError):
    """Capacity exists but is busy: try again later (429)."""

    status = 429
    code = "overloaded"


class Unavailable(GatewayError):
    """No inference pool is reachable at all (503, after waiting briefly)."""

    status = 503
    code = "inference_unavailable"


def clamp_retry_after(seconds: float) -> int:
    return int(min(120, max(1, math.ceil(seconds))))


# ----------------------------------------------------------------------------
# Live measurements
# ----------------------------------------------------------------------------
class Ewma:
    """Exponentially weighted moving average that starts from a prior.

    The first samples move it quickly (weights 1/2, 1/3, 1/4, ...), then it
    settles to `alpha`, so a wrong prior is corrected within a few requests.
    """

    def __init__(self, prior: float, alpha: float = 0.2):
        self.value = float(prior)
        self.alpha = alpha
        self.samples = 0

    def update(self, sample: Optional[float]) -> None:
        if sample is None or not math.isfinite(sample) or sample <= 0:
            return
        weight = max(self.alpha, 1.0 / (self.samples + 2))
        self.value = (1 - weight) * self.value + weight * sample
        self.samples += 1


class TokenLatencyModel:
    """Seconds per output token for ONE request while n requests share the
    server:  s(n) = a + b*n.

    Every decode step produces one token for each active request, and a
    bigger batch takes longer per step, so each request slows down as
    concurrency rises. Measured on this project's CPU box: 19.9 tok/s for a
    request alone, 8.5 tok/s each with 4 at once. A single "tokens per
    second" average learned from solo requests under-predicts loaded service
    time by 2.3x, and admission control then lets requests queue that can
    never start in time.

    The line is fitted online by weighted least squares with exponential
    forgetting, from llama-server's own per-request timings and the average
    concurrency each request saw. Two prior points (the solo speed and the
    full-load speed) keep a small fixed weight, so the line exists before
    the first measurement and stays well-posed when every measurement comes
    from the same concurrency (a load test keeps all slots busy).
    """

    def __init__(self, solo_tps: float, full_tps: float, full_n: float,
                 forget: float = 0.97, prior_weight: float = 1.0):
        self.forget = forget
        if full_n > 1:
            self._prior = [(1.0, 1.0 / solo_tps, prior_weight), (float(full_n), 1.0 / full_tps, prior_weight)]
        else:
            self._prior = [(1.0, 1.0 / full_tps, 2 * prior_weight)]
        self._sums = (0.0, 0.0, 0.0, 0.0, 0.0)   # decayed sum of w, x, y, x^2, x*y
        self.samples = 0
        self._coef: Optional[Tuple[float, float]] = None

    def update(self, n: float, seconds_per_token: float) -> None:
        y = seconds_per_token
        if not (n >= 1 and y is not None and math.isfinite(y) and y > 0):
            return
        f = self.forget
        sw, sx, sy, sxx, sxy = self._sums
        self._sums = (sw * f + 1, sx * f + n, sy * f + y, sxx * f + n * n, sxy * f + n * y)
        self.samples += 1
        self._coef = None

    def coefficients(self) -> Tuple[float, float]:
        """(a, b) in seconds per token: intercept, and cost of each extra request."""
        if self._coef is None:
            sw, sx, sy, sxx, sxy = self._sums
            for x, y, w in self._prior:
                sw, sx, sy, sxx, sxy = sw + w, sx + w * x, sy + w * y, sxx + w * x * x, sxy + w * x * y
            mx, my = sx / sw, sy / sw
            var = sxx / sw - mx * mx
            b = (sxy / sw - mx * my) / var if var > 1e-9 else 0.0
            b = max(0.0, b)          # more concurrency never makes a request faster
            self._coef = (my - b * mx, b)
        return self._coef

    def seconds_per_token(self, n: float) -> float:
        a, b = self.coefficients()
        return max(1e-4, a + b * max(1.0, n))

    def tps(self, n: float) -> float:
        return 1.0 / self.seconds_per_token(n)


class PoolStats:
    """Service-time model of one pool, learned from completed requests."""

    WINDOW_S = 60.0

    def __init__(self, cfg: PoolConfig, full_n: float):
        self.latency = TokenLatencyModel(cfg.prior_solo_tps or cfg.prior_decode_tps, cfg.prior_decode_tps, full_n)
        self.prefill_tps = Ewma(cfg.prior_prefill_tps)  # prompt tokens/s (uncached part)
        self.overhead_s = Ewma(max(cfg.prior_overhead_s, 0.01))
        self.fill = Ewma(1.0)                           # output tokens / max_tokens
        self.completed = 0
        self.failed = 0
        self.output_tokens = 0
        self._recent: deque = deque()                   # (time, output tokens) for rolling rates

    def expected_service(self, prompt_tokens: int, max_tokens: int, n: float) -> float:
        """Seconds from slot to last token for a request sharing the server with n-1 others."""
        prefill = max(prompt_tokens, 1) / self.prefill_tps.value
        decode = self.expected_tokens(max_tokens) * self.latency.seconds_per_token(n)
        return self.overhead_s.value + prefill + decode

    def expected_tokens(self, max_tokens: int) -> float:
        """Tokens to plan for: the client's own bound, max_tokens.

        Answer length is unknown in advance, and an average learned from other
        prompts misleads (a few one-line answers made 300-token essays look
        like 75-token ones, so requests were queued that could never start in
        time). Planning for the bound is never optimistic: an answer that ends
        early frees its slot early and the queue moves faster than promised.
        `fill` (the average share of max_tokens used) is kept for reporting."""
        return float(max(1, max_tokens))

    def observe(self, *, output_tokens: int, max_tokens: int, ttft_s: Optional[float],
                total_s: float, timings: Optional[dict], concurrency: float = 1.0) -> None:
        self.completed += 1
        self.output_tokens += output_tokens
        t = now()
        self._recent.append((t, output_tokens))
        self._trim(t)
        if max_tokens > 0 and output_tokens > 0:
            self.fill.update(min(1.0, output_tokens / max_tokens))
        timings = timings or {}
        predicted_n = timings.get("predicted_n")
        predicted_ms = timings.get("predicted_ms")
        prompt_n = timings.get("prompt_n")
        prompt_ms = timings.get("prompt_ms")
        if predicted_n and predicted_ms and predicted_n >= 4:
            self.latency.update(concurrency, (predicted_ms / 1000.0) / predicted_n)
        elif ttft_s is not None and output_tokens >= 4 and total_s > ttft_s:
            self.latency.update(concurrency, (total_s - ttft_s) / (output_tokens - 1))
        if prompt_n and prompt_ms and prompt_n >= 32:
            self.prefill_tps.update(prompt_n / (prompt_ms / 1000.0))
        if ttft_s is not None:
            prefill_s = (prompt_ms or 0) / 1000.0
            self.overhead_s.update(max(0.01, ttft_s - prefill_s))

    def _trim(self, t: float) -> None:
        while self._recent and t - self._recent[0][0] > self.WINDOW_S:
            self._recent.popleft()

    def rolling(self) -> Tuple[float, float]:
        """(requests/s, output tokens/s) completed over the last minute."""
        self._trim(now())
        n = len(self._recent)
        tokens = sum(tok for _, tok in self._recent)
        return n / self.WINDOW_S, tokens / self.WINDOW_S


# ----------------------------------------------------------------------------
# Circuit breaker
# ----------------------------------------------------------------------------
class CircuitBreaker:
    """closed -> (N consecutive failures) -> open -> (cool-down) -> half_open.

    half_open lets traffic through again: the first success closes the
    circuit, the first failure re-opens it with a doubled cool-down (max 60 s).
    """

    CLOSED, OPEN, HALF_OPEN = "closed", "open", "half_open"

    def __init__(self, failures: int, open_s: float):
        self.threshold = failures
        self.base_open_s = open_s
        self.state = self.CLOSED
        self.consecutive = 0
        self.opened_at = 0.0
        self.open_for = open_s
        self.trips = 0

    def allow(self) -> bool:
        if self.state == self.OPEN and now() - self.opened_at >= self.open_for:
            self.state = self.HALF_OPEN
        return self.state != self.OPEN

    def record_success(self) -> None:
        self.consecutive = 0
        if self.state != self.CLOSED:
            self.state = self.CLOSED
            self.open_for = self.base_open_s

    def retry_in_s(self) -> float:
        """Seconds until an open circuit lets a test request through (0 otherwise)."""
        if self.state != self.OPEN:
            return 0.0
        return max(0.0, self.opened_at + self.open_for - now())

    def record_failure(self) -> bool:
        """Returns True if this failure opened the circuit."""
        self.consecutive += 1
        if self.state == self.HALF_OPEN or self.consecutive >= self.threshold:
            return self.trip()
        return False

    def trip(self) -> bool:
        if self.state == self.OPEN:
            return False
        if self.state == self.HALF_OPEN:
            self.open_for = min(60.0, self.open_for * 2)
        self.state = self.OPEN
        self.opened_at = now()
        self.trips += 1
        return True

    def half_open(self) -> None:
        if self.state == self.OPEN:
            self.state = self.HALF_OPEN


# ----------------------------------------------------------------------------
# Fair queue (virtual token counter)
# ----------------------------------------------------------------------------
class Waiter:
    __slots__ = ("user", "prompt_tokens", "max_tokens", "expected_s", "enqueued_at",
                 "start_by", "future", "pool")

    def __init__(self, user: str, prompt_tokens: int, max_tokens: int, expected_s: float,
                 start_by: float, pool: "Pool"):
        self.user = user
        self.prompt_tokens = prompt_tokens
        self.max_tokens = max_tokens
        self.expected_s = expected_s
        self.enqueued_at = now()
        self.start_by = start_by
        self.future: asyncio.Future = asyncio.get_running_loop().create_future()
        self.pool = pool


class FairQueue:
    """Per-user FIFO queues; the next request comes from the user with the
    fewest tokens served (Sheng et al., "Fairness in Serving LLMs", OSDI '24).

    With one user (an Artillery run) this is plain FIFO. A user who becomes
    active is lifted to the smallest counter among active users, so idle time
    is not banked as credit.
    """

    def __init__(self, fair: bool):
        self.fair = fair
        self._users: Dict[str, deque] = {}
        self._fifo: deque = deque()
        self.vtc: Dict[str, float] = {}
        self._n = 0

    def __len__(self) -> int:
        return self._n

    def push(self, w: Waiter) -> None:
        self._n += 1
        if not self.fair:
            self._fifo.append(w)
            return
        q = self._users.get(w.user)
        if q is None:
            others = [self.vtc.get(u, 0.0) for u in self._users]
            if others:
                self.vtc[w.user] = max(self.vtc.get(w.user, 0.0), min(others))
            q = self._users[w.user] = deque()
        q.append(w)

    def pop(self) -> Optional[Waiter]:
        if self._n == 0:
            return None
        if not self.fair:
            self._n -= 1
            return self._fifo.popleft()
        user = min(self._users, key=lambda u: self.vtc.get(u, 0.0))
        q = self._users[user]
        w = q.popleft()
        if not q:
            del self._users[user]
        self._n -= 1
        return w

    def remove(self, w: Waiter) -> bool:
        if not self.fair:
            try:
                self._fifo.remove(w)
            except ValueError:
                return False
            self._n -= 1
            return True
        q = self._users.get(w.user)
        if not q:
            return False
        try:
            q.remove(w)
        except ValueError:
            return False
        if not q:
            del self._users[w.user]
        self._n -= 1
        return True

    def charge(self, user: str, tokens: float) -> None:
        if self.fair and tokens:
            self.vtc[user] = self.vtc.get(user, 0.0) + tokens
            if len(self.vtc) > 50000:  # bound memory: forget idle users
                active = set(self._users)
                floor = min((self.vtc[u] for u in active), default=0.0)
                self.vtc = {u: v for u, v in self.vtc.items() if u in active or v > floor}

    def waiters(self) -> List[Waiter]:
        if not self.fair:
            return list(self._fifo)
        out = [w for q in self._users.values() for w in q]
        out.sort(key=lambda w: w.enqueued_at)
        return out

    def ahead_of(self, user: str) -> List[Waiter]:
        """Waiters that would be served before a new request from `user`."""
        if not self.fair:
            return list(self._fifo)
        mine = self.vtc.get(user, 0.0)
        if user not in self._users:
            others = [self.vtc.get(u, 0.0) for u in self._users]
            mine = max(mine, min(others)) if others else mine
        return [w for w in self.waiters() if w.user == user or self.vtc.get(w.user, 0.0) <= mine]


# ----------------------------------------------------------------------------
# Pool and lease
# ----------------------------------------------------------------------------
class Lease:
    """One decode slot held by one request. release() is idempotent."""

    _ids = itertools.count(1)

    def __init__(self, pool: "Pool", user: str, prompt_tokens: int, max_tokens: int,
                 expected_s: float, queued_s: float):
        self.id = next(self._ids)
        self.pool = pool
        self.user = user
        self.prompt_tokens = prompt_tokens
        self.max_tokens = max_tokens
        self.expected_s = expected_s
        self.queued_s = queued_s
        self.started_at = now()
        self.last_activity = self.started_at
        self.first_token_at: Optional[float] = None
        self.area_mark = pool.busy_area()   # busy-slot-seconds when decoding began
        self.prefill_s = pool.stats.overhead_s.value + max(prompt_tokens, 1) / pool.stats.prefill_tps.value
        self.tokens_out = 0
        self.charged = pool.stats.expected_tokens(max_tokens) + prompt_tokens
        self.released = False

    def progress(self, tokens: int = 1) -> None:
        t = now()
        if self.first_token_at is None:
            self.first_token_at = t
            self.area_mark = self.pool.busy_area()
        self.tokens_out += tokens
        self.last_activity = t

    def avg_concurrency(self) -> float:
        """Requests sharing the server, averaged over this request's decoding."""
        t0 = self.first_token_at if self.first_token_at is not None else self.started_at
        dt = now() - t0
        own = (self.pool.busy_area() - self.area_mark) / dt if dt > 1e-3 else float(self.pool.busy)
        return self.pool.true_concurrency(own)

    def remaining_s(self, t: float) -> float:
        """Predicted seconds until this slot is free, priced at the server's
        CURRENT concurrency (requests that joined after this one started slow
        it down too)."""
        stats = self.pool.stats
        per_token = stats.latency.seconds_per_token(self.pool.true_concurrency(self.pool.busy))
        if self.first_token_at is None:                # still reading the prompt
            prefill_left = max(0.0, self.started_at + self.prefill_s - t)
            return prefill_left + stats.expected_tokens(self.max_tokens) * per_token
        left = max(0.0, stats.expected_tokens(self.max_tokens) - self.tokens_out)
        return left * per_token

    def release(self, actual_tokens: Optional[int] = None) -> None:
        if self.released:
            return
        self.released = True
        if actual_tokens is not None:
            self.pool.queue.charge(self.user, (actual_tokens + self.prompt_tokens) - self.charged)
        self.pool._release(self)


class Pool:
    def __init__(self, cfg: PoolConfig, settings: Settings):
        self.cfg = cfg
        self.name = cfg.name
        self.slots = cfg.slots
        self.max_queue = cfg.slots * settings.max_queue_per_slot
        self.queue = FairQueue(settings.fair_queuing)
        self.leases: Dict[int, Lease] = {}
        self.breaker = CircuitBreaker(settings.breaker_failures, settings.breaker_open_s)
        # Gateway tasks sharing this pool, each with `slots` of it, spread over
        # `servers` llama-server tasks: each server really runs about
        # busy * gateway_count / servers requests at once.
        self.gateway_count = max(1, settings.gateway_count)
        self.servers = max(1, cfg.servers)
        self._area = 0.0                       # integral of busy over time (slot-seconds)
        self._area_t = now()
        self.stats = PoolStats(cfg, self.full_concurrency())
        self.healthy: Optional[bool] = None   # None until the first health check
        self.health_detail = "not checked yet"
        self.upstream_processing: Optional[float] = None
        self.upstream_deferred: Optional[float] = None
        self.on_down = None                    # set by Scheduler

    # -- state ---------------------------------------------------------------
    @property
    def busy(self) -> int:
        return len(self.leases)

    def accepting(self) -> bool:
        return self.healthy is not False and self.breaker.allow()

    def state(self) -> str:
        if self.healthy is False:
            return "unhealthy"
        self.breaker.allow()
        return self.breaker.state

    # -- concurrency -----------------------------------------------------------
    def full_concurrency(self) -> float:
        """Requests ONE server runs when every slot is busy (its --parallel)."""
        return max(1.0, self.slots * self.gateway_count / self.servers)

    def true_concurrency(self, own: float) -> float:
        """Requests one server runs when this gateway runs `own` in the pool."""
        return min(self.full_concurrency(), max(1.0, own * self.gateway_count / self.servers))

    def busy_area(self) -> float:
        return self._area + self.busy * (now() - self._area_t)

    def _account(self) -> None:
        """Call just before `busy` changes."""
        t = now()
        self._area += self.busy * (t - self._area_t)
        self._area_t = t

    # -- prediction ----------------------------------------------------------
    def predict_start(self, user: str, t: float, before: Optional["Waiter"] = None) -> float:
        """Earliest time a new request from `user` would get a slot.
        With `before`, predict for that queued waiter (only those ahead count)."""
        free = [t] * max(0, self.slots - self.busy)
        running = [t + lease.remaining_s(t) for lease in self.leases.values()]
        heap = free + running
        if not heap:
            return t
        heapq.heapify(heap)
        while len(heap) > self.slots:   # only if slots shrank; keep the earliest
            heapq.heappop(heap)
        for w in self.queue.ahead_of(user):
            if before is not None and (w is before or w.enqueued_at > before.enqueued_at):
                continue
            start = heapq.heappop(heap)
            heapq.heappush(heap, max(start, t) + w.expected_s)
        return max(heapq.heappop(heap), t)

    # -- slots ---------------------------------------------------------------
    def _start(self, user: str, prompt_tokens: int, max_tokens: int, expected_s: float,
               queued_s: float) -> Lease:
        self._account()
        lease = Lease(self, user, prompt_tokens, max_tokens, expected_s, queued_s)
        self.leases[lease.id] = lease
        self.queue.charge(user, lease.charged)
        return lease

    def _release(self, lease: Lease) -> None:
        if lease.id in self.leases:
            self._account()
            del self.leases[lease.id]
        self.dispatch()

    def dispatch(self) -> None:
        """Hand free slots to waiting requests, fairest first."""
        if not self.accepting():
            return
        while self.busy < self.slots and len(self.queue):
            w = self.queue.pop()
            if w is None:
                break
            if w.future.done():          # gave up (timeout, disconnect)
                continue
            if now() > w.start_by + 2.0:
                # Its waiting coroutine is gone or giving up: a slot handed to
                # it would never be used (or released). Skip it.
                w.future.cancel()
                continue
            lease = self._start(w.user, w.prompt_tokens, w.max_tokens, w.expected_s,
                                now() - w.enqueued_at)
            w.future.set_result(lease)

    # -- health --------------------------------------------------------------
    def record_success(self) -> None:
        self.breaker.record_success()

    def record_failure(self) -> None:
        self.stats.failed += 1
        if self.breaker.record_failure() and self.on_down:
            self.on_down(self)

    def set_health(self, healthy: bool, detail: str) -> None:
        was = self.healthy
        self.healthy = healthy
        self.health_detail = detail
        if healthy:
            if was is False:
                # Recovered from a health-check outage: let traffic probe it.
                # (A breaker opened by failing REQUESTS keeps its cool-down:
                # /health can be fine while every chat fails.)
                self.breaker.half_open()
            if was is not True:
                self.dispatch()
        elif was is not False:
            self.breaker.trip()
            if self.on_down:
                self.on_down(self)


# ----------------------------------------------------------------------------
# Scheduler
# ----------------------------------------------------------------------------
class Admission:
    """Where a request will run, and how long it is expected to wait."""

    __slots__ = ("pool", "wait_s", "service_s", "start_by")

    def __init__(self, pool: Pool, wait_s: float, service_s: float, start_by: float):
        self.pool = pool
        self.wait_s = wait_s
        self.service_s = service_s
        self.start_by = start_by


class Ticket:
    """A request waiting for (or holding) a slot."""

    def __init__(self, lease: Optional[Lease] = None, waiter: Optional[Waiter] = None):
        self.lease = lease
        self.waiter = waiter

    def position(self) -> int:
        w = self.waiter
        if w is None or w.future.done():
            return 0
        ahead = w.pool.queue.ahead_of(w.user)
        return sum(1 for x in ahead if x.enqueued_at <= w.enqueued_at)

    def eta_s(self) -> float:
        w = self.waiter
        if w is None or w.future.done():
            return 0.0
        t = now()
        return max(0.0, w.pool.predict_start(w.user, t, before=w) - t)

    def poll(self) -> Optional[Lease]:
        """The lease if one was granted, else None (no waiting). Raises if the
        request was dropped from the line (skipped as stale, or its pool went
        down with nowhere to move it)."""
        if self.lease is not None:
            return self.lease
        fut = self.waiter.future
        if not fut.done():
            return None
        if fut.cancelled():
            raise Overloaded("gave up waiting for a decode slot", retry_after=2)
        self.lease = fut.result()
        return self.lease

    async def wait(self, timeout: float) -> Optional[Lease]:
        """Lease if granted within `timeout`, else None. Raises if dropped."""
        lease = self.poll()
        if lease is not None or timeout <= 0:
            return lease
        await asyncio.wait({self.waiter.future}, timeout=timeout)
        return self.poll()

    def cancel(self, actual_tokens: Optional[int] = None) -> None:
        """Give up the place in line, or the slot if it was already granted.
        Idempotent: safe to call after the lease was released normally."""
        w = self.waiter
        if w is not None:
            if w.future.done():
                if not w.future.cancelled() and w.future.exception() is None:
                    w.future.result().release(actual_tokens)
            else:
                w.future.cancel()
                w.pool.queue.remove(w)
        if self.lease is not None:
            self.lease.release(actual_tokens)


class Scheduler:
    def __init__(self, settings: Settings):
        self.settings = settings
        self.pools: List[Pool] = [Pool(cfg, settings) for cfg in settings.pools]
        for p in self.pools:
            p.on_down = self._pool_down
        self.failovers = 0
        self.requeued = 0
        self.reaped = 0

    def pool(self, name: str) -> Optional[Pool]:
        return next((p for p in self.pools if p.name == name), None)

    def max_context(self) -> int:
        return max(p.cfg.ctx_per_slot for p in self.pools)

    # -- admission -----------------------------------------------------------
    def admit(self, user: str, prompt_tokens: int, max_tokens: int, deadline_s: Optional[float],
              exclude: Tuple[str, ...] = (), queue_budget_s: Optional[float] = None) -> Admission:
        """Pick the pool with the earliest predicted completion, or raise.

        deadline_s: seconds the caller can wait for the WHOLE answer
        (non-streaming), or None for streaming (bytes keep flowing).
        """
        t = now()
        budget = self.settings.queue_max_wait_s if queue_budget_s is None else queue_budget_s
        best: Optional[Tuple[float, int, Pool, float, float]] = None
        soonest_ok: Optional[float] = None
        accepting = 0
        for idx, pool in enumerate(self.pools):
            if pool.name in exclude or not pool.accepting():
                continue
            accepting += 1
            if prompt_tokens + 16 > pool.cfg.ctx_per_slot:
                continue
            start = pool.predict_start(user, t)
            wait = start - t
            free_now = wait <= 1e-6
            # Starting now on a free slot: it shares the server with the
            # requests running now. Waiting: it will run on a full server.
            n = pool.true_concurrency(pool.busy + 1) if free_now else pool.full_concurrency()
            service = pool.stats.expected_service(prompt_tokens, max_tokens, n)
            # Longest acceptable wait: the queue budget and, for a non-streaming
            # answer, what still lets it finish before its deadline with a
            # margin for prediction error. A free slot is never refused for
            # the deadline: on an idle server best effort beats a refusal (the
            # gateway's own deadline then returns what is done).
            max_wait = budget
            if deadline_s is not None and not free_now:
                max_wait = min(budget, deadline_s / self.settings.deadline_safety - service)
            if len(pool.queue) >= pool.max_queue or wait > max_wait:
                # When could this pool take it? When the wait has shrunk to max_wait.
                ok_in = max(1.0, wait - max(0.0, max_wait))
                soonest_ok = ok_in if soonest_ok is None else min(soonest_ok, ok_in)
                continue
            end = start + service
            if best is None or end < best[0]:
                best = (end, idx, pool, wait, service)
        if best is not None:
            _, _, pool, wait, service = best
            return Admission(pool, wait, service, t + self.hold_s(budget, deadline_s, service))
        if accepting == 0:
            raise Unavailable("no inference pool is available", retry_after=clamp_retry_after(
                self.settings.breaker_open_s))
        if soonest_ok is None:
            raise Overloaded("the prompt does not fit any pool's context", retry_after=None)
        raise Overloaded("all inference slots are busy and the queue is full for your deadline",
                         retry_after=clamp_retry_after(soonest_ok))

    def hold_s(self, budget: float, deadline_s: Optional[float], service_s: float) -> float:
        """How long an admitted request keeps its place in line.

        Admission promised a start within `budget`, predicted from average
        speeds. On a busy server some answers run far slower than average
        (Fargate, 200 tokens with every slot busy: 25 s at the median, 44 s at
        p95), so the promise slips; refusing then would send a 429 after the
        client already waited the whole budget. A late start is better: the
        request keeps its place for queue_grace x budget, a non-streaming one
        only while its answer can still finish by its deadline (if it overruns,
        the gateway's own deadline returns what is done). Never less than
        `budget`, so admission itself is unchanged."""
        hold = budget * self.settings.queue_grace
        if deadline_s is not None:
            hold = min(hold, deadline_s - service_s)
        return max(budget, hold)

    def enter(self, adm: Admission, user: str, prompt_tokens: int, max_tokens: int) -> Ticket:
        """Take a free slot now, or join the pool's queue."""
        pool = adm.pool
        if pool.busy < pool.slots and len(pool.queue) == 0:
            return Ticket(lease=pool._start(user, prompt_tokens, max_tokens, adm.service_s, 0.0))
        w = Waiter(user, prompt_tokens, max_tokens, adm.service_s, adm.start_by, pool)
        pool.queue.push(w)
        pool.dispatch()
        return Ticket(waiter=w)

    def reap(self, idle_s: float) -> int:
        """Release leases with no activity for idle_s: a holder that vanished
        without releasing must not shrink capacity forever (the "leaked
        in-flight counter" failure from the Week 12 rate-limiting notes)."""
        t = now()
        stale = [lease for p in self.pools for lease in p.leases.values() if t - lease.last_activity > idle_s]
        for lease in stale:
            lease.release()
        self.reaped += len(stale)
        return len(stale)

    # -- failover --------------------------------------------------------------
    def _pool_down(self, pool: Pool) -> None:
        """Move the requests waiting on a failed pool to a healthy one."""
        for w in pool.queue.waiters():
            if w.future.done():
                pool.queue.remove(w)
                continue
            remaining = w.start_by - now()
            try:
                adm = self.admit(w.user, w.prompt_tokens, w.max_tokens, None, exclude=(pool.name,),
                                 queue_budget_s=max(0.0, remaining))
            except GatewayError as exc:
                pool.queue.remove(w)
                w.future.set_exception(exc)
                continue
            pool.queue.remove(w)
            target = adm.pool
            w.pool = target
            w.expected_s = adm.service_s
            self.requeued += 1
            if target.busy < target.slots and len(target.queue) == 0:
                w.future.set_result(target._start(w.user, w.prompt_tokens, w.max_tokens,
                                                  adm.service_s, now() - w.enqueued_at))
            else:
                target.queue.push(w)
                target.dispatch()

    # -- reporting -------------------------------------------------------------
    def snapshot(self) -> List[dict]:
        out = []
        for p in self.pools:
            rps, tps = p.stats.rolling()
            out.append({
                "name": p.name,              # not the URL: internal addresses stay internal
                "state": p.state(),
                "healthy": p.healthy,
                "health_detail": p.health_detail,
                "slots": p.slots,
                "busy": p.busy,
                "queued": len(p.queue),
                "max_queue": p.max_queue,
                "ctx_per_slot": p.cfg.ctx_per_slot,
                "decode_tokens_per_s_per_request": round(p.stats.latency.tps(p.full_concurrency()), 2),
                "decode_tokens_per_s_alone": round(p.stats.latency.tps(1), 2),
                "token_latency_model_s": dict(zip(("a", "b"), (round(v, 5) for v in p.stats.latency.coefficients()))),
                "prefill_tokens_per_s": round(p.stats.prefill_tps.value, 1),
                "overhead_s": round(p.stats.overhead_s.value, 3),
                "fill_ratio": round(p.stats.fill.value, 3),
                "samples": p.stats.latency.samples,
                "completed": p.stats.completed,
                "failed": p.stats.failed,
                "breaker_trips": p.breaker.trips,
                "rolling_rps": round(rps, 3),
                "rolling_output_tps": round(tps, 2),
                "upstream_processing": p.upstream_processing,
                "upstream_deferred": p.upstream_deferred,
            })
        return out
