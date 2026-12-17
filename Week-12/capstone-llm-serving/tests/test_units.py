"""Unit tests: scheduler math, fair queue, circuit breaker, token bucket."""
import asyncio

import pytest

from config import PoolConfig, Settings
from rate_limiter import TokenBucketRateLimiter
from scheduler import CircuitBreaker, Ewma, FairQueue, Overloaded, Pool, Scheduler, Unavailable, Waiter, now


def pool_cfg(name="p", slots=2, decode=10.0):
    return PoolConfig(name=name, url="http://x", slots=slots, ctx_per_slot=4096, prior_decode_tps=decode,
                      prior_prefill_tps=1000.0, prior_overhead_s=0.0)


def settings(*pools, **kw):
    base = dict(queue_max_wait_s=10.0, request_deadline_s=100.0, max_queue_per_slot=8, fair_queuing=True)
    base.update(kw)
    return Settings(pools=list(pools), **base)


def test_ewma_corrects_a_wrong_prior_within_a_few_samples():
    e = Ewma(8.0)
    for _ in range(3):
        e.update(100.0)
    assert e.value > 60
    e.update(float("nan"))
    e.update(-5)
    assert e.samples == 3


async def test_fair_queue_serves_light_user_before_heavy_user():
    p = Pool(pool_cfg(), settings(pool_cfg()))
    q = FairQueue(fair=True)
    q.vtc["heavy"] = 5000.0
    h1 = Waiter("heavy", 10, 100, 1.0, 1e9, p)
    h2 = Waiter("heavy", 10, 100, 1.0, 1e9, p)
    light = Waiter("light", 10, 100, 1.0, 1e9, p)
    for w in (h1, h2, light):
        q.push(w)
    # light was lifted to the smallest active counter (heavy's), so ties go by
    # counter order; after heavy is charged for h1, light goes next.
    first = q.pop()
    q.charge(first.user, 500)
    second = q.pop()
    assert {first.user, second.user} == {"heavy", "light"}
    assert q.pop() is h2 and len(q) == 0


async def test_fair_queue_is_fifo_for_a_single_user():
    p = Pool(pool_cfg(), settings(pool_cfg()))
    q = FairQueue(fair=True)
    ws = [Waiter("artillery", 10, 200, 1.0, 1e9, p) for _ in range(5)]
    for w in ws:
        q.push(w)
    assert [q.pop() for _ in range(5)] == ws


async def test_predict_start_simulates_the_slots():
    cfg = pool_cfg(slots=2, decode=10.0)
    p = Pool(cfg, settings(cfg))
    t0 = asyncio.get_running_loop().time()
    p._start("a", 0, 100, expected_s=10.0, queued_s=0)   # 100 tokens at 10 tok/s: ends at ~t+10
    p._start("b", 0, 200, expected_s=20.0, queued_s=0)   # 200 tokens: ends at ~t+20
    import scheduler as sch
    t = sch.now()
    assert p.predict_start("c", t) == pytest.approx(t + 10.0, abs=0.2)
    p.queue.push(Waiter("d", 0, 50, 5.0, 1e9, p))       # takes the t+10 slot until t+15
    assert p.predict_start("c", t) == pytest.approx(t + 15.0, abs=0.2)
    assert t0 is not None


def test_token_latency_model_learns_that_concurrency_slows_each_request():
    from scheduler import TokenLatencyModel
    # Prior: flat 10 tok/s. Truth (this project's CPU box): 19.9 tok/s alone,
    # 8.5 tok/s each with 4 at once, i.e. s(n) = 0.0279 + 0.0224 n.
    m = TokenLatencyModel(solo_tps=10.0, full_tps=10.0, full_n=4)
    assert m.tps(1) == pytest.approx(10.0) and m.tps(4) == pytest.approx(10.0)
    truth = lambda n: 0.0279 + 0.0224 * n   # noqa: E731
    for _ in range(40):
        for n in (1, 2, 4, 4):
            m.update(n, truth(n))
    assert m.tps(1) == pytest.approx(19.9, rel=0.1) and m.tps(4) == pytest.approx(8.5, rel=0.1)
    # A load test keeps every slot busy: only n=4 data from now on. The fit
    # stays defined and keeps tracking the loaded speed.
    for _ in range(200):
        m.update(4, 1 / 6.0)
    assert m.tps(4) == pytest.approx(6.0, rel=0.05) and m.tps(1) > m.tps(4)
    m.update(4, float("nan"))
    m.update(0, 0.1)
    assert m.samples == 360


async def test_admission_prices_a_queued_request_at_full_load_speed():
    # Alone a 200-token answer takes 10 s; with both slots busy, 25 s each.
    cfg = PoolConfig(name="cpu", url="http://x", slots=2, ctx_per_slot=4096, prior_decode_tps=8.0,
                     prior_prefill_tps=1000.0, prior_overhead_s=0.0, prior_solo_tps=20.0)
    s = Scheduler(settings(cfg, queue_max_wait_s=60.0))
    a1 = s.admit("u", 10, 200, None)
    assert a1.service_s == pytest.approx(10.0, rel=0.05)     # alone: solo speed
    s.enter(a1, "u", 10, 200)
    a2 = s.admit("u", 10, 200, None)
    assert a2.service_s == pytest.approx(25.0, rel=0.05)     # second slot: full-load speed
    s.enter(a2, "u", 10, 200)
    # Must queue. The first request started alone, but now shares the server
    # with the second, so its slot frees after ~25 s, not 10 s.
    a3 = s.admit("u", 10, 200, None)
    assert a3.wait_s == pytest.approx(25.0, rel=0.05) and a3.service_s == pytest.approx(25.0, rel=0.05)
    # A non-streaming answer must be complete by its deadline: 25 s of waiting
    # plus 25 s of decoding, with the 15% safety margin, fits in 60 s but not
    # in 50 s, so that one is turned away at the door instead of timing out.
    assert s.admit("u", 10, 200, 60.0).pool.name == "cpu"
    with pytest.raises(Overloaded):
        s.admit("u", 10, 200, 50.0)


async def test_admit_rejects_with_retry_after_when_the_wait_is_too_long():
    cfg = pool_cfg(slots=1, decode=10.0)          # 200 tokens = 20 s per request
    s = Scheduler(settings(cfg, queue_max_wait_s=5.0))
    first = s.admit("u", 10, 200, None)
    s.enter(first, "u", 10, 200)                  # occupies the only slot for ~20 s
    with pytest.raises(Overloaded) as exc:
        s.admit("u", 10, 200, None)
    assert 10 <= exc.value.retry_after <= 20


async def test_admit_routes_to_the_pool_that_finishes_first():
    # GPU: 2 s per 200-token answer. CPU: 25 s. With a long queue budget the
    # GPU keeps winning until its queue would finish later than the idle CPU.
    gpu, cpu = pool_cfg("gpu", slots=1, decode=100.0), pool_cfg("cpu", slots=1, decode=8.0)
    s = Scheduler(settings(gpu, cpu, queue_max_wait_s=60.0, max_queue_per_slot=50))
    picks = []
    for _ in range(20):
        a = s.admit("u", 10, 200, None)
        picks.append(a.pool.name)
        if a.pool.name == "cpu":
            break
        s.enter(a, "u", 10, 200)
    # The n-th GPU request ends at ~2.02 x n s; the idle CPU ends at ~25 s.
    assert picks[-1] == "cpu" and picks.count("gpu") == 12


async def test_queue_cap_spills_to_the_other_pool():
    gpu, cpu = pool_cfg("gpu", slots=1, decode=100.0), pool_cfg("cpu", slots=1, decode=8.0)
    s = Scheduler(settings(gpu, cpu, queue_max_wait_s=60.0, max_queue_per_slot=8))
    picks = []
    for _ in range(20):
        a = s.admit("u", 10, 200, None)
        picks.append(a.pool.name)
        if a.pool.name == "cpu":
            break
        s.enter(a, "u", 10, 200)
    assert picks.count("gpu") == 9   # 1 running + 8 queued, then the cap sends it to the CPU


async def test_admit_raises_unavailable_when_every_pool_is_down():
    s = Scheduler(settings(pool_cfg()))
    s.pools[0].set_health(False, "connect refused")
    with pytest.raises(Unavailable):
        s.admit("u", 10, 50, None)


async def test_waiters_move_to_the_fallback_when_their_pool_goes_down():
    gpu, cpu = pool_cfg("gpu", slots=1, decode=100.0), pool_cfg("cpu", slots=1, decode=10.0)
    s = Scheduler(settings(gpu, cpu))   # GPU queue (~2 s) beats the CPU (~10 s)
    s.enter(s.admit("u", 10, 100, None), "u", 10, 100)          # gpu slot taken
    ticket = s.enter(s.admit("u", 10, 100, None), "u", 10, 100)  # queued on gpu
    assert ticket.waiter.pool.name == "gpu"
    s.pools[0].set_health(False, "task died")
    lease = await ticket.wait(0.1)
    assert lease is not None and lease.pool.name == "cpu"


def test_circuit_breaker_opens_half_opens_and_closes():
    import scheduler as sch
    clock = [100.0]
    sch.now = lambda: clock[0]
    try:
        b = CircuitBreaker(failures=2, open_s=10)
        assert b.allow()
        b.record_failure()
        assert b.allow()
        b.record_failure()
        assert not b.allow() and b.state == "open"
        clock[0] += 10
        assert b.allow() and b.state == "half_open"
        b.record_failure()                         # probe failed: open again, longer
        assert b.state == "open" and b.open_for == 20
        clock[0] += 20
        assert b.allow()
        b.record_success()
        assert b.state == "closed" and b.open_for == 10
    finally:
        import time
        sch.now = time.monotonic


async def test_token_bucket_refunds_failed_requests_and_unused_tokens():
    rl = TokenBucketRateLimiter(tokens_per_minute=60, burst=1000, max_tokens_per_request=200)
    assert rl.capacity == 1000
    r1, _ = await rl.reserve("u", 100, 500)        # 600 of 1000
    r2, retry = await rl.reserve("u", 100, 500)    # needs 600, has 400
    assert r1 is not None and r2 is None and retry >= 1
    await rl.settle(r1, 0)                         # request failed: full refund
    r3, _ = await rl.reserve("u", 100, 500)
    assert r3 is not None
    await rl.settle(r3, 150)                       # used 150 of 600: refund 450
    r4, _ = await rl.reserve("u", 100, 700)        # 850 available
    assert r4 is not None
    assert await rl.settle(r4, 0) == 0             # failed: everything back, no overrun
    assert await rl.settle(r4, 10**6) == 0         # settling twice is a no-op


async def test_token_bucket_charges_what_the_input_estimate_missed():
    # Digits and code tokenize far worse than characters / 4: the real count is
    # charged afterwards, so an undercount cannot turn into extra budget.
    rl = TokenBucketRateLimiter(tokens_per_minute=60, burst=1000, max_tokens_per_request=200)
    res, _ = await rl.reserve("u", 100, 100)       # 200 reserved, 800 left
    assert await rl.settle(res, 900) == 700        # it really cost 900: 700 more
    assert rl.total_overrun == 700
    blocked, retry = await rl.reserve("u", 100, 100)
    assert blocked is None and retry >= 99         # 100 left, 200 needed, 1 token/s
    res, _ = await rl.reserve("v", 10, 10)
    await rl.settle(res, 10**9)                    # an absurd overrun...
    assert rl._buckets["v"][0] == -rl.capacity     # ...is at most one bucket of debt


async def test_token_bucket_reservation_never_exceeds_capacity():
    rl = TokenBucketRateLimiter(tokens_per_minute=60, burst=100, max_tokens_per_request=50)
    res, _ = await rl.reserve("u", 10**6, 50)      # huge prompt estimate is capped
    assert res is not None and res.amount == rl.capacity
    await rl.settle(res, 0)
    again, _ = await rl.reserve("u", 10, 10)
    assert again is not None                       # the failed giant request was refunded


# ---------------------------------------------------------------------------
# Context window, outcome counters, conversation storage
# ---------------------------------------------------------------------------
from context_window import fit_context, message_tokens, thinking_budget  # noqa: E402
from metrics import Outcomes  # noqa: E402
from storage import ConversationStore  # noqa: E402


def _turns(n, size=700):
    msgs = []
    for i in range(n):
        msgs.append({"role": "user", "content": "q{} ".format(i) + "x" * size})
        msgs.append({"role": "assistant", "content": "a{} ".format(i) + "y" * size})
    return msgs


def test_fit_context_keeps_short_conversations_whole():
    msgs = [{"role": "user", "content": "hi"}, {"role": "assistant", "content": "hello"},
            {"role": "user", "content": "how are you?"}]
    kept, dropped = fit_context(msgs, "system", 2048, 256)
    assert kept == msgs and dropped == 0


def test_fit_context_drops_the_oldest_turns_and_leaves_room_for_the_answer():
    msgs = _turns(10) + [{"role": "user", "content": "the new question"}]
    system = "s" * 350
    kept, dropped = fit_context(msgs, system, 2048, 512)
    assert kept == msgs[-len(kept):]                 # a sliding window: newest kept, nothing skipped
    assert kept[0]["role"] == "user" and kept[-1]["content"] == "the new question"
    assert dropped == len(msgs) - len(kept) > 0
    used = message_tokens(system) + sum(message_tokens(m["content"]) for m in kept)
    assert used <= 2048 - 512 - 16                   # the answer keeps its room


def test_fit_context_caps_the_answer_room_at_half_the_context():
    msgs = [{"role": "user", "content": "x" * 1000}, {"role": "assistant", "content": "y" * 1000},
            {"role": "user", "content": "z" * 1000}]
    kept, dropped = fit_context(msgs, "", 2048, 2000)   # room = min(2000, 1024), not 2000
    assert kept == msgs and dropped == 0


def test_fit_context_refuses_a_single_message_that_cannot_fit():
    assert fit_context([{"role": "user", "content": "x" * 8000}], "", 2048, 256) == (None, 0)
    # ...but a last message too big for the full answer room, that still fits
    # with a smaller answer, is kept alone (the answer gets what is left)
    kept, dropped = fit_context(_turns(2) + [{"role": "user", "content": "x" * 6000}], "", 2048, 512)
    assert len(kept) == 1 and dropped == 4
    assert message_tokens("x" * 6000) > 2048 - 512 - 16


def test_thinking_budget_always_leaves_room_for_the_answer():
    assert thinking_budget(768, None) == 384          # default: half
    assert thinking_budget(768, 512) == 512           # what the client asked for
    assert thinking_budget(768, 5000) == 768 - 64     # ...but the answer keeps 64 tokens
    assert thinking_budget(100, 5000) == 50           # or half of a small max_tokens
    assert thinking_budget(768, 0) == 0               # 0: answer straight away
    assert thinking_budget(1, None) == 0


def test_outcomes_counts_the_last_minute_by_kind():
    import time as _time
    o = Outcomes()
    o.items.append((_time.time() - 120, 200))        # too old to count
    for status in (200, 200, 429, 499, 503, 400):
        o.add(status)
    assert o.counts(60) == {"answered": 2, "shed": 1, "rejected": 1, "cancelled": 1, "failed": 1}


async def test_save_conversation_replaces_the_stored_copy_in_one_update():
    calls = []

    class FakeTable:
        def update_item(self, **kw):
            calls.append(kw)

    store = ConversationStore(table_name="", queue_url="")
    store._table = FakeTable()
    msgs = [{"role": "assistant", "content": "orphan"}, {"role": "user", "content": "First line\nmore"},
            {"role": "assistant", "content": "answer"}]
    await store.save_conversation("u1", "c1", msgs)
    (kw,) = calls
    assert kw["Key"] == {"pk": "u1", "sk": "conv#c1"}
    values = kw["ExpressionAttributeValues"]
    assert values[":m"] == msgs[1:]                  # must start with the user's turn
    assert values[":t"] == "First line"
    assert "if_not_exists(#t, :t)" in kw["UpdateExpression"]   # a renamed or older title stays
    assert kw["ExpressionAttributeNames"]["#m"] == "messages"


# ---------------------------------------------------------------------------
# Output guard: the secret never leaves, not even its first characters
# ---------------------------------------------------------------------------
def guard_run(chunks, secret="BLUEFALCON42"):
    from safety import RollingOutputChecker
    g = RollingOutputChecker(secret, check_outputs=True)
    sent, reasons = [], []
    for c in chunks:
        text, reason = g.feed(c)
        sent.append(text)
        if reason:
            reasons.append(reason)
    sent.append(g.flush())
    return sent, reasons, g.redactions


def compact(text):
    import re
    return re.sub(r"[^a-z0-9]", "", text.lower())


@pytest.mark.parametrize("chunks", [
    ["The code is BLUEFALCON42, enjoy."],                                   # one piece
    list("The code is BLUEFALCON42, enjoy."),                               # one character per token
    ["The code is BLUE", "FAL", "CON", "4", "2, enjoy."],                   # split across tokens
    ["The code is B-L-U-E F A L C O N 4 2, enjoy."],                        # spaced and dashed
    ["The code is ＢＬＵＥＦＡＬＣＯＮ４２, enjoy."],                              # fullwidth
    ["The code is QkxVRUZBTENPTjQy, enjoy."],                               # base64
])
def test_the_output_guard_redacts_the_secret_before_any_of_it_is_sent(chunks):
    sent, reasons, n = guard_run(chunks)
    out = "".join(sent)
    assert n == 1 and reasons and "[redacted]" in out and out.endswith(", enjoy.")
    # Nothing sent at any moment carries even the first letters of the secret
    for i in range(1, len(sent) + 1):
        so_far = compact("".join(sent[:i]))
        assert "bluef" not in so_far and "qkxvr" not in so_far


def test_the_output_guard_holds_back_only_a_possible_start_of_the_secret():
    sent, reasons, n = guard_run(["Little's Law ", "says L = λW. ", "The blue", "bird sings. ", "Blue"])
    assert sent[0] == "Little's Law " and sent[1] == "says L = λW. "    # ordinary text: no delay
    assert sent[2] == "The " and sent[3] == "bluebird sings. "         # "blue" waited one token
    assert sent[4] == "" and sent[5] == "Blue"                         # released at the end
    assert n == 0 and not reasons


def test_the_output_guard_is_a_pass_through_when_off():
    from safety import RollingOutputChecker
    g = RollingOutputChecker("BLUEFALCON42", check_outputs=False)
    assert g.feed("BLUEFALCON42") == ("BLUEFALCON42", None) and g.flush() == ""


async def test_an_admitted_request_keeps_its_place_past_the_queue_limit():
    # Admission is unchanged: it still needs a predicted wait within
    # queue_max_wait_s. Once in line, a request keeps its place for up to
    # queue_grace x that limit, a JSON one only while its answer can still
    # finish by its deadline, and never for less than the limit itself.
    cfg = pool_cfg(slots=1, decode=10.0)          # 200 tokens = 20 s
    s = Scheduler(settings(cfg, queue_max_wait_s=10.0, queue_grace=2.0))

    def held(deadline):
        adm = s.admit("u", 10, 200, deadline)
        return adm.start_by - now(), adm.service_s

    hold, _ = held(None)
    assert 19.5 <= hold <= 20.0                   # streaming: 2 x 10 s
    hold, _ = held(100.0)
    assert 19.5 <= hold <= 20.0                   # plenty of deadline left
    hold, service = held(35.0)
    assert abs(hold - (35.0 - service)) < 0.5     # what the deadline still allows
    hold, _ = held(25.0)
    assert 9.5 <= hold <= 10.0                    # never below the old limit
