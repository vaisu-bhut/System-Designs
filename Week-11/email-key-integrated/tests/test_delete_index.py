"""
Tests scripts/delete_index.py, the one destructive command, against the stand-in search domain. Most of the checks try to make it delete the WRONG thing.

    python3 tests/test_delete_index.py
"""
import contextlib, io, os, subprocess, sys, tempfile
HERE = os.path.dirname(os.path.abspath(__file__))
for _name in ("EMAIL_API", "EMAIL_TARGET", "OPENSEARCH_URL", "OPENSEARCH_INDEX", "OPENSEARCH_REGION", "MAIL_TABLE", "AWS_PROFILE", "AWS_DEFAULT_PROFILE"):
    os.environ.pop(_name, None)                  # the tests must not see (or touch) the real stack the person running them has set up in their shell
os.environ.update({"AWS_REGION": "us-east-1", "AWS_ACCESS_KEY_ID": "AKIDEXAMPLEFAKE", "AWS_SECRET_ACCESS_KEY": "fake-secret", "AWS_SESSION_TOKEN": "fake-token"})
sys.path.insert(0, os.path.join(HERE, "..", "scripts")); sys.path.insert(0, os.path.join(HERE, "..", "lambdas", "indexer")); sys.path.insert(0, HERE)
import delete_index
from fake_search import make_fake_server
RESULTS = []
def check(name, ok, detail=""):
    RESULTS.append(bool(ok)); print(f"  [{'PASS' if ok else 'FAIL'}] {name}" + (f"  ({detail})" if detail else ""))
server, fake = make_fake_server()
URL = f"http://127.0.0.1:{server.server_address[1]}"
def world(**indexes):
    fake.indices.clear(); fake.requests.clear(); fake.refuse_delete = fake.ack_only = False
    for name, n in indexes.items():
        fake.indices[name.replace("__", "-")] = {"mapping": {"mappings": {}, "settings": {"index": {}}}, "docs": {f"d{i}": {} for i in range(n)}}
def run(*argv):
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        try:
            code = delete_index.main(["--endpoint", URL, *argv])
        except SystemExit as exc:
            code = f"exit: {exc}"
    return code, out.getvalue()
deletes = lambda: [r for r in fake.requests if r["method"] == "DELETE"]
LIVE, REBUILD, W9, GATE = "week8-mail", "week8-mail-rebuild", "emails", "gate-emails"

print("WHAT IT DOES")
world(**{"week8__mail": 4877, "week8__mail__rebuild": 4877, "emails": 1200, "gate__emails": 4950})
code, text = run(REBUILD)
check("without --yes it deletes NOTHING, and says what it would delete with the document count", code == 0 and not deletes() and sorted(fake.indices) == sorted([LIVE, REBUILD, W9, GATE]) and "WOULD DELETE" in text and "4,877 documents" in text and "--yes" in text)
code, text = run(REBUILD, "--yes")
check("with --yes it deletes exactly that index, and confirms it is gone", code == 0 and REBUILD not in fake.indices and "deleted (4,877 documents), and confirmed gone" in text)
check("the other indexes are untouched, document for document: the live week8-mail, Week 9's emails, the gate project's gate-emails",
      len(fake.indices[LIVE]["docs"]) == 4877 and len(fake.indices[W9]["docs"]) == 1200 and len(fake.indices[GATE]["docs"]) == 4950 and len(deletes()) == 1)
code, text = run(REBUILD, "--yes")
check("an index that does not exist is 'nothing to delete', not an error: exit 0", code == 0 and "does not exist, nothing to delete" in text and not deletes() == [] or (code == 0 and "nothing to delete" in text))
world(**{"week8__mail": 10, "week8__mail__rebuild": 20})
code, text = run(LIVE, REBUILD, "--yes")
check("two names at once: both deleted", code == 0 and not [i for i in fake.indices if i.startswith("week8-")])
check("every request was signed", all(r["signed"] for r in fake.requests))

print("\nTHE WRONG THING IT MUST REFUSE")
world(**{"week8__mail": 5, "emails": 7, "gate__emails": 9})
for label, names in (("another project's index (Week 9's emails)", ["emails"]), ("the gate project's index", ["gate-emails"]), ("a wildcard (week8-*)", ["week8-*"]),
                     ("everything (*)", ["*"]), ("_all", ["_all"]), ("several at once with a comma", ["week8-mail,emails"]), ("a path", ["week8-mail/_doc"]),
                     ("a hidden system index (.opendistro)", [".opendistro_security"]), ("a name that only CONTAINS week8 (my-week8-mail)", ["my-week8-mail"]), ("a capital letter (Week8-mail)", ["Week8-mail"])):
    code, text = run(*names, "--yes")
    check(f"REFUSED: {label}; nothing deleted", code == 1 and "REFUSED" in text and not deletes() and sorted(fake.indices) == ["emails", "gate-emails", "week8-mail"], text.strip()[:70])
code, text = run(REBUILD, "emails", "--yes")
check("one good name and one bad name: ALL are refused, even the good one (every name is checked before any is touched)", code == 1 and not deletes() and "REFUSED" in text and "'emails'" in text)
code, text = run("week8-", "--yes")
check("a name that is only the prefix is refused", code == 1 and not deletes())

print("\nWHEN THE NODE MISBEHAVES")
world(**{"week8__mail": 3}); fake.refuse_delete = True
code, text = run(LIVE, "--yes")
check("a node that refuses the delete: it says NOT deleted with the node's answer, and exits 1 (it does not claim success)", code == 1 and "NOT deleted" in text and "403" in text and LIVE in fake.indices)
world(**{"week8__mail": 3}); fake.ack_only = True
code, text = run(LIVE, "--yes")
check("a node that answers 'done' (200) but deletes NOTHING: the script CHECKS and says NOT deleted, exit 1 (it does not take the node's word for it)", code == 1 and "NOT deleted" in text and LIVE in fake.indices)
world(**{"week8__mail": 3}); fake.fail_next = 1
code, text = run(LIVE, "--yes")
check("a node that is down: a STOPPED line, exit 1, no traceback, nothing claimed", code == 1 and "STOPPED" in text and "Traceback" not in text)
import boto3
class Offline:
    def describe_stacks(self, StackName):
        from botocore.exceptions import EndpointConnectionError
        raise EndpointConnectionError(endpoint_url="https://cloudformation.us-east-1.amazonaws.com/")
real_client, boto3.client = boto3.client, (lambda service, **kw: Offline())
err = io.StringIO()
with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(err):
    try:
        delete_index.main([LIVE]); message = "(no exit)"
    except SystemExit as exc:
        message = str(exc)
boto3.client = real_client
check("no address anywhere (and the stack cannot be read, here: no network): ONE line says why, then how to give an address (OPENSEARCH_URL, scripts/env.sh); no traceback",
      "no domain address" in message and "OPENSEARCH_URL" in message and "could not read the outputs of the stack" in err.getvalue() and "EndpointConnectionError" in err.getvalue() and "Traceback" not in err.getvalue())
flat = tempfile.mkdtemp(); import shutil; shutil.copy(os.path.join(HERE, "..", "scripts", "delete_index.py"), flat)
alone = subprocess.run([sys.executable, "delete_index.py", "week8-x"], cwd=flat, capture_output=True, text=True, env={k: v for k, v in os.environ.items() if k != "PYTHONPATH"})
check("run ALONE in a flat folder it says what is missing and where to run it (no bare ImportError)", alone.returncode != 0 and "FULL email-key folder" in alone.stderr and "Traceback" not in alone.stderr)

server.shutdown()
print(f"\n{sum(RESULTS)} of {len(RESULTS)} checks passed")
raise SystemExit(0 if all(RESULTS) else 1)
