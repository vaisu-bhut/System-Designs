"""Calibrate the two Artillery files from the system's measured capacity.

The TAs run load-test-containment.yml, which must stay well below capacity,
and load-test.yml, which must exceed it, against the public ALB. Both rates
come from this script:

  python scripts/calibrate_load_tests.py --url http://$ALB_DNS --label aws --write
      Measure the deployed system, rewrite both files, and write the
      numbers sheet load-test/results/numbers-aws.md. Run after every deploy.

  python scripts/calibrate_load_tests.py --url http://localhost:8081 --label local --emit DIR
      The same against the local bench. Calibrated copies go to DIR, so the
      committed files keep the cloud rates.

  python scripts/calibrate_load_tests.py --predict --write [--context use_gpu=false]
      No network: predict from the stack's SPEC defaults and first-guess
      speeds (PRIORS in cdk/stack.py). The committed files start from this.

How the rates are set:
  capacity     the sum over pools of slots / seconds per answer with every
               slot busy (Little's Law at saturation). The gateway reports it
               per pool at GET /v1/capacity, fitted from llama-server's own
               timings; this script first loads the system so the fit is fresh.
  containment  0.5 x capacity for 240 s: the queue stays near zero.
  collapse     3 x capacity for 60 s: the gateway must turn the excess away
               with 429 + Retry-After, never a 5xx.
Artillery sends everything as one user ("artillery"), so the containment
rate is also checked against the gateway's per-user token budget.
"""
import argparse
import ast
import asyncio
import datetime
import os
import shutil
import statistics
import sys
import textwrap
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
LOAD_TEST_DIR = os.path.join(ROOT, "load-test")
RESULTS_DIR = os.path.join(LOAD_TEST_DIR, "results")
STACK_PY = os.path.join(ROOT, "cdk", "stack.py")

MAX_TOKENS = 200            # what the TAs' Artillery requests ask for
PROMPT_TOKENS = 60          # a prompts.csv question plus the system prompt, rounded up
OVERHEAD_S = 0.1            # gateway + network per request (the gateway's own prior)
CONTAINMENT_SECONDS, COLLAPSE_SECONDS = 240, 60
CONTAINMENT_FACTOR, COLLAPSE_FACTOR = 0.5, 3.0
BUDGET_SHARE = 0.8          # containment may use at most this share of the per-user budget

# The measurement prompt of scripts/measure_throughput.py: long answers, so
# every request really uses its 200 tokens.
PROMPT = ("Explain in detail how TCP congestion control works, including slow start, "
          "congestion avoidance, fast retransmit and fast recovery.")


# ---------------------------------------------------------------------------
# Capacity: predicted from the stack, or measured by the gateway
# ---------------------------------------------------------------------------
def stack_literals(path: str = STACK_PY) -> dict:
    """PRIORS and DEFAULTS from cdk/stack.py, read without importing aws_cdk."""
    with open(path, encoding="utf-8") as f:
        tree = ast.parse(f.read())
    found = {}
    for node in tree.body:
        if isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name):
            if node.targets[0].id in ("PRIORS", "DEFAULTS"):
                found[node.targets[0].id] = ast.literal_eval(node.value)
    return found


def predict_pools(overrides: dict = None, max_tokens: int = MAX_TOKENS) -> list:
    """Per-pool capacity from the SPEC defaults (plus -c style overrides) and
    the first-guess speeds the gateway also starts from."""
    lit = stack_literals()
    spec = dict(lit["DEFAULTS"], **(overrides or {}))
    priors = lit["PRIORS"]
    pools = []
    if spec["use_gpu"].lower() == "true":
        pools.append(("gpu", int(spec["gpu_slots"]), int(spec["gpu_count"])))
    pools.append(("cpu", int(spec["inference_slots"]), int(spec["inference_count"])))
    out = []
    for name, per_server, servers in pools:
        p = priors[name]
        alone_tps = p["solo_tps"]
        full_tps = p["solo_tps"] / (1 + p["contention"] * (per_server - 1))
        fixed = OVERHEAD_S + PROMPT_TOKENS / p["prefill_tps"]
        out.append(pool_entry(name, per_server * servers, fixed + max_tokens / full_tps,
                              fixed + max_tokens / alone_tps, full_tps, alone_tps, samples=0))
    return out


def pool_entry(name, slots, at_load_s, alone_s, tps_load, tps_alone, samples, state="closed") -> dict:
    rps = slots / at_load_s if at_load_s > 0 and state != "open" and state != "unhealthy" else 0.0
    return {"name": name, "state": state, "slots": int(slots), "seconds_at_load": at_load_s,
            "seconds_alone": alone_s, "tps_at_load": tps_load, "tps_alone": tps_alone,
            "rps": rps, "samples": samples}


def pools_from_capacity(cap: dict) -> list:
    """The pools of GET /v1/capacity in this script's shape."""
    return [pool_entry(p["name"], p["slots_total"], p["seconds_per_request_at_load"],
                       p["seconds_per_request_alone"], p["decode_tokens_per_s_per_request"],
                       p["decode_tokens_per_s_alone"], p.get("measured_samples", 0), p.get("state", "closed"))
            for p in cap["pools"]]


# ---------------------------------------------------------------------------
# Rates
# ---------------------------------------------------------------------------
def plan(pools: list, budget_tpm: int = None, max_tokens: int = MAX_TOKENS,
         containment_factor: float = CONTAINMENT_FACTOR, collapse_factor: float = COLLAPSE_FACTOR) -> dict:
    """Arrival rates for both tests, and the checks behind them."""
    capacity = sum(p["rps"] for p in pools)
    if capacity <= 0:
        raise ValueError("no pool is accepting requests: nothing to calibrate against")
    tokens_per_request = PROMPT_TOKENS + max_tokens
    contain_rate = capacity * containment_factor
    notes = []
    if budget_tpm:
        ceiling = BUDGET_SHARE * budget_tpm / 60.0 / tokens_per_request
        if contain_rate > ceiling:
            notes.append("containment lowered from {:.2f}/s to {:.2f}/s to stay under {:.0%} of the "
                         "per-user budget ({:,} tokens/min); raise rate_limit_tpm to test at half of "
                         "capacity".format(contain_rate, ceiling, BUDGET_SHARE, budget_tpm))
            contain_rate = ceiling
    collapse_rate = capacity * collapse_factor
    contain_n = max(1, round(contain_rate * CONTAINMENT_SECONDS))
    collapse_n = max(1, round(collapse_rate * COLLAPSE_SECONDS))
    first = pools[0]
    return {
        "capacity_rps": capacity,
        "slots": sum(p["slots"] for p in pools),
        "pools": pools,
        "tokens_per_request": tokens_per_request,
        "budget_tpm": budget_tpm,
        "notes": notes,
        "containment": {"duration": CONTAINMENT_SECONDS, "arrivals": contain_n,
                        "rate": contain_n / CONTAINMENT_SECONDS, "factor": contain_n / CONTAINMENT_SECONDS / capacity,
                        # Little's Law on the pool that takes the work first
                        "busy_slots": contain_n / CONTAINMENT_SECONDS * first["seconds_at_load"],
                        "tokens_per_min": contain_n / CONTAINMENT_SECONDS * tokens_per_request * 60},
        "collapse": {"duration": COLLAPSE_SECONDS, "arrivals": collapse_n,
                     "rate": collapse_n / COLLAPSE_SECONDS, "factor": collapse_n / COLLAPSE_SECONDS / capacity,
                     "slots_needed": collapse_n / COLLAPSE_SECONDS * first["seconds_at_load"],
                     # a refused request gets its tokens back at once: only answers count
                     "tokens_per_min": min(collapse_n / COLLAPSE_SECONDS, capacity) * tokens_per_request * 60},
    }


# ---------------------------------------------------------------------------
# Output: the Artillery files and the numbers sheet
# ---------------------------------------------------------------------------
YAML_BODY = """config:
  target: "http://localhost:8000"
  http:
    timeout: 180          # Artillery's default is 10 s: far too short for an LLM
  phases:
    - name: "{phase}"
      duration: {duration}
      arrivalCount: {arrivals}
  payload:
    path: "prompts.csv"
    fields:
      - "prompt"
    order: sequence
    skipHeader: true
scenarios:
  - name: "chat"
    flow:
      - post:
          url: "/v1/chat"
          json:
            messages:
              - role: "user"
                content: "{{{{ prompt }}}}"
            max_tokens: 200
            stream: false
            user_id: "artillery"
"""


def pool_lines(p: dict) -> str:
    return "#   {} pool: {} slots, {:.1f} s per {}-token answer with all busy -> {:.2f} requests/s".format(
        p["name"], p["slots"], p["seconds_at_load"], MAX_TOKENS, p["rps"])


def comment(*sentences: str) -> list:
    """Sentences as '# ' comment lines, wrapped like the class's files."""
    return ["# " + line for s in sentences for line in textwrap.wrap(s, 74)]


def artillery_yaml(kind: str, cal: dict, source: str) -> str:
    t = cal[kind]
    first = cal["pools"][0]
    head = comment("{} test: arrivals {} what the system can serve. Rates from "
                   "scripts/calibrate_load_tests.py, {}.".format(
                       "COLLAPSE" if kind == "collapse" else "CONTAINMENT",
                       "above" if kind == "collapse" else "well below", source))
    head += ["#"] + [pool_lines(p) for p in cal["pools"]]
    head.append("#   max sustainable rate = sum of slots / seconds per answer = {:.2f} requests/s".format(
        cal["capacity_rps"]))
    head.append("#")
    if kind == "collapse":
        head += comment(
            "{} arrivals over {} s = {:.2f} requests/s, {:.1f}x capacity. Little's Law: {:.2f}/s x {:.1f} s = "
            "about {:.0f} {}-pool slots needed; the system has {}.".format(
                t["arrivals"], t["duration"], t["rate"], t["factor"], t["rate"], first["seconds_at_load"],
                t["slots_needed"], first["name"], slot_mix(cal)),
            "Expect answers up to capacity and the rest turned away at once with 429 + Retry-After. "
            "Never a 5xx, never a load balancer timeout.")
    else:
        head += comment(
            "{} arrivals over {} s = {:.2f} requests/s, {:.0%} of capacity: the queue stays near zero. "
            "Little's Law: {:.2f}/s x {:.1f} s = at most {:.1f} of the {} {} slots busy.".format(
                t["arrivals"], t["duration"], t["rate"], t["factor"], t["rate"], first["seconds_at_load"],
                t["busy_slots"], first["slots"], first["name"]),
            "Expect every request answered (200).")
    head += ["# arrivalCount, not arrivalRate: Artillery 2 needs a whole-number arrivalRate."]
    head += ["#", "# Recalibrate after every deploy:",
             "#   python scripts/calibrate_load_tests.py --url http://$ALB_DNS --label aws --write",
             "# Run: artillery run --target http://$ALB_DNS load-test/{}".format(file_for(kind))]
    return "\n".join(head) + "\n" + YAML_BODY.format(phase=kind, duration=t["duration"], arrivals=t["arrivals"])


def slot_mix(cal: dict) -> str:
    return " + ".join("{} {}".format(p["slots"], p["name"]) for p in cal["pools"]) + " slots"


def file_for(kind: str) -> str:
    return "load-test.yml" if kind == "collapse" else "load-test-containment.yml"


def whole_rate(t: dict, capacity: float) -> str:
    """The nearest whole-number arrivalRate for a test, and what it means."""
    whole = round(t["rate"])
    if whole < 1:
        return "none fits ({:.2f}/s; `arrivalRate: 1` would be {:.1f}× capacity), so keep `arrivalCount`".format(
            t["rate"], 1 / capacity)
    factor = whole / capacity
    return "`arrivalRate: {}` for {} s ({} arrivals, {})".format(
        whole, t["duration"], whole * t["duration"],
        "{:.0%} of capacity".format(factor) if factor < 1 else "{:.1f}× capacity".format(factor))


def numbers_sheet(cal: dict, source: str, target: str, measured: dict = None,
                  label: str = "aws", test_dir: str = "load-test") -> str:
    c, k = cal["containment"], cal["collapse"]
    lines = [
        "# Load-test numbers: {}".format(source),
        "",
        "Generated {} by `scripts/calibrate_load_tests.py`{}.".format(
            datetime.datetime.now().strftime("%Y-%m-%d %H:%M"), " against `{}`".format(target) if target else ""),
        "",
        "## Capacity",
        "",
        "| Pool | Slots | Seconds per answer, alone | Seconds per answer, all slots busy | Tokens/s per request, alone / all busy | Max sustainable rate | Samples |",
        "|---|---:|---:|---:|---:|---:|---:|",
    ]
    for p in cal["pools"]:
        lines.append("| {} ({}) | {} | {:.1f} | {:.1f} | {:.1f} / {:.1f} | {:.3f} requests/s | {} |".format(
            p["name"], p["state"], p["slots"], p["seconds_alone"], p["seconds_at_load"], p["tps_alone"],
            p["tps_at_load"], p["rps"], p["samples"] or "prior"))
    lines += [
        "",
        "Max sustainable rate = Σ slots ÷ seconds per answer with all slots busy = **{:.2f} requests/s** "
        "({:.0f} tokens/s at {} tokens per answer). Answers are planned at the full {} tokens, so this is "
        "a floor: shorter answers free their slots sooner.".format(
            cal["capacity_rps"], cal["capacity_rps"] * MAX_TOKENS, MAX_TOKENS, MAX_TOKENS),
        "",
        "## The two tests",
        "",
        "| File | `duration` | `arrivalCount` | Rate | Share of capacity | Expected |",
        "|---|---:|---:|---:|---:|---|",
        "| `load-test-containment.yml` | {} | {} | {:.2f}/s | {:.0%} | every request answered (200); at most {:.1f} slots busy |".format(
            c["duration"], c["arrivals"], c["rate"], c["factor"], c["busy_slots"]),
        "| `load-test.yml` | {} | {} | {:.2f}/s | {:.1f}× | answers up to capacity, the rest 429 + Retry-After at once; no 5xx |".format(
            k["duration"], k["arrivals"], k["rate"], k["factor"]),
        "",
        "Both files set `arrivalCount` over `duration`, not `arrivalRate`: Artillery 2 needs a whole-number "
        "`arrivalRate` (a fraction such as 1.5 stops the run at once with `AssertionError: 1.5 === 2`). "
        "If your configuration takes `arrivalRate`, the nearest whole numbers are: containment {}; collapse {}.".format(
            whole_rate(c, cal["capacity_rps"]), whole_rate(k, cal["capacity_rps"])),
        "",
    ]
    if cal["budget_tpm"]:
        over = k["tokens_per_min"] > cal["budget_tpm"]
        lines += ["Per-user budget: Artillery sends everything as `artillery`. Containment uses about "
                  "{:,.0f} tokens/min of its {:,} ({:.0%}). In the collapse test only answered requests "
                  "spend tokens (a refusal is refunded at once), about {:,.0f}/min, so {}.".format(
                      c["tokens_per_min"], cal["budget_tpm"], c["tokens_per_min"] / cal["budget_tpm"],
                      k["tokens_per_min"],
                      "some of its 429s will be `rate_limited` rather than `overloaded`" if over else
                      "its 429s come from capacity (`overloaded`), not from the per-user limit"), ""]
    for note in cal["notes"]:
        lines += ["Note: " + note, ""]
    if measured:
        lines += ["## Measurement (`measure_throughput.py` phases)", "",
                  "| Phase | Requests ok / failed | Output tokens, median | Time to first token, median | "
                  "Tokens/s per request, median | Seconds per request, median |",
                  "|---|---:|---:|---:|---:|---:|"]
        for phase, r in measured.items():
            if r:
                lines.append("| {} | {} / {} | {:.0f} | {:.0f} ms | {:.1f} | {:.1f} |".format(
                    phase, r["ok"], r["failed"], r["tokens"], r["ttft_ms"], r["tps"], r["wall"]))
        lines.append("")
    run = {"target": target or "http://$ALB_DNS", "label": label, "test_dir": test_dir}
    lines += [
        "## Run them",
        "",
        "```",
        "artillery run --target {target} --output load-test/results/{label}-containment.json "
        "{test_dir}/load-test-containment.yml".format(**run),
        "artillery run --target {target} --output load-test/results/{label}-collapse.json "
        "{test_dir}/load-test.yml".format(**run),
        "python scripts/summarize_artillery.py \"load-test/results/{label}-*.json\" "
        "--append load-test/results/numbers-{label}.md".format(**run),
        "```",
        "",
        "Wait until `/v1/status` shows no busy slots between the two runs. The last command "
        "adds the results to this sheet.",
        "",
        "## What to watch on `/metrics`",
        "",
        "| Metric | During containment | During collapse |",
        "|---|---|---|",
        "| `gateway_requests_total{status=\"200\"}` | rises with every arrival | rises at capacity |",
        "| `gateway_requests_total{status=\"429\"}`, `gateway_rejections_total{reason}` | flat | the excess, at once (`overloaded`) |",
        "| `gateway_requests_total{status=~\"5..\"}` | 0 | 0 |",
        "| `gateway_queue_wait_seconds` | near 0 | bounded by `queue_max_wait_s` |",
        "| `llamacpp:requests_processing{pool}` | a few slots busy | every slot busy |",
        "| `llamacpp:requests_deferred{pool}` | 0 | 0: nothing waits hidden inside llama-server |",
        "",
    ]
    return "\n".join(lines)


def write_outputs(cal: dict, source: str, target: str, measured: dict, label: str,
                  write: bool, emit_dir: str) -> None:
    files = {file_for(k): artillery_yaml(k, cal, source) for k in ("containment", "collapse")}
    if write:
        for name, text in files.items():
            with open(os.path.join(LOAD_TEST_DIR, name), "w", encoding="utf-8", newline="\n") as f:
                f.write(text)
            print("wrote load-test/" + name)
    if emit_dir:
        os.makedirs(emit_dir, exist_ok=True)
        for name, text in files.items():
            with open(os.path.join(emit_dir, name), "w", encoding="utf-8", newline="\n") as f:
                f.write(text)
        shutil.copy(os.path.join(LOAD_TEST_DIR, "prompts.csv"), emit_dir)
        print("wrote calibrated copies to " + emit_dir)
    if write or emit_dir:
        os.makedirs(RESULTS_DIR, exist_ok=True)
        sheet = os.path.join(RESULTS_DIR, "numbers-{}.md".format(label))
        test_dir = "load-test" if write else os.path.relpath(emit_dir, ROOT).replace(os.sep, "/")
        with open(sheet, "w", encoding="utf-8", newline="\n") as f:
            f.write(numbers_sheet(cal, source, target, measured, label, test_dir))
        print("wrote " + os.path.relpath(sheet, ROOT).replace(os.sep, "/"))


def print_plan(cal: dict) -> None:
    for p in cal["pools"]:
        print(pool_lines(p).lstrip("# "))
    print("capacity: {:.2f} requests/s over {} slots".format(cal["capacity_rps"], cal["slots"]))
    for kind in ("containment", "collapse"):
        t = cal[kind]
        print("{:<12} {:>5} arrivals / {:>3} s = {:.2f}/s ({:.2f}x capacity)  -> {}".format(
            kind, t["arrivals"], t["duration"], t["rate"], t["factor"], file_for(kind)))
    for note in cal["notes"]:
        print("note: " + note)


# ---------------------------------------------------------------------------
# Measurement
# ---------------------------------------------------------------------------
async def measure(url: str) -> tuple:
    """Load the system like measure_throughput.py (one request alone, then
    the primary pool's slots all at once), then read the gateway's capacity."""
    import httpx

    async def one(client, max_tokens):
        body = {"messages": [{"role": "user", "content": PROMPT}], "max_tokens": max_tokens,
                "stream": False, "user_id": "calibrate"}
        start = time.time()
        try:
            resp = await client.post(url + "/v1/chat", json=body)
        except httpx.HTTPError as exc:
            return {"ok": False, "status": type(exc).__name__}
        if resp.status_code != 200:
            return {"ok": False, "status": resp.status_code}
        d = resp.json()
        return {"ok": True, "wall": time.time() - start, "tokens": d.get("output_tokens") or 0,
                "ttft_ms": d.get("ttft_ms") or 0, "tps": d.get("tokens_per_second") or 0}

    def summary(results):
        ok = [r for r in results if r["ok"]]
        if not ok:
            return None
        med = lambda k: statistics.median(r[k] for r in ok)  # noqa: E731
        return {"ok": len(ok), "failed": len(results) - len(ok), "tokens": med("tokens"),
                "ttft_ms": med("ttft_ms"), "tps": med("tps"), "wall": med("wall")}

    async with httpx.AsyncClient(timeout=httpx.Timeout(300.0)) as client:
        before = (await client.get(url + "/v1/capacity")).json()
        slots = before["pools"][0]["slots_total"]
        print("Pools: " + ", ".join("{} ({} slots)".format(p["name"], p["slots_total"]) for p in before["pools"]))
        print("Warming up...")
        await one(client, 16)
        print("Phase 1: one request at a time, 3 times")
        alone = [await one(client, MAX_TOKENS) for _ in range(3)]
        print("Phase 2: {} requests at once, twice (every slot of the {} pool busy)".format(
            slots, before["pools"][0]["name"]))
        busy = []
        for _ in range(2):
            busy += await asyncio.gather(*[one(client, MAX_TOKENS) for _ in range(slots)])
        cap = (await client.get(url + "/v1/capacity", params={"max_tokens": MAX_TOKENS})).json()
        status = (await client.get(url + "/v1/status")).json()
        budget = (status.get("limits") or {}).get("rate_limit_tokens_per_min")
    measured = {"One request alone": summary(alone),
                "{} at once (all slots busy)".format(slots): summary(busy)}
    return cap, budget, measured


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    src = ap.add_mutually_exclusive_group(required=True)
    src.add_argument("--url", help="gateway or ALB URL to measure, e.g. http://$ALB_DNS")
    src.add_argument("--predict", action="store_true", help="no network: predict from cdk/stack.py")
    ap.add_argument("--context", action="append", default=[], metavar="KEY=VALUE",
                    help="with --predict: a cdk -c override, e.g. use_gpu=false (repeatable)")
    ap.add_argument("--label", default=None, help="names the numbers sheet: numbers-LABEL.md")
    ap.add_argument("--write", action="store_true", help="rewrite load-test/*.yml and write the numbers sheet")
    ap.add_argument("--emit", metavar="DIR", help="write calibrated copies to DIR instead (with prompts.csv)")
    args = ap.parse_args()

    if args.predict:
        overrides = dict(kv.split("=", 1) for kv in args.context)
        pools = predict_pools(overrides)
        variant = "GPU + CPU fallback" if any(p["name"] == "gpu" for p in pools) else "CPU only"
        source = "predicted for the {} stack from its SPEC defaults{}, before measurement".format(
            variant, "".join(" -c " + kv for kv in args.context))
        budget = int(dict(stack_literals()["DEFAULTS"], **overrides)["rate_limit_tpm"])
        cal, measured, target = plan(pools, budget), None, None
        label = args.label or "predicted"
    else:
        url = args.url.rstrip("/")
        cap, budget, measured = asyncio.run(measure(url))
        cal = plan(pools_from_capacity(cap), budget)
        source = "measured {}".format(datetime.date.today().isoformat())
        target = url
        label = args.label or "measured"
    print()
    print_plan(cal)
    write_outputs(cal, source, target, measured, label, args.write, args.emit)
    if not (args.write or args.emit):
        print("\n(dry run: add --write to rewrite the files)")


if __name__ == "__main__":
    try:
        main()
    except ValueError as exc:
        sys.exit("calibrate_load_tests: {}".format(exc))
