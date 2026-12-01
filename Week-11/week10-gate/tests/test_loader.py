"""test_loader: the loader, against the offline stand-in (with its fake OpenSearch) and against scripted servers.   python3 tests/test_loader.py"""
import csv, os, random, subprocess, sys, tempfile, threading
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "scripts")); sys.path.insert(0, os.path.join(HERE, "..", "scripts", "standin"))
import gate_demo as D
import load_emails as L
import local_standin as S

RESULTS = []
def check(name, ok, detail=""):
    RESULTS.append(bool(ok)); print(f"  [{'PASS' if ok else 'FAIL'}] {name}" + (f"  ({detail})" if detail else ""))
quiet = lambda *a, **k: None

def make_csv():
    """A practice-day-shaped file with known flaws: duplicates, empty subjects, one long body, one mailbox that cannot be addressed, plural words."""
    rng, rows = random.Random(3), []
    vocab = ["lantern", "festival", "invoice", "meeting", "report", "newsletter"]
    for n in range(380):
        mailbox = "user-002" if rng.random() < 0.4 else "user-%03d" % rng.randrange(1, 10)
        subject = " ".join(rng.sample(vocab, rng.choice([1, 2, 3])))
        rows.append([n + 1, f"m{n:05d}@mail.example.test", f"{mailbox}@example.test", "person-1@example.test", subject, "body " * 10, "2026-11-10T00:00:00+00:00", "2026-11-10T00:00:01.000+00:00"])
    for n in range(8):
        rows[n * 7][2] = "user-002@example.test"; rows[n * 7][4] = "lanterns for everyone"       # a PLURAL: a different word to OpenSearch, a substring to DynamoDB
    for n in range(5):
        rows[100 + n][4] = ""                                                                 # empty subjects
    rows[120][5] = "x" * 5000                                                                 # a long body
    rows += [rows[10][:], rows[11][:]] + [rows[n][:] for n in range(20, 43)]                 # 25 duplicates: the same message_id again
    rows.append([999, "bad@mail.example.test", "USER 5@example.test", "p@example.test", "nobody can open this mailbox", "b", "2026-11-10T00:00:00+00:00", "2026-11-10T00:00:01.000+00:00"])
    path = os.path.join(tempfile.mkdtemp(), "emails.csv")
    with open(path, "w", newline="") as f:
        w = csv.writer(f); w.writerow(["seq", "message_id", "to", "sender", "subject", "body", "date", "received_at"]); w.writerows(rows)
    return path

path = make_csv(); rows = L.read_rows(path)
unique_ok = {(r["mailbox"], r["message_id"]) for r in rows if r["mailbox"] != "USER 5"}

print("READING THE FILE")
check("rows are read with the mailbox taken from the part of `to` before the @", len(rows) == 406 and rows[0]["mailbox"].startswith("user-") and "@" not in rows[0]["mailbox"], f"{len(rows)} rows")
check("a 5,000-character body is cut to 2,000 before it is sent", max(len(r["body"]) for r in rows) == 2000)
check("--limit reads only the first rows", len(L.read_rows(path, 50)) == 50)
queries = L.choose_queries(rows)
check("the verification queries are the busiest mailbox and its most common subject words", queries[0][0] == "user-002" and len(queries) == 3 and all(m == "user-002" for m, _ in queries) and len({w for _, w in queries}) == 3, queries)

print("\nTHE WHOLE LOAD (gate fully on, OpenSearch on): token, post, index, search, compare")
server, cfg = S.make_server(True, True, search=True)
try:
    summary = L.load(cfg, rows, concurrency=6, out=quiet)
    check("every addressable message is accepted (201) and the unaddressable one is REJECTED with 400, not retried", summary["ok"] == 405 and summary["rejected"] == 1 and summary["failed"] == 0 and summary["retries"] == 0, summary["statuses"])
    check("empty subjects are accepted (the Week 8 rule): the 5 empty-subject rows are in", summary["ok"] == 405)
    check("ONE token was fetched for the whole load, shared by 6 threads", summary["tokens_fetched"] == 1)
    check("the loader counts what OpenSearch took: every accepted message was indexed", summary["indexed"] == 405 and summary["not_indexed"] == 0)
    check("DynamoDB and the index hold exactly the different messages (duplicates collapsed): the same number in each", len(server.fake_search.indices["gate-emails"]["docs"]) == len(unique_ok), f"{len(unique_ok)} each")
    results = L.verify(cfg, rows, queries, wait=0, out=quiet)
    check("verification: search says exactly what the CSV says, for every query, by OpenSearch's whole-word rules", all(r["ok"] is True and r["engine"] == "opensearch" for r in results), [(r["word"], r["got"], r["want"]) for r in results])
    stable = lambda docs: {i: (d["mailbox"], d["subject"], d["body"]) for i, d in docs.items()}
    docs_before = dict(server.fake_search.indices["gate-emails"]["docs"])
    L.load(cfg, rows, concurrency=6, out=quiet)
    docs_after = server.fake_search.indices["gate-emails"]["docs"]
    check("loading the whole file AGAIN makes no copies (idempotent): the same document ids, and the same mailbox, subject and body in each", stable(docs_after) == stable(docs_before) and len(docs_after) == len(docs_before))
    check("what a re-send DOES change is received_at: the message was received again (said plainly, because 'nothing changes' would be false)", any(docs_after[i]["received_at"] != docs_before[i]["received_at"] for i in docs_after))
    word_count = L.expected(rows, "user-002", "lantern", "opensearch"); substring_count = L.expected(rows, "user-002", "lantern", "dynamodb")
    check("the two engines count differently on purpose: 'lantern' is a whole word for OpenSearch and a substring (also of 'lanterns') for DynamoDB", substring_count > word_count, f"{word_count} against {substring_count}")
    victim = next(i for i, d in server.fake_search.indices["gate-emails"]["docs"].items() if i.startswith("user-002:") and queries[0][1] in d["subject"].split())
    del server.fake_search.indices["gate-emails"]["docs"][victim]
    broken = L.verify(cfg, rows, queries, wait=0, out=quiet)
    check("verification CAN fail: after one document is removed from the index, a query reports DIFFERENT", any(r["ok"] is False for r in broken))
finally:
    server.shutdown(); server.fake_search_server.shutdown()

print("\nWHEN THE DOMAIN REFUSES (wrong permission, domain down): the load must not look like a success")
server, cfg = S.make_server(True, True, search=True)
try:
    server.fake_search.fail_next = 10**6
    lines = []
    summary = L.load(cfg, rows[:40], concurrency=4, out=lines.append)
    check("every message is accepted (201) and safe in DynamoDB, but the loader reports ALL of them as NOT indexed", summary["ok"] == 40 and summary["not_indexed"] == 40 and summary["indexed"] == 0)
    check("and it says so in words: safe in DynamoDB, not searchable, check the permission", any("NOT searchable" in line for line in lines))
    done = subprocess.run([sys.executable, os.path.join(HERE, "..", "scripts", "load_emails.py"), path, "--local", cfg["api"], "--limit", "30", "--no-verify"], capture_output=True, text=True, timeout=120)
    check("the command line exits NON-ZERO, so a script or a person cannot miss it", done.returncode == 1 and "NOT indexed 30" in done.stdout)
finally:
    server.shutdown(); server.fake_search_server.shutdown()

print("\nTHE SAME LOAD WITH DYNAMODB SEARCH (no OpenSearch)")
server, cfg = S.make_server(True, True, search=False)
try:
    summary = L.load(cfg, rows, concurrency=6, out=quiet)
    check("the load works the same", summary["ok"] == 405 and summary["rejected"] == 1)
    results = L.verify(cfg, rows, queries, wait=0, out=quiet)
    check("DynamoDB answers at most 20 hits and does not count the rest, so large counts are reported as NOT COMPARABLE and never as wrong", all(r["engine"] == "dynamodb" and r["ok"] is not False for r in results) and any(r["ok"] is None for r in results))
    rare = L.verify(cfg, rows, [("user-002", "lanterns")], wait=0, out=quiet)
    check("a small count IS compared, by DynamoDB's substring rule: 'lanterns' agrees with the CSV", rare[0]["ok"] is True and rare[0]["got"] == rare[0]["want"], rare[0])
finally:
    server.shutdown()

print("\nTHE GATE OFF: the loader still works (a token is sent and ignored)")
server, cfg = S.make_server(False, False, search=False)
try:
    check("an open server accepts the load too", L.load(cfg, rows[:60], concurrency=4, out=quiet)["ok"] == 60)
finally:
    server.shutdown()

print("\nTHE TOKEN EXPIRES DURING THE LOAD")
server, cfg = S.make_server(True, False, search=False)
try:
    tokens = L.Tokens(cfg["token_endpoint"], cfg["writer"], "mail/write", initial="not.a.token")
    api, outcomes = cfg["api"].rstrip("/"), []
    gate = threading.Barrier(20)
    def go(row):
        gate.wait(); outcomes.append(L.post_one(api, tokens, row)[0])
    threads = [threading.Thread(target=go, args=(r,)) for r in rows[:20]]; [t.start() for t in threads]; [t.join() for t in threads]
    check("20 threads all find the token expired at the same moment: every message still gets through", outcomes.count("ok") == 20)
    check("and exactly ONE new token was fetched, not twenty (a token costs money: lesson 4c)", tokens.fetched == 1, f"{tokens.fetched} fetched")
finally:
    server.shutdown()

print("\nRETRIES (scripted answers, no waiting)")
def scripted(answers):
    calls, queue = [], list(answers)
    def http(method, url, headers=None, body=None):
        calls.append(method)
        a = queue.pop(0)
        if isinstance(a, Exception):
            raise a
        return a
    return http, calls
class Fixed:
    def __init__(self): self.draws = []
    def uniform(self, low, high): self.draws.append((low, high)); return high
tk = L.Tokens("x", {"id": "a", "secret": "b"}, "mail/write", fetch=lambda *a: {"access_token": "T2"}, initial="T1")
ROW = {"message_id": "m", "mailbox": "m", "subject": "s", "body": "b"}
http, calls = scripted([(429, {"retry-after": "0.5"}, {}), (429, {}, {}), (503, {}, {}), (201, {}, {"id": "x"})]); waits, rng = [], Fixed()
res = L.post_one("http://x", tk, ROW, http=http, sleep=waits.append, rng=rng)
check("429, 429, 503, then 201: it succeeds after 3 retries", res[0] == "ok" and res[3] == 3 and len(calls) == 4)
check("Retry-After is honored when the server sends it (0.5 s)", waits[0] == 0.5)
check("otherwise it waits a RANDOM time up to an exponentially growing cap: 0.5 s, then 1 s (full jitter)", rng.draws == [(0, 0.5), (0, 1.0)], rng.draws)
http, calls = scripted([OSError("connection reset"), OSError("timed out"), (201, {}, {})])
res = L.post_one("http://x", tk, ROW, http=http, sleep=lambda s: None)
check("a broken connection is retried like a 503", res[0] == "ok" and res[3] == 2)
http, calls = scripted([(400, {}, {"error": "bad"})]); res = L.post_one("http://x", tk, ROW, http=http, sleep=lambda s: None)
check("a 400 (our data is wrong) is rejected at once and NEVER retried", res[0] == "rejected" and len(calls) == 1)
http, calls = scripted([(403, {}, {"message": "Forbidden"})]); res = L.post_one("http://x", tk, ROW, http=http, sleep=lambda s: None)
check("a 403 (the token lacks the scope) fails at once: retrying cannot help", res[0] == "failed" and res[1] == 403 and len(calls) == 1)
http, calls = scripted([(503, {}, {})] * 6); res = L.post_one("http://x", tk, ROW, http=http, sleep=lambda s: None)
check("a server that never recovers: it gives up after 6 attempts, as FAILED", res[0] == "failed" and len(calls) == 6)
http, calls = scripted([(401, {}, {})] * 5); res = L.post_one("http://x", tk, ROW, http=http, sleep=lambda s: None)
check("a 401 that a new token does not cure stops after 2 refreshes instead of looping", res[0] == "failed" and res[4] == 2 and len(calls) == 3, f"{len(calls)} calls")
http, calls = scripted([(429, {}, {}), (429, {}, {}), (200, {}, {"engine": "opensearch", "total": 7, "count": 7})]); waits = []
cfg2 = {"api": "http://x/", "token_endpoint": "x", "reader": {"id": "a", "secret": "b"}}
import unittest.mock as mock
with mock.patch.object(L.D, "fetch_token", lambda *a: {"access_token": "T"}):
    out = L.verify(cfg2, [dict(ROW, mailbox="user-002", subject="alpha beta", message_id=str(i)) for i in range(7)], [("user-002", "alpha")], wait=0, http=http, sleep=waits.append, out=quiet)
check("a THROTTLED search (429 twice) is waited out and asked again, then compared", out[0]["ok"] is True and len(waits) == 3 and len(calls) == 3)

print("\nTHE COMMAND LINE")
server, cfg = S.make_server(True, True, search=True)
try:
    done = subprocess.run([sys.executable, os.path.join(HERE, "..", "scripts", "load_emails.py"), path, "--local", cfg["api"], "--limit", "120", "--wait", "0", "--concurrency", "4"], capture_output=True, text=True, timeout=120)
    check("load_emails.py --local runs end to end: loads, verifies, exits 0", done.returncode == 0 and "LOADED 120 rows" in done.stdout and "VERIFYING" in done.stdout and "OK" in done.stdout and "DIFFERENT" not in done.stdout, done.stderr.strip()[-150:])
finally:
    server.shutdown(); server.fake_search_server.shutdown()
print(f"\n{sum(RESULTS)} of {len(RESULTS)} checks passed")
raise SystemExit(0 if all(RESULTS) else 1)
