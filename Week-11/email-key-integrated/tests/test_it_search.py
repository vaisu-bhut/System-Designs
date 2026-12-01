"""
Tests tests/it_search.py, the integration script, against the STAND-IN server (tests/fake_search.py).

This does NOT test OpenSearch. It tests the SCRIPT: that it passes when the node behaves as the code assumes, that it NOTICES when the node does not (the
stand-in is made to misbehave on purpose: it ignores the strict mapping, it stems words, it ranks without BM25), that it refuses to touch anything but
its own indexes on a local node, and that it runs as a real command with no AWS credentials in the environment.

    ENGINE_A=/path/to/engine_a.py python3 tests/test_it_search.py
The real verdict comes only from running tests/it_search.py against a real OpenSearch.
"""
import contextlib, io, os, subprocess, sys, tempfile
HERE = os.path.dirname(os.path.abspath(__file__))
for _name in ("EMAIL_API", "EMAIL_TARGET", "OPENSEARCH_URL", "OPENSEARCH_INDEX", "OPENSEARCH_REGION", "MAIL_TABLE", "AWS_PROFILE", "AWS_DEFAULT_PROFILE",
              "AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY", "AWS_SESSION_TOKEN"):
    os.environ.pop(_name, None)                  # the tests must not see (or touch) the real stack the person running them has set up in their shell
sys.path.insert(0, HERE)
ENGINE_A = os.environ.get("ENGINE_A", os.path.join(HERE, "..", "..", "email_lab", "engine_a.py"))
RESULTS = []
def check(name, ok, detail=""):
    RESULTS.append(bool(ok)); print(f"  [{'PASS' if ok else 'FAIL'}] {name}" + (f"  ({detail})" if detail else ""))

import it_search
from fake_search import make_fake_server
server, fake = make_fake_server()
URL = f"http://127.0.0.1:{server.server_address[1]}"
day = tempfile.mkdtemp()
subprocess.run([sys.executable, ENGINE_A, "--count", os.environ.get("ROWS", "300"), "--seed", "1", "--out", day], check=True, capture_output=True)
CSV = os.path.join(day, "emails.csv")

def run(*argv, scoring="bm25", lenient=False, stemming=False, keep_indices=False, refuse_delete=False):
    fake.indices.clear() if not keep_indices else None
    fake.requests.clear(); fake.searches.clear(); fake.item_failures.clear(); fake.fail_next = 0
    fake.scoring, fake.lenient, fake.stemming, fake.refuse_delete = scoring, lenient, stemming, refuse_delete
    it_search.ROWS.clear(); it_search.CREATED.clear()
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        code = it_search.main(list(argv))
    rows = list(it_search.ROWS)
    return code, out.getvalue(), rows
fails = lambda rows: [n for s, n, _ in rows if s == "FAIL"]
passes = lambda rows: [n for s, n, _ in rows if s == "PASS"]
seen = lambda rows: [n for s, n, _ in rows if s == "OBSERVED"]

print("A NODE THAT BEHAVES AS THE CODE ASSUMES")
code, text, rows = run("--endpoint", URL, "--csv", CSV)
check("every check passes and the exit code is 0", code == 0 and not fails(rows), f"{len(passes(rows))} PASS, {len(fails(rows))} FAIL, {len(seen(rows))} OBSERVED; failing: {fails(rows)[:2]}")
check("it covers the node, the mapping, the strict refusal, the analyzer, the semantics, the date bounds, the round trip, the window, refresh, BM25 and the scale section", len(passes(rows)) >= 38 and any("practice day" in n for n in passes(rows)) and any("BM25" in n for n in passes(rows)))
check("the measurements are OBSERVED and not judged: the node, the tokens, the refusal text, the refresh delay, the BM25 drift and scores, whole word against substring",
      len(seen(rows)) == 8 and any("refresh" in n or "SEARCHED" in n for n in seen(rows)) and any("drift" in n for n in seen(rows)))
check("the output ends with a block to paste back, with the counts", "=== PASTE THIS BACK" in text and f"{len(passes(rows))} PASS, 0 FAIL, {len(seen(rows))} OBSERVED" in text)
check("the practice day went through the REAL Indexer and the REAL Reader: whole-word answers in every mailbox, and the substring figures are shown", any("letter:" in d and "substring" in d for _, _, d in rows))
check("every request to the node was signed", all(r["signed"] for r in fake.requests))
check("it leaves NOTHING behind: no it8_ index is left", not [i for i in fake.indices if i.startswith("it8_")], str(sorted(fake.indices)))

print("\nIT TOUCHES ONLY ITS OWN INDEXES")
fake.indices.clear()
fake.indices["week8-mail"] = {"mapping": {"mappings": {"properties": {}}, "settings": {"index": {}}}, "docs": {"keep|1": {"subject": "do not touch"}, "keep|2": {"subject": "me either"}}}
fake.indices["emails"] = {"mapping": {"mappings": {"properties": {}}, "settings": {"index": {}}}, "docs": {"w9|1": {"title": "week 9"}}}
code, text, rows = run("--endpoint", URL, keep_indices=True)
check("an index of the live system (week8-mail) and one of Week 9 (emails) on the same node are untouched, with every document", sorted(fake.indices) == ["emails", "week8-mail"]
      and len(fake.indices["week8-mail"]["docs"]) == 2 and len(fake.indices["emails"]["docs"]) == 1 and code == 0)
code, text, rows = run("--endpoint", URL, "--keep")
kept = sorted(i for i in fake.indices if i.startswith("it8_"))
check("--keep leaves the it8_ indexes, and says which", code == 0 and len(kept) == 8 and "kept:" in text and all(k in text for k in kept), f"{len(kept)} kept")

print("\nA NODE THAT DOES NOT BEHAVE AS ASSUMED: the script must say so")
code, text, rows = run("--endpoint", URL, "--csv", CSV, lenient=True)
check("a node that ignores the strict mapping: exactly that check FAILS and the exit code is 1", code == 1 and len(fails(rows)) == 1 and "undeclared field is refused" in fails(rows)[0], str(fails(rows)))
code, text, rows = run("--endpoint", URL, "--csv", CSV, stemming=True)
check("a node whose analyzer STEMS words: the analyzer check and the whole-word searches FAIL (exit 1)",
      code == 1 and any("does NOT stem" in n for n in fails(rows)) and any("WHOLE WORD" in n for n in fails(rows)), f"{len(fails(rows))} failures")
check("...but the practice-day section still PASSES: its vocabulary has no plural of the eight query words, so it could never have caught a stemmer; the hand-made 'monthly reports' does",
      not any("mailboxes x" in n for n in fails(rows)) and any("mailboxes x" in n for n in passes(rows)))
code, text, rows = run("--endpoint", URL, scoring="count")
check("a node that ranks without BM25 (a shorter subject does not score higher): the BM25 checks FAIL (exit 1)", code == 1 and sum("BM25 on the real node" in n for n in fails(rows)) == 2, str([n[:40] for n in fails(rows)]))
code, text, rows = run("--endpoint", URL, refuse_delete=True)
check("a node that REFUSES the cleanup: the script says so, names every index it could not delete, and exits 1 (it does not pretend it left nothing behind)",
      code == 1 and len(fails(rows)) == 1 and "was deleted" in fails(rows)[0] and sum(1 for i in fake.indices if i.startswith("it8_")) == 8 and all(i in text for i in fake.indices))
check("a FAIL shows the detail you need, in the output and in the paste-back block", "[FAIL    ]" in text and text.split("=== PASTE THIS BACK")[1].count("[FAIL]") == len(fails(rows)))

print("\nSAFETY AND ERRORS")
code, text, rows = run("--endpoint", "https://search-w9-icigcvmmkvc7kjqxiwbxttdc2m.us-east-1.es.amazonaws.com")
check("a node that is not on this machine is REFUSED (exit 2), with no request sent", code == 2 and "REFUSED" in text and "--allow-remote" in text and not fake.requests and not rows)
code, text, rows = run("--endpoint", "http://nonexistent-host.invalid:9200", "--allow-remote")
check("--allow-remote lifts the refusal (it then tries to reach the host and says it cannot)", code == 2 and "REFUSED" not in text and "cannot reach a node" in text)
code, text, rows = run("--endpoint", "http://127.0.0.1:9")
check("no node running: exit 2 and the exact docker command to start the Week 9 container, pinned to 3.9.0", code == 2 and "cannot reach a node at http://127.0.0.1:9" in text and "opensearchproject/opensearch:3.9.0" in text and "DISABLE_SECURITY_PLUGIN=true" in text)
env = {k: v for k, v in os.environ.items() if not k.startswith("AWS_") and k != "PYTHONPATH"}
fake.indices.clear(); fake.scoring, fake.lenient, fake.stemming = "bm25", False, False
cli = subprocess.run([sys.executable, os.path.join(HERE, "it_search.py"), "--endpoint", URL], capture_output=True, text=True, env=env, cwd=tempfile.mkdtemp())
check("run as a real COMMAND from another folder, with no AWS credentials in the environment (it signs with dummy ones): exit 0, and the block to paste back",
      cli.returncode == 0 and "0 FAIL" in cli.stdout and "=== PASTE THIS BACK" in cli.stdout, f"exit {cli.returncode}; {cli.stderr.strip()[:90]}")

server.shutdown()
print(f"\n{sum(RESULTS)} of {len(RESULTS)} checks passed")
raise SystemExit(0 if all(RESULTS) else 1)
