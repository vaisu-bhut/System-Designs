#!/usr/bin/env python3
"""gate_demo: walk through the gate one door at a time, then flood the search route.

    python3 scripts/gate_demo.py                                    the deployed stack (needs the aws command and your credentials)
    python3 scripts/gate_demo.py --stack Week10GateStack --region us-east-1
    python3 scripts/gate_demo.py --local http://127.0.0.1:8099      the offline stand-in (scripts/standin/local_standin.py)
    python3 scripts/gate_demo.py --sustain 10                       10 searches a second for 10 seconds: the token bucket over time
    python3 scripts/gate_demo.py --no-token                         does a request with NO token use up the /search budget? (about 20 seconds)

Every row shows what the notebook's MODEL expects if the gate is fully on (cdk deploy -c protect=true -c throttle=true) next to what was
OBSERVED. On a deployment with the gate off the two columns differ, and that is the point. Run it after each deploy to see the gate arrive.
"""
import argparse
import base64
import json
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from collections import Counter

FLOOD = 10                                   # requests sent at the same instant


def aws(args):
    try:
        done = subprocess.run(["aws"] + args + ["--output", "json"], capture_output=True, text=True)
    except FileNotFoundError:
        sys.exit("the aws command was not found: install the AWS CLI, or use --local with the stand-in")
    if done.returncode != 0:
        sys.exit("aws " + " ".join(args[:2]) + " failed:\n" + done.stderr.strip())
    return json.loads(done.stdout)


def load_config_aws(stack, region):
    """The stack's outputs, plus the two client secrets (a secret is never an output: it is read from Cognito)."""
    outputs = {o["OutputKey"]: o["OutputValue"] for o in aws(["cloudformation", "describe-stacks", "--stack-name", stack, "--region", region, "--query", "Stacks[0].Outputs"])}
    def client(key):
        cid = outputs[key]
        info = aws(["cognito-idp", "describe-user-pool-client", "--user-pool-id", outputs["UserPoolId"], "--client-id", cid, "--region", region, "--query", "UserPoolClient"])
        return {"id": cid, "secret": info["ClientSecret"]}
    return {"api": outputs["ApiEndpoint"], "token_endpoint": outputs["TokenEndpoint"], "writer": client("WriterClientId"), "reader": client("ReaderClientId")}


def load_config_local(url):
    return http("GET", url.rstrip("/") + "/_config")[2]


def http(method, url, headers=None, body=None, timeout=20):
    """Returns (status, response headers in lowercase, the body parsed as JSON when it is JSON). 4xx and 5xx are answers, not errors."""
    request = urllib.request.Request(url, method=method, headers=headers or {}, data=body.encode() if isinstance(body, str) else body)
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            status, head, raw = response.status, response.headers, response.read()
    except urllib.error.HTTPError as e:
        status, head, raw = e.code, e.headers, e.read()
    try:
        parsed = json.loads(raw)
    except ValueError:
        parsed = raw.decode(errors="replace")
    return status, {k.lower(): v for k, v in head.items()}, parsed


def fetch_token(token_endpoint, client, scope):
    """OAuth client credentials: the machine presents its id and secret (HTTP Basic) and asks for a scope."""
    basic = base64.b64encode(f"{client['id']}:{client['secret']}".encode()).decode()
    status, _, body = http("POST", token_endpoint, {"Authorization": "Basic " + basic, "Content-Type": "application/x-www-form-urlencoded"},
                           urllib.parse.urlencode({"grant_type": "client_credentials", "scope": scope}))
    if status != 200:
        raise RuntimeError(f"the token endpoint refused {client['id']} for {scope}: {status} {body}")
    return body


def claims_of(token):
    """The payload of a JWT, for DISPLAY only (nothing is verified here: that is the gateway's job)."""
    part = token.split(".")[1]
    return json.loads(base64.urlsafe_b64decode(part + "=" * (-len(part) % 4)))


def short(body, n=64):
    text = json.dumps(body) if not isinstance(body, str) else body
    return text if len(text) <= n else text[:n - 3] + "..."


def timed(method, url, headers=None, body=None):
    """http(), plus how long the answer took in milliseconds."""
    started = time.monotonic()
    status, head, answer = http(method, url, headers, body)
    return status, head, answer, (time.monotonic() - started) * 1000


def run(cfg, quiet=3.0, flood=True, out=print, flood_size=FLOOD):
    """Walk through the doors. Returns what was observed, so that a test can check it."""
    api = cfg["api"].rstrip("/")
    tokens = {"writer": fetch_token(cfg["token_endpoint"], cfg["writer"], "mail/write"), "reader": fetch_token(cfg["token_endpoint"], cfg["reader"], "mail/read")}
    out("THE TOKENS (a machine trades its id and secret for a signed token)")
    for who, issued in tokens.items():
        c = claims_of(issued["access_token"])
        out(f"  {who}: scope={c.get('scope')}  client_id={c.get('client_id')}  lasts {issued['expires_in']} s  ({len(issued['access_token'])} characters)")
    mailbox = "demo-" + uuid.uuid4().hex[:6]
    bearer = lambda who: {"Authorization": "Bearer " + tokens[who]["access_token"]}
    send = json.dumps({"mailbox": mailbox, "subject": "Lantern festival", "body": "see you there"})
    doors = [
        ("GET  /health, no token (open on purpose)",        "GET",  "/health", None, None, 200),
        ("POST /emails, no token",                          "POST", "/emails", send, {}, 401),
        ("POST /emails, the READER token (wrong scope)",    "POST", "/emails", send, bearer("reader"), 401),
        ("POST /emails, the writer token",                  "POST", "/emails", send, bearer("writer"), 201),
        ("GET  /search, no token",                          "GET",  f"/search?mailbox={mailbox}&q=lantern", None, {}, 401),
        ("GET  /search, the WRITER token (wrong scope)",    "GET",  f"/search?mailbox={mailbox}&q=lantern", None, bearer("writer"), 401),
        ("GET  /search, the reader token",                  "GET",  f"/search?mailbox={mailbox}&q=lantern", None, bearer("reader"), 200),
        ("GET  /search, a made-up token",                   "GET",  f"/search?mailbox={mailbox}&q=lantern", None, {"Authorization": "Bearer not.a.token"}, 401),
    ]
    out(f"\nTHE DOORS (model = what the gate answered on AWS on 24 November 2026, with the gate fully on)")
    out(f"  {'door':50s} {'model':>5s} {'observed':>9s} {'ms':>6s}  answer")
    rows = []
    for label, method, path, body, headers, model in doors:
        headers = dict(headers or {})
        if body:
            headers["Content-Type"] = "application/json"
        status, head, answer, ms = timed(method, api + path, headers, body)
        rows.append({"label": label, "model": model, "status": status, "headers": head, "body": answer, "ms": ms})
        out(f"  {label:50s} {model:>5d} {status:>9d} {ms:>6.0f}  {short(answer)}" + ("" if status == model else "   <-- differs"))
    first_open = rows[1]["status"] != 401
    out("\n  the gate looks " + ("OFF: a request with no token was not refused" if first_open else "ON: a request with no token was refused"))
    result = {"tokens": {k: claims_of(v["access_token"]) for k, v in tokens.items()}, "rows": rows, "flood": None}
    if flood:
        out(f"\nTHE FLOOD: {flood_size} simultaneous GET /search with the reader token, after {quiet:g} s of quiet so that a throttle's bucket is full")
        time.sleep(quiet)
        gate, results, latencies = threading.Barrier(flood_size), [], []
        def hit():
            gate.wait()
            status, head, answer, ms = timed("GET", api + f"/search?mailbox={mailbox}&q=lantern", bearer("reader"))
            results.append((status, head, answer)); latencies.append(ms)
        threads = [threading.Thread(target=hit) for _ in range(flood_size)]
        started = time.monotonic()
        [t.start() for t in threads]; [t.join() for t in threads]
        spread = time.monotonic() - started
        counts = Counter(r[0] for r in results)
        throttled = [r for r in results if r[0] == 429]
        model = {200: min(flood_size, 4), **({429: flood_size - 4} if flood_size > 4 else {})}
        latencies.sort()
        out(f"  observed: {dict(sorted(counts.items()))}      model with the throttle on: {model} (rate 2 a second, burst 4)")
        out(f"  how long they took to ANSWER: fastest {latencies[0]:.0f} ms, median {latencies[len(latencies) // 2]:.0f} ms, slowest {latencies[-1]:.0f} ms (all done within {spread:.2f} s)")
        out("  the throttle counts when a request ARRIVES at API Gateway, before the Lambda runs, so slow answers (cold starts) do not by themselves let extra requests through;")
        out("  slow ARRIVALS would (a bucket refilling 2 a second admits one more for every extra half second of spread), and the client cannot measure those directly")
        if throttled:
            out(f"  a 429 carries Retry-After: {'yes: ' + throttled[0][1]['retry-after'] if 'retry-after' in throttled[0][1] else 'no'}      its body: {short(throttled[0][2])}")
            out(f"  its headers: {', '.join(sorted(throttled[0][1]))}" + (f"   (x-amzn-ErrorType: {throttled[0][1]['x-amzn-errortype']})" if "x-amzn-errortype" in throttled[0][1] else ""))
        else:
            out("  no request was throttled: the throttle looks OFF (or the route is not throttled)")
        result["flood"] = {"counts": dict(counts), "spread": spread, "latencies_ms": latencies, "retry_after": bool(throttled and "retry-after" in throttled[0][1]), "body429": throttled[0][2] if throttled else None}
    out("\nWHAT TO WRITE DOWN (items of Appendix C in the notebook)")
    wrong = rows[2]["status"], rows[5]["status"]
    out(f"  1. a valid token without the scope got {wrong[0]} on POST and {wrong[1]} on GET        (AWS answered 401 on 24 November 2026: the model once guessed 403)")
    out(f"  2. no token got {rows[1]['status']} and {rows[4]['status']}; a made-up token got {rows[7]['status']}                  (the model expected 401)")
    if result["flood"]:
        out(f"  3. a 429 has a Retry-After header: {'yes' if result['flood']['retry_after'] else 'no'}                (the model expected: no)")
        out(f"  8. the text of a 429: {short(result['flood']['body429']) if result['flood']['body429'] is not None else 'none seen'}")
    return result


def sustain(cfg, seconds=10, rate=10, out=print):
    """The token bucket over time: send `rate` searches a second for `seconds` seconds and print what happened in each second.
    Each request goes out in its own thread, so slow answers (cold starts) do not slow the pace. With the throttle on (2 a second, burst 4) a
    token bucket should let about 4 + 2 x seconds requests through and throttle the rest."""
    api = cfg["api"].rstrip("/")
    token = fetch_token(cfg["token_endpoint"], cfg["reader"], "mail/read")["access_token"]
    url = f"{api}/search?mailbox=demo-sustain&q=lantern"
    results, threads, started = [], [], time.monotonic()
    def hit(sent_at):
        status, head, answer, ms = timed("GET", url, {"Authorization": "Bearer " + token})
        results.append((sent_at, status, answer, ms, head))
    out(f"THE TOKEN BUCKET OVER TIME: {rate} GET /search a second for {seconds} seconds ({rate * seconds} requests), the reader token")
    for i in range(rate * seconds):
        wait = started + i / rate - time.monotonic()
        if wait > 0:
            time.sleep(wait)
        t = threading.Thread(target=hit, args=(time.monotonic() - started,))
        t.start(); threads.append(t)
    [t.join() for t in threads]
    per_second = {}
    for sent_at, status, _, _, _ in results:
        per_second.setdefault(int(sent_at), Counter())[status] += 1
    for second in sorted(per_second):
        row = per_second[second]
        out(f"  second {second:>2}: " + "  ".join(f"{status} x {n}" for status, n in sorted(row.items())) + "   " + "#" * row.get(200, 0) + "." * row.get(429, 0))
    total = Counter(status for _, status, _, _, _ in results)
    accepted = total.get(200, 0)
    out(f"  accepted {accepted} of {rate * seconds}, throttled (429) {total.get(429, 0)}, other {sum(n for s, n in total.items() if s not in (200, 429))}")
    out(f"  a token bucket with rate 2 and burst 4 would accept about {4 + 2 * seconds} (4 at once, then 2 a second); the legend: # accepted, . throttled")
    sample = next((r for r in results if r[1] == 429), None)
    if sample:
        head = sample[4]
        out(f"  a 429 body: {short(sample[2])}")
        out(f"  a 429 carries Retry-After: {'yes: ' + head['retry-after'] if 'retry-after' in head else 'no'}      its headers: {', '.join(sorted(head))}")
        if "x-amzn-errortype" in head:
            out(f"  x-amzn-ErrorType: {head['x-amzn-errortype']}")
    return {"counts": dict(total), "per_second": {s: dict(c) for s, c in per_second.items()}, "accepted": accepted, "retry_after": bool(sample and "retry-after" in sample[4])}


def paced(url, headers, count, rate):
    """Send `count` GET requests, `rate` a second, each in its own thread. Returns [(seconds since the start, status, response headers, ms)]."""
    results, threads, started = [], [], time.monotonic()
    def hit(sent_at):
        status, head, answer, ms = timed("GET", url, headers)
        results.append((sent_at, status, head, ms))
    for i in range(count):
        wait = started + i / rate - time.monotonic()
        if wait > 0:
            time.sleep(wait)
        t = threading.Thread(target=hit, args=(time.monotonic() - started,))
        t.start(); threads.append(t)
    [t.join() for t in threads]
    return results


def drain_verdict(counts_a, baseline, after):
    """What the experiment says. counts_a: the statuses the tokenless requests got; baseline and after: how many valid requests got through before and after them."""
    if counts_a.get(429, 0) > 0:
        return "throttle_first", ("THE THROTTLE COUNTS BEFORE THE AUTHORIZER: requests with NO token drew 429s. A caller with no token at all can use up the /search budget "
                                  "and make valid callers wait.")
    lost = baseline - after
    if lost >= max(3, 0.4 * baseline):
        return "consumed", ("REFUSED BUT STILL COUNTED: the tokenless requests all got 401, yet valid requests right after them were throttled much more than "
                            "the baseline. A caller with no token can use up the /search budget even though it never gets an answer.")
    if lost <= 1:
        return "not_consumed", ("THE AUTHORIZER COMES FIRST: the tokenless requests were refused 401 and the budget was untouched (valid requests got through as "
                                "many as in the baseline). A caller with no token cannot use up the /search budget.")
    return "inconclusive", "INCONCLUSIVE: the budget looks partly used (the valid burst got through less than the baseline but not clearly less). Run it again, and read the numbers."


def drain_test(cfg, seconds=4, rate=10, rest=6.0, probe=10, out=print):
    """Does a request with NO token use up the /search throttle? Measure how many valid requests get through in one second (the baseline),
    rest, send tokenless requests, then measure again at once. The baseline makes the test independent of the exact burst size."""
    api = cfg["api"].rstrip("/")
    token = fetch_token(cfg["token_endpoint"], cfg["reader"], "mail/read")["access_token"]
    url = f"{api}/search?mailbox=demo-drain&q=lantern"
    valid = {"Authorization": "Bearer " + token}
    def burst():
        return sum(1 for r in paced(url, valid, probe, probe) if r[1] == 200)
    out(f"DOES A REQUEST WITH NO TOKEN USE UP THE /search BUDGET? (about {2 * rest + seconds + 3:.0f} seconds)")
    out(f"  resting {rest:g} s so that the bucket is full ...")
    time.sleep(rest)
    baseline = burst()
    out(f"  BASELINE: {probe} valid requests in one second: {baseline} got through")
    out(f"  resting {rest:g} s again ...")
    time.sleep(rest)
    out(f"  now {rate} requests a second with NO token for {seconds} seconds ({rate * seconds} requests):")
    results = paced(url, {}, rate * seconds, rate)
    per_second = {}
    for sent_at, status, _, _ in results:
        per_second.setdefault(int(sent_at), Counter())[status] += 1
    for second in sorted(per_second):
        out(f"    second {second:>2}: " + "  ".join(f"{status} x {n}" for status, n in sorted(per_second[second].items())))
    counts_a = Counter(r[1] for r in results)
    after = burst()
    out(f"  AT ONCE AFTER THEM: {probe} valid requests in one second: {after} got through (the baseline was {baseline})")
    key, text = drain_verdict(counts_a, baseline, after)
    out(f"\nTHE VERDICT: {text}")
    out("  (an item of Appendix C: item 4, the order of the authorizer and the throttle)")
    return {"phase_a": dict(counts_a), "baseline": baseline, "after": after, "verdict": key}


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--stack", default="Week10GateStack")
    ap.add_argument("--region", default="us-east-1")
    ap.add_argument("--local", metavar="URL", help="use the offline stand-in at this URL instead of AWS")
    ap.add_argument("--quiet", type=float, default=3.0, help="seconds of quiet before the flood, so that a bucket is full (default 3)")
    ap.add_argument("--no-flood", action="store_true")
    ap.add_argument("--no-token", action="store_true", help="the experiment: does a request with no token use up the /search budget? (uses --sustain seconds, default 4, and --rate)")
    ap.add_argument("--rest", type=float, default=6.0, help="seconds of rest before each measurement for --no-token (default 6: the bucket must refill)")
    ap.add_argument("--sustain", type=int, metavar="SECONDS", help="instead of the walk-through: send --rate searches a second for this many seconds and print a second-by-second table")
    ap.add_argument("--rate", type=int, default=10, help="requests a second for --sustain (default 10)")
    ap.add_argument("--flood", type=int, default=FLOOD, metavar="N", help=f"how many simultaneous searches in the flood (default {FLOOD}); try 30 if the throttle does not show at {FLOOD}")
    args = ap.parse_args()
    cfg = load_config_local(args.local) if args.local else load_config_aws(args.stack, args.region)
    if args.no_token:
        drain_test(cfg, args.sustain or 4, args.rate, args.rest)
        return
    if args.sustain:
        sustain(cfg, args.sustain, args.rate)
        return
    run(cfg, quiet=args.quiet, flood=not args.no_flood, flood_size=args.flood)


if __name__ == "__main__":
    main()
