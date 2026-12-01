"""
Tests scripts/watch_search.py: the index-versus-table watcher and the probe that times how long a new email takes to be readable and searchable.

    python3 tests/test_watch_search.py
It runs against a FAKE mail API and a FAKE search domain, on a VIRTUAL clock: the watcher's waiting costs no real time, and what it measures can be
checked exactly. The fake proves OUR code works; the real delays are measured on the real stack.
"""
import contextlib, io, json, os, re, sys, threading, urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

HERE = os.path.dirname(os.path.abspath(__file__))
for _name in ("EMAIL_API", "EMAIL_TARGET", "OPENSEARCH_URL", "OPENSEARCH_INDEX", "OPENSEARCH_REGION", "MAIL_TABLE", "AWS_PROFILE", "AWS_DEFAULT_PROFILE"):
    os.environ.pop(_name, None)                  # the tests must not see (or touch) the real stack the person running them has set up in their shell
os.environ.update({"AWS_REGION": "us-east-1", "AWS_ACCESS_KEY_ID": "AKIDEXAMPLEFAKE", "AWS_SECRET_ACCESS_KEY": "fake-secret", "AWS_SESSION_TOKEN": "fake-token"})
sys.path.insert(0, os.path.join(HERE, "..", "scripts")); sys.path.insert(0, os.path.join(HERE, "..", "lambdas", "indexer")); sys.path.insert(0, HERE)
import random
import watch_search
from fake_search import make_fake_server
RESULTS = []
def check(name, ok, detail=""):
    RESULTS.append(bool(ok)); print(f"  [{'PASS' if ok else 'FAIL'}] {name}" + (f"  ({detail})" if detail else ""))

class Clock:
    """Time that only moves when the watcher sleeps. on_sleep lets a test make the world change while the watcher waits."""
    def __init__(self): self.t, self.sleeps, self.on_sleep = 1000.0, [], None
    def now(self): return self.t
    def sleep(self, seconds):
        self.sleeps.append(seconds); self.t += seconds
        if self.on_sleep: self.on_sleep()

class FakeMailApi:
    """POST /prod/emails, GET inbox, GET search and GET stats, with delays set by the test (in virtual seconds)."""
    def __init__(self, clock, readable=3.0, searchable=5.5, configured=True):
        self.clock, self.readable, self.searchable, self.configured = clock, readable, searchable, configured
        self.messages, self.posts, self.table = {}, [], 0
        self.stats_status = 200
    def handle(self, method, path, query, headers, body):
        now = self.clock.now()
        if method == "POST" and path == "/prod/emails":
            self.posts.append((body, headers)); self.messages[body["message_id"]] = {"subject": body["subject"], "posted": now}
            return 202, {"status": "accepted", "message_id": body["message_id"]}
        params = dict(urllib.parse.parse_qsl(query))
        if path == "/prod/mailboxes/smoke/inbox":
            return 200, {"count": 0, "messages": [{"message_id": i} for i, m in self.messages.items() if now - m["posted"] >= self.readable]}
        if path == "/prod/search":
            if params.get("engine") == "opensearch" and not self.configured:
                return 400, {"error": "this deployment has no OpenSearch domain (OPENSEARCH_URL is not set)"}
            word = params["q"].lower()
            return 200, {"count": 0, "messages": [{"message_id": i} for i, m in self.messages.items() if now - m["posted"] >= self.searchable and word in re.findall(r"[a-z0-9]+", m["subject"].lower())]}
        if path == "/prod/stats":
            if self.stats_status != 200: return self.stats_status, {"error": "boom"}
            return 200, {"totals": {"inbox": self.table, "late": 0}, "mailboxes": {}}
        return 404, {"error": "no such route"}

def serve(api):
    class Handler(BaseHTTPRequestHandler):
        def _go(self, method):
            url = urllib.parse.urlparse(self.path); raw = self.rfile.read(int(self.headers.get("Content-Length") or 0))
            status, answer = api.handle(method, url.path, url.query, {k.lower(): v for k, v in self.headers.items()}, json.loads(raw) if raw else None)
            data = json.dumps(answer).encode()
            self.send_response(status); self.send_header("Content-Type", "application/json"); self.send_header("Content-Length", str(len(data))); self.end_headers(); self.wfile.write(data)
        do_GET = lambda self: self._go("GET")
        do_POST = lambda self: self._go("POST")
        def log_message(self, *a): pass
    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler); threading.Thread(target=server.serve_forever, daemon=True).start()
    return server, f"http://127.0.0.1:{server.server_address[1]}/prod/"

def run(argv, clock, rng=None):
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        try:
            code = watch_search.main(argv, now=clock.now, sleep=clock.sleep, rng=rng)
        except SystemExit as exc:
            code = f"exit: {exc}"
    return code, out.getvalue()

search_server, fake_search = make_fake_server()
SEARCH_URL = f"http://127.0.0.1:{search_server.server_address[1]}"

print("THE PROBE")
clock = Clock(); api = FakeMailApi(clock, readable=3.0, searchable=5.5); server, base = serve(api)
code, text = run(["--api", base, "--probe", "4", "--seed", "7"], clock)
lines = [l.strip() for l in text.splitlines() if l.strip().startswith("run ")]
check("4 probes each report: readable in the inbox 3.0 s, searchable 5.5 s, the index trailing by +2.5 s; exit 0",
      code == 0 and len(lines) == 4 and all("readable in the inbox   3.0 s" in l and "searchable   5.5 s" in l and "+2.5 s" in l for l in lines), lines[0] if lines else text[-80:])
check("the summary gives min, median, mean and max for the inbox, for search, and for the trail",
      all(f"{label}" in text for label in ("READABLE (DynamoDB)", "SEARCHABLE (OpenSearch)", "THE INDEX TRAILS BY")) and "min 2.5  median 2.5  mean 2.5  max 2.5" in text)
pauses = [s for s in clock.sleeps if s >= 2]                      # the polling sleeps are 0.5 s; a pause between probes is at least 2 s
check("the pause between probes is RANDOM, between 2 and 9 seconds, and there are exactly 3 of them (none after the last)", len(pauses) == 3 and all(2 <= s <= 9 for s in pauses) and len(set(pauses)) == 3, f"{[round(p, 1) for p in pauses]}")
clock2 = Clock(); api2 = FakeMailApi(clock2); server2, base2 = serve(api2)
run(["--api", base2, "--probe", "4", "--seed", "7"], clock2)
check("with the same --seed the pauses repeat exactly, so a run can be reproduced", [s for s in clock2.sleeps if s >= 2] == pauses)
bodies = [b for b, _ in api.posts]
check("each probe is a different email with its own message id and its own whole word in the subject",
      len({b["message_id"] for b in bodies}) == 4 and len({re.search(r"probe\d+", b["subject"]).group(0) for b in bodies}) == 4 and all(b["to"] == "smoke@example.test" for b in bodies))
check("each POST carries the X-Received-At header and the practice day's dates, so a probe is delivered on time",
      all(h.get("x-received-at") == "2026-11-10T23:59:50.000+00:00" and b["date"] == "2026-11-10T23:59:40+00:00" for b, h in api.posts))
clock = Clock(); api = FakeMailApi(clock, configured=False); server, base = serve(api)
code, text = run(["--api", base, "--probe", "3"], clock)
check("a deployment without OpenSearch: the probe STOPS at once with the API's own message and exits 1, instead of waiting two minutes", code == 1 and "STOPPED" in text and "400" in text and "OPENSEARCH_URL" in text and clock.t - 1000.0 < 5, f"{clock.t - 1000.0:.1f} virtual s")
clock = Clock(); api = FakeMailApi(clock, searchable=10_000.0); server, base = serve(api)
code, text = run(["--api", base, "--probe", "1"], clock)
check("an email that never becomes searchable: reported NEVER after 120 s, exit 1, and what WAS readable is still shown",
      code == 1 and "searchable NEVER" in text and "readable 3.0 s" in text and 119 <= clock.t - 1000.0 <= 130, f"{clock.t - 1000.0:.0f} virtual s")
code, text = run(["--api", "http://127.0.0.1:9/prod/", "--probe", "1"], Clock())
check("an API that cannot be reached: a clear STOPPED line, exit 1, no traceback", code == 1 and "STOPPED" in text and "cannot reach" in text)

import shutil, subprocess, tempfile
flat = tempfile.mkdtemp(); shutil.copy(os.path.join(HERE, "..", "scripts", "watch_search.py"), flat)
alone = subprocess.run([sys.executable, "watch_search.py", "--help"], cwd=flat, capture_output=True, text=True, env={k: v for k, v in os.environ.items() if k != "PYTHONPATH"})
check("run ALONE in a flat folder, it says what is missing and where to run it, instead of a bare ImportError",
      alone.returncode != 0 and "FULL email-key folder" in alone.stderr and "Traceback" not in alone.stderr)

print("\nTHE WATCH")
clock = Clock(); api = FakeMailApi(clock); server, base = serve(api)
fake_search.indices["week8-mail"] = {"mapping": {}, "docs": {}}
def grow():
    api.table += 100
    docs = fake_search.indices["week8-mail"]["docs"]
    for _ in range(80 if api.table < 500 else 120):
        if len(docs) < api.table: docs[f"d{len(docs)}"] = {}
clock.on_sleep = grow
code, text = run(["--api", base, "--endpoint", SEARCH_URL, "--index", "week8-mail", "--interval", "5", "--duration", "120", "--until-caught-up"], clock)
rows = [l.split() for l in text.splitlines() if re.match(r"\s+\d\d:\d\d:\d\d", l)]
behind = [int(r[3].replace(",", "")) for r in rows]
check("the watcher prints the table, the index and how far the index is behind, and the index trails then catches up",
      code == 0 and behind[0] == 0 and max(behind) > 0 and behind[-1] == 0 and "the index has caught up with the table" in text, f"behind: {behind}")
check("--until-caught-up stops after TWO readings in a row at zero, not after one (the reading before them was still behind)", behind[-2:] == [0, 0] and behind[-3] != 0, f"{len(rows)} readings")
check("every request to the domain was a signed count", fake_search.requests and all(r["signed"] for r in fake_search.requests) and all("_count" in r["path"] for r in fake_search.requests))
clock = Clock(); api = FakeMailApi(clock); api.table = 300; server, base = serve(api)
fake_search.indices.clear()
code, text = run(["--api", base, "--endpoint", SEARCH_URL, "--index", "week8-mail", "--interval", "5", "--duration", "10"], clock)
check("an index that does not exist yet is shown as 'no index', with the whole table counted as behind", "no index" in text and re.search(r"no index\s+300", text))
check("it stops when the duration is up and says how far behind the index is; exit 0 for a plain watch", "stopped after 10 s; the index is 300 behind" in text and code == 0)
code, text = run(["--api", base, "--endpoint", SEARCH_URL, "--index", "week8-mail", "--interval", "5", "--duration", "10", "--until-caught-up"], Clock())
check("but with --until-caught-up, running out of time while still behind is exit 1", code == 1)
api.stats_status = 500
code, text = run(["--api", base, "--endpoint", SEARCH_URL, "--index", "week8-mail", "--duration", "5"], Clock())
check("a /stats that fails: a STOPPED line that names the status, exit 1", code == 1 and "STOPPED" in text and "/stats answered 500" in text)
code, text = run(["--endpoint", SEARCH_URL], Clock())
check("without an API address: a message that says to pass --api or set EMAIL_API", str(code).startswith("exit:") and "EMAIL_API" in str(code))

search_server.shutdown()
print(f"\n{sum(RESULTS)} of {len(RESULTS)} checks passed")
raise SystemExit(0 if all(RESULTS) else 1)
