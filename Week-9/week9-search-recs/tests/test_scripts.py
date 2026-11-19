"""
test_scripts: runs the client, the loader, the three break scenarios and the integration script END TO END against the stand-in server
(tests/fake_opensearch.py).   python3 tests/test_scripts.py

READ THIS BEFORE TRUSTING IT: the stand-in implements my understanding of the OpenSearch API. These tests catch MY coding mistakes (wrong paths,
wrong JSON or NDJSON, a crash on an unexpected response). They say nothing about what a real cluster does. For that, run tests/it_opensearch.py
against the Docker container.
"""
import csv
import json
import os
import re
import subprocess
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
os.environ.setdefault("FAKE_HEAVY_RATE", "2e7")
for sub in ("", "scripts", "tests"):
    sys.path.insert(0, os.path.join(ROOT, sub))
import fake_opensearch                                                    # noqa: E402
from os_client import OpenSearch, OpenSearchError, OpenSearchUnavailable   # noqa: E402

RESULTS = []


def check(name, ok, detail=""):
    RESULTS.append(bool(ok))
    print(f"  [{'PASS' if ok else 'FAIL'}] {name}" + (f"  ({detail})" if detail else ""))


server, URL, STATE = fake_opensearch.start()
ENV = {**os.environ, "OPENSEARCH_URL": URL}


def run(script, *args, url=None, timeout=300):
    env = {**ENV, "OPENSEARCH_URL": url or URL}
    p = subprocess.run([sys.executable, os.path.join(ROOT, script), *args], capture_output=True, text=True, env=env, timeout=timeout)
    return p.returncode, p.stdout + p.stderr


def make_csv(path, rows=300, unique=290):
    with open(path, "w", newline="") as f:
        w = csv.writer(f, lineterminator="\n")
        w.writerow(["seq", "message_id", "to", "sender", "subject", "body", "date", "received_at"])
        for i in range(rows):
            kind = ["invoice", "meeting", "newsletter", ""][i % 4]
            body = "x " * 300000 if i == 50 else "lorem ipsum " * 20            # row 50: a 600,000-character body
            w.writerow([i + 1, f"m{i % unique:06d}@mail.example.test", f"user-{i % 7:03d}@example.test", "a@example.test",
                        (kind + " " if kind else "") + f"lantern table {i}", body, "2026-11-10T07:00:00+00:00", f"2026-11-10T{8 + i % 10:02d}:00:00.000+00:00"])


print("THE CLIENT")
c = OpenSearch(URL)
c.recreate_index("t_ndjson")
before = len(STATE.requests)
c.bulk([({"index": {"_index": "t_ndjson", "_id": "1"}}, {"a": 1}), ({"index": {"_index": "t_ndjson", "_id": "2"}}, {"a": 2})])
req = STATE.requests[-1]
check("a bulk request is NDJSON: Content-Type application/x-ndjson, four lines, and the body ends with a newline",
      req["path"] == "/_bulk" and req["content_type"] == "application/x-ndjson" and req["raw"].endswith(b"\n") and len(req["raw"].decode().strip().split("\n")) == 4)
c.recreate_index("t_strict", {"mappings": {"dynamic": "strict", "properties": {"a": {"type": "keyword"}}}})
result = c.bulk([({"index": {"_index": "t_strict", "_id": "1"}}, {"a": "ok"}), ({"index": {"_index": "t_strict", "_id": "2"}}, {"zzz": 1})])
check("BulkResult: HTTP 200 with errors=True, one success, one failure with its type", result.status == 200 and result.errors and result.succeeded == 1 and len(result.failures) == 1
      and result.first_failure["type"] == "strict_dynamic_mapping_exception")
try:
    OpenSearch("http://127.0.0.1:9").info()
    check("an unreachable cluster raises OpenSearchUnavailable with a helpful message", False)
except OpenSearchUnavailable as err:
    check("an unreachable cluster raises OpenSearchUnavailable with a helpful message", "Docker" in str(err) and "127.0.0.1:9" in str(err))
try:
    c.get("/no_such_index/_count")
    check("an HTTP error raises OpenSearchError carrying the status", False)
except OpenSearchError as err:
    check("an HTTP error raises OpenSearchError carrying the status", err.status == 404)
status, body = c.get("/no_such_index/_count", check=False)
check("check=False returns the error instead of raising it (when the error IS the demonstration)", status == 404 and body["error"]["type"] == "index_not_found_exception")

print("\nTHE LOADER")
tmp = tempfile.mkdtemp()
csv_path = os.path.join(tmp, "emails.csv")
make_csv(csv_path)
code, out = run("scripts/load_emails.py", csv_path)
idx = STATE.indices.get("emails")
check("the loader exits 0 and reports no bulk failures", code == 0 and "no bulk failures" in out, out.strip().split("\n")[-1])
check("300 rows with 10 duplicate ids become 290 documents (the same message_id is the same document id)", idx is not None and len(idx.docs) == 290 and "290" in out)
check("only the first 2,000 characters of a body are indexed (a 600,000-character body is cut)", max(len(d["body"]) for d in idx.docs.values()) <= 2000
      and len(idx.docs["m000050@mail.example.test"]["body"]) == 2000)
check("the mapping is explicit and strict, and each document has the derived fields", idx.dynamic == "strict" and set(idx.declared) == {"message_id", "mailbox", "kind", "subject", "body", "hour", "received_at"}
      and {d["kind"] for d in idx.docs.values()} == {"invoice", "meeting", "newsletter", "other"} and all(isinstance(d["hour"], int) for d in idx.docs.values()))
code, out = run("scripts/load_emails.py", csv_path, url="http://127.0.0.1:9")
check("with no cluster running, the loader says so and exits 2 (no traceback)", code == 2 and "Docker" in out and "Traceback" not in out)

print("\nSCENARIO A: mapping explosion")
code, out = run("scripts/break_scenarios.py", "a")
accepted = int(re.search(r"really in the index (\d+)", out).group(1)) if "really in the index" in out else -1
check("A runs to the end, and fewer documents are in the index than were sent", code == 0 and 0 < accepted < 1200, f"sent 1200, in the index {accepted}")
check("A shows that EVERY bulk call answered HTTP 200 although documents failed", "EVERY bulk call answered HTTP 200" in out and "errors=True" in out)
check("A's first fix (flat_object) indexes all 1,200; its second fix (dynamic strict) refuses with the strict exception",
      "failed 0, documents in the index 1200" in out and "type strict_dynamic_mapping_exception" in out)

print("\nSCENARIO B: a search that never stops")
code, out = run("scripts/break_scenarios.py", "b", "--target", "1.0")
check("B runs to the end and shows all four searches: no timeout, timeout, cancel, ordinary", code == 0 and all(s in out for s in ("no timeout: HTTP 200", "timeout: HTTP 200", "cancel: HTTP 500", "ordinary match query: HTTP 200")), out.strip().split("\n")[-1][:80])
check("B shows timed_out=True with partial hits for the timeout, and an ERROR for the cancel", "timeout: HTTP 200" in out and "timed_out=True" in out and "ERROR type search_phase_execution_exception" in out)
check("B (stand-in in its default mode) reports that the timeout SHORTENED the request, and shows the cause nested inside the cancel error", "The timeout SHORTENED the request" in out and "The cancel SHORTENED the request" in out and "the cause nested inside the error: task_cancelled_exception" in out)
os.environ["FAKE_TIMEOUT_LATE"] = "1"
code_l, out_l = run("scripts/break_scenarios.py", "b", "--target", "1.0")
check("B (stand-in in LATE mode, as on the real 3.9.0) reports that neither the timeout nor the cancel shortened the request, and warns about retries",
      code_l == 0 and "did NOT shorten the request" in out_l and "The cancel did NOT shorten the request either" in out_l and "RETRY" in out_l and "timed_out=True" in out_l)
code_p, out_p = run("scripts/probe_timeouts.py", "--sizes", "300,900", "--n", "20000", "--limit-ms", "300")
os.environ.pop("FAKE_TIMEOUT_LATE")
check("the probe prints a block per index size, in late mode shows NOT shortened, and deletes its indexes", code_p == 0 and "      300 documents" in out_p and "      900 documents" in out_p and "NOT shortened" in out_p
      and not any(n.startswith("probe_") for n in STATE.indices), out_p.strip().split("\n")[3][:100] if len(out_p.strip().split("\n")) > 3 else out_p[-200:])
code_c, out_c = run("scripts/probe_timeouts.py", "--sizes", "300,900", "--target", "1.5", "--limit-ms", "200")
check("the probe, without --n, calibrates each size to the same duration and prints its n", code_c == 0 and out_c.count("steps each") == 2 and "calibrated to about 2 s" in out_c.replace("about 2 s", "about 2 s"), out_c.strip().split("\n")[2][:100])
code_n, out_n = run("scripts/probe_timeouts.py", "--sizes", "300", "--n", "100", "--limit-ms", "500")
result_lines = [l for l in out_n.split("\n") if l.strip().startswith(("timeout", "cancel"))]
check("when the unlimited query finishes within the limit, the probe says n/a on both result lines and never 'NOT shortened'", code_n == 0 and len(result_lines) == 2 and all("n/a (it finished within the limit)" in l for l in result_lines))
code_p2, out_p2 = run("scripts/probe_timeouts.py", "--sizes", "300,900", "--n", "20000", "--limit-ms", "300")
check("the probe in the stand-in's default mode shows the larger index SHORTENED by the timeout", code_p2 == 0 and "shortened" in out_p2.split("\n")[-6] + out_p2)
code, out = run("scripts/break_scenarios.py", "b", "--target", "1.0", "--contend", "2")
check("B with --contend 2 runs concurrent heavy queries without crashing", code == 0 and "the ordinary query while 2 heavy ones run" in out)
code, out = run("scripts/break_scenarios.py", "b", "--index", "nope")
check("B with a missing index says what to do instead of crashing", "Load the emails first" in out and "Traceback" not in out)

print("\nTHE LESSON FROM THE AWS DOMAIN: a costly first query must not fool the calibration")
run("scripts/load_emails.py", csv_path)                      # recreates the index, so its first heavy query is 'cold' again
os.environ["FAKE_COLD_MS"] = "1500"
code_k, out_k = run("scripts/break_scenarios.py", "b", "--target", "1.0")
os.environ.pop("FAKE_COLD_MS")
unlimited = re.search(r"no timeout: HTTP 200 after ([0-9.]+) s", out_k)
check("with a 1.5 s first-use cost, the calibration still produces a heavy query (the unlimited run takes at least half the 1 s target; the old calibration produced 0.0 s)",
      code_k == 0 and unlimited is not None and float(unlimited.group(1)) >= 0.5, f"unlimited run: {unlimited.group(1) if unlimited else '?'} s")
run("scripts/load_emails.py", csv_path)
os.environ["FAKE_HEAVY_RATE"] = "1e12"
code_q, out_q = run("tests/it_opensearch.py", timeout=600)
os.environ["FAKE_HEAVY_RATE"] = "2e7"
check("when even the longest allowed query is too quick to test anything, it_opensearch.py says the timeout checks could NOT be made, instead of printing meaningless rows",
      code_q == 0 and "could NOT be made" in out_q and "timeout of 300 ms makes the heavy query return sooner" not in out_q)

print("\nSCENARIO C: the cold start")
code, out = run("scripts/break_scenarios.py", "c")
check("C (local only) shows the empty list, the popularity fallback, the known-items table and the new-item blend",
      code == 0 and "collaborative filtering: []" in out and "0 known item(s)" in out and "tech-digest-new" in out and "run with --cluster" in out)
code, out = run("scripts/break_scenarios.py", "c", "--cluster")
check("C --cluster also runs significant_terms and more_like_this on the cluster", code == 0 and "significant_terms among readers" in out and "more_like_this for the email" in out and "Traceback" not in out)

print("\nTHE INTEGRATION SCRIPT (against the stand-in: a PASS here means nothing about OpenSearch)")
code, out = run("tests/it_opensearch.py", timeout=600)
m = re.search(r"(\d+) PASS, (\d+) FAIL, (\d+) OBSERVED", out)
check("it_opensearch.py runs every check and ends with the paste-back block", code == 0 and m is not None and "PASTE THIS BACK" in out and "Traceback" not in out, m.group(0) if m else out[-300:])
check("it_opensearch.py reports no FAIL against the stand-in", m is not None and m.group(2) == "0", m.group(0) if m else "")
code, out = run("tests/it_opensearch.py", url="http://127.0.0.1:9")
check("with no cluster, it_opensearch.py says so and exits 2", code == 2 and "Docker" in out)
print(f"\n{sum(RESULTS)} of {len(RESULTS)} checks passed")
sys.exit(0 if all(RESULTS) else 1)
