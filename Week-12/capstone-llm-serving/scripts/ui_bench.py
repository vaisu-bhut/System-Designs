"""Run the chat UI and the gateway on this machine, without AWS.

  python scripts/ui_bench.py real [--port 8100] [--llama http://127.0.0.1:8080]
      The real gateway (serving the UI) in front of a llama-server you started
      (see docker-compose.yml for its command line).

  python scripts/ui_bench.py faults [--port 8200]
      Two fake llama-servers instead of the model, for rehearsing the failure
      states the demo should show:
        "gpu" pool  2 slots, fast, crashes partway through every 3rd answer
        "cpu" pool  1 slot, slower, never fails (the fallback)
      In the UI you will see answers restart on the CPU pool after a GPU crash
      ("Recovered: ..."), the queue position when every slot is busy, and 429s
      with an automatic retry when the line is full. The system panel shows
      the circuit breaker and the last minute's outcomes.

  python scripts/ui_bench.py set gpu down|error|crash|ok [--port 8200]
      Change a fake pool of the running fault bench, to rehearse an outage:
        down   its health check fails: the pool shows "Down", traffic moves
        error  every answer fails with HTTP 500: three in a row open the
               circuit breaker ("Circuit open"), then it is probed again
        crash  it drops the connection partway through answers (the gpu
               pool's starting mode: every 3rd answer)
        ok     it never fails
      Either way the user sees answers, never a 5xx.

Then open http://localhost:PORT.
"""
import argparse
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
GATEWAY_DIR = os.path.join(ROOT, "services", "gateway")
TESTS_DIR = os.path.join(ROOT, "tests")

# The fake pools stream this answer word by word (it exercises the renderer).
ANSWER = """## Little's Law, applied to decode slots

**Little's Law** says the average number of requests inside a system equals the arrival rate times the time each one spends there: $L = \\lambda W$.

For a pool of llama-server slots:

1. Measure how long one answer holds a slot, say **20 s** on the CPU pool.
2. Multiply by the arrival rate, say **0.2 requests per second**.
3. The product is the number of busy slots: $0.2 \\times 20 = 4$.

| Pool | Slots | Seconds per answer | Max rate |
|:-----|------:|-------------------:|---------:|
| GPU  | 8     | 4                  | 2.0 / s  |
| CPU  | 4     | 20                 | 0.2 / s  |

```python
import math

def slots_needed(rate_per_s: float, seconds_per_request: float) -> int:
    return math.ceil(rate_per_s * seconds_per_request)
```

> Past that rate a queue only grows, so the gateway answers **429** with `Retry-After` instead of letting requests time out."""


FAULTS = {"down": "loading", "error": "error500", "crash": "drop_after", "ok": "ok"}


def set_fault(port: int, pool: str, fault: str) -> None:
    """Tell a fake pool of the running fault bench to fail (or stop failing)."""
    import httpx

    url = "http://127.0.0.1:{}/fault".format(port + (1 if pool == "gpu" else 2))
    try:
        r = httpx.post(url, json={"mode": FAULTS[fault]}, timeout=5)
    except httpx.HTTPError:
        sys.exit("No fault bench on port {}: start it with  ui_bench.py faults --port {}".format(port, port))
    print("{} pool: {} ({})".format(pool, fault, r.json().get("mode")))


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("mode", choices=["real", "faults", "set"])
    ap.add_argument("pool", nargs="?", choices=["gpu", "cpu"], help="mode set: which fake pool")
    ap.add_argument("fault", nargs="?", choices=list(FAULTS), help="mode set: down | error | crash | ok")
    ap.add_argument("--port", type=int, default=None, help="default 8100 (real) or 8200 (faults, set)")
    ap.add_argument("--llama", default="http://127.0.0.1:8080", help="llama-server URL for mode real")
    ap.add_argument("--slots", type=int, default=4, help="llama-server --parallel (mode real)")
    ap.add_argument("--ctx-per-slot", type=int, default=2048, help="--ctx-size / --parallel (mode real)")
    args = ap.parse_args()
    port = args.port or (8100 if args.mode == "real" else 8200)
    if args.mode == "set":
        if not (args.pool and args.fault):
            ap.error("usage: ui_bench.py set gpu|cpu down|error|crash|ok")
        set_fault(port, args.pool, args.fault)
        return

    env = {
        "UI_DIR": os.path.join(ROOT, "services", "ui"),
        "EMIT_METRICS": "false",
        "SAFETY_MODE": "input_output",
        "HEALTH_POLL_S": "1",
        "METRICS_POLL_S": "2",
        "REQUEST_DEADLINE_S": "50",
    }
    if args.mode == "real":
        env.update({
            "INFERENCE_URL": args.llama,
            "INFERENCE_POOL_LABEL": "Local llama-server (CPU)",
            "INFERENCE_SLOTS": str(args.slots),
            "INFERENCE_CTX_PER_SLOT": str(args.ctx_per_slot),
            "INFERENCE_PRIOR_SOLO_TPS": "20",
            "INFERENCE_PRIOR_DECODE_TPS": "8.5",
            "INFERENCE_PRIOR_PREFILL_TPS": "70",
            "QUEUE_MAX_WAIT_S": "30",
        })
    else:
        sys.path.insert(0, TESTS_DIR)
        from fake_llama import FakeLlama, ServerThread

        gpu = FakeLlama(slots=2, token_s=0.03, ttft_s=0.3, mode="drop_after", drop_after=45,
                        crash_every=3, text=ANSWER, thinking_tokens=12)
        cpu = FakeLlama(slots=1, token_s=0.08, ttft_s=0.8, text=ANSWER, thinking_tokens=12)
        ServerThread(gpu.app(), port + 1).start()
        ServerThread(cpu.app(), port + 2).start()
        env.update({
            "INFERENCE_URL": "http://127.0.0.1:{}".format(port + 1),
            "INFERENCE_POOL_NAME": "gpu", "INFERENCE_POOL_LABEL": "GPU (fake)",
            "INFERENCE_SLOTS": "2", "INFERENCE_CTX_PER_SLOT": "4096",
            "INFERENCE_PRIOR_SOLO_TPS": "33", "INFERENCE_PRIOR_DECODE_TPS": "30",
            "FALLBACK_URL": "http://127.0.0.1:{}".format(port + 2),
            "FALLBACK_POOL_NAME": "cpu", "FALLBACK_POOL_LABEL": "CPU fallback (fake)",
            "FALLBACK_SLOTS": "1", "FALLBACK_CTX_PER_SLOT": "2048",
            "FALLBACK_PRIOR_SOLO_TPS": "12", "FALLBACK_PRIOR_DECODE_TPS": "12",
            "QUEUE_MAX_WAIT_S": "12",
            "MODEL_NAME": "Fake model (fault bench)",
        })
        print("fake gpu pool on :{}, fake cpu pool on :{}".format(port + 1, port + 2), flush=True)

    os.environ.update(env)
    sys.path.insert(0, GATEWAY_DIR)
    os.chdir(GATEWAY_DIR)
    import uvicorn

    print("chat UI on http://localhost:{}".format(port), flush=True)
    uvicorn.run("main:app", host="127.0.0.1", port=port, log_level="warning")


if __name__ == "__main__":
    main()
