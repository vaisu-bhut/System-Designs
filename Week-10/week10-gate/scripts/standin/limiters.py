"""
limiters: the rate-limiting algorithms of Week 10, in plain Python, with an explicit clock.

Every limiter takes the time t (seconds) as an argument instead of reading the clock, so a run is deterministic and a test can replay the same
traffic through every algorithm. The code works with floats, and also with fractions.Fraction, so that tests can use exact arithmetic.
"""
from collections import deque


class FixedWindow:
    """Count the requests in the current window (window k = the seconds from k*window to (k+1)*window). Forgets everything at the boundary."""
    def __init__(self, limit, window=1):
        self.limit, self.window, self.count, self.current = limit, window, 0, None

    def allow(self, t):
        k = int(t // self.window)
        if k != self.current:
            self.current, self.count = k, 0
        if self.count < self.limit:
            self.count += 1
            return True
        return False


class SlidingLog:
    """Keep the timestamp of every accepted request; accept when fewer than `limit` are younger than `window`. Exact, but stores one timestamp per request."""
    def __init__(self, limit, window=1):
        self.limit, self.window, self.log = limit, window, deque()

    def allow(self, t):
        while self.log and self.log[0] <= t - self.window:
            self.log.popleft()
        if len(self.log) < self.limit:
            self.log.append(t)
            return True
        return False


class SlidingCounter:
    """Two counters: this window and the last one. The estimate is current + previous * (the part of the previous window still inside the sliding window)."""
    def __init__(self, limit, window=1):
        self.limit, self.window, self.current, self.count, self.previous = limit, window, None, 0, 0

    def allow(self, t):
        k = int(t // self.window)
        if k != self.current:
            self.previous = self.count if self.current == k - 1 else 0
            self.current, self.count = k, 0
        overlap = 1 - (t - k * self.window) / self.window
        if self.count + self.previous * overlap < self.limit:
            self.count += 1
            return True
        return False


class TokenBucket:
    """A bucket of `burst` tokens that refills at `rate` tokens per second. A request needs `cost` tokens. Idle time is banked, up to the burst size."""
    def __init__(self, rate, burst):
        self.rate, self.burst, self.tokens, self.last = rate, burst, burst, None

    def _refill(self, t):
        if self.last is not None:
            self.tokens = min(self.burst, self.tokens + max(0, t - self.last) * self.rate)      # a clock that steps BACKWARDS must never take tokens away
        self.last = t if self.last is None else max(self.last, t)

    def allow(self, t, cost=1):
        self._refill(t)
        if self.tokens >= cost:
            self.tokens -= cost
            return True
        return False

    def retry_after(self, t, cost=1):
        """Seconds until a request of this cost would be accepted (0 if it would be accepted now). It is exact, so it can go in a Retry-After header."""
        self._refill(t)
        return max(0, (cost - self.tokens) / self.rate)


class LeakyMeter:
    """The leaky bucket used as a METER (GCRA, the generic cell rate algorithm): one number per key, the theoretical arrival time. No queue, no delay: accept or reject."""
    def __init__(self, rate, burst):
        self.T = 1 / rate                       # the emission interval: one request every T seconds
        self.tau = (burst - 1) * self.T         # the tolerance: how early a request may arrive
        self.tat = None                         # the theoretical arrival time of the next request

    def allow(self, t):
        tat = t if self.tat is None else max(self.tat, t)
        if tat - t > self.tau:
            return False
        self.tat = tat + self.T
        return True

    def retry_after(self, t):
        tat = t if self.tat is None else max(self.tat, t)
        return max(0, tat - t - self.tau)


class LeakyQueue:
    """The leaky bucket used as a QUEUE: requests wait in a bounded FIFO that drains at a constant rate. Nothing is dropped until the queue is full, and every request is delayed."""
    def __init__(self, rate, capacity):
        self.T, self.capacity, self.free_at = 1 / rate, capacity, None      # free_at: when the drain will be free to start the next request

    def offer(self, t):
        """Returns the time the request will be served, or None if the queue is full."""
        start = t if self.free_at is None else max(self.free_at, t)
        waiting = 0 if self.free_at is None else max(0, round((self.free_at - t) / self.T, 9))      # rounded: 7.999999999999999 must count as 8
        if waiting >= self.capacity:
            return None
        self.free_at = start + self.T
        return start
