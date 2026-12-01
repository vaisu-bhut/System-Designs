"""test_index_count: the index counting script, against the fake search domain and a fake `aws` command.   python3 tests/test_index_count.py"""
import io, os, stat, subprocess, sys, tempfile, contextlib
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "scripts")); sys.path.insert(0, os.path.join(HERE, "..", "scripts", "standin")); sys.path.insert(0, os.path.join(HERE, "..", "handler"))
import index_count as IC
from fake_search import make_fake_server
from search_client import SearchClient

RESULTS = []
def check(name, ok, detail=""):
    RESULTS.append(bool(ok)); print(f"  [{'PASS' if ok else 'FAIL'}] {name}" + (f"  ({detail})" if detail else ""))

os.environ.update({"AWS_REGION": "us-east-1", "AWS_ACCESS_KEY_ID": "AKIDEXAMPLEFAKE", "AWS_SECRET_ACCESS_KEY": "fake-secret", "AWS_SESSION_TOKEN": "fake-token"})
server, fake = make_fake_server()
URL = f"http://127.0.0.1:{server.server_address[1]}"
def run(*argv):
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        code = IC.main(list(argv))
    return code, out.getvalue()

print("COUNTING")
code, text = run("--endpoint", URL, "--index", "gate-emails")
check("an index that does not exist yet: exit 1 and it says so (nothing indexed yet)", code == 1 and "does not exist" in text, text.strip())
client = SearchClient(URL, "gate-emails"); client.ensure_index()
for i in range(7):
    client.index_doc(f"user-001:m{i}", {"mailbox": "user-001", "subject": f"s{i}", "body": "", "received_at": "2026-11-27T00:00:00.000+00:00", "sent_by": "x"})
code, text = run("--endpoint", URL, "--index", "gate-emails")
check("it counts the documents of the index, with a signed request: 7", code == 0 and "7 messages" in text and all(r["signed"] for r in fake.requests), text.strip())
code, text = run("--endpoint", URL, "--index", "gate-emails", "--expect", "7")
check("--expect with the right number: it says it matches, exit 0", code == 0 and "matches the 7 expected" in text)
code, text = run("--endpoint", URL, "--index", "gate-emails", "--expect", "5")
check("--expect with the wrong number: DIFFERENT, with the difference, exit 1", code == 1 and "DIFFERENT" in text and "+2" in text, text.strip().split("\n")[-1][:80])
os.environ["OPENSEARCH_URL"] = URL
code, text = run("--index", "gate-emails")
check("the address can come from OPENSEARCH_URL, as with the Week 9 helper", code == 0 and "7 messages" in text)
del os.environ["OPENSEARCH_URL"]
code, text = run("--endpoint", "http://127.0.0.1:9", "--index", "gate-emails")
check("a domain that cannot be reached: exit 2 and a clear message", code == 2 and "could not reach" in text, text.strip()[:70])
fake.fail_next = 0
saved = {k: os.environ.pop(k) for k in ("AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY", "AWS_SESSION_TOKEN")}
os.environ.update({"AWS_EC2_METADATA_DISABLED": "true", "AWS_SHARED_CREDENTIALS_FILE": "/nonexistent", "AWS_CONFIG_FILE": "/nonexistent"})
code, text = run("--endpoint", URL, "--index", "gate-emails")
check("with no AWS credentials to sign with, exit 2 and it says so", code == 2 and "credentials" in text, text.strip()[:80])
os.environ.update(saved)

print("\nFINDING THE DOMAIN FROM THE STACK (with a fake `aws` command)")
shim_dir = tempfile.mkdtemp(); shim = os.path.join(shim_dir, "aws")
def write_shim(answer):
    open(shim, "w").write("#!/usr/bin/env python3\nimport json\nprint(json.dumps(" + repr(answer) + "))\n")
    os.chmod(shim, os.stat(shim).st_mode | stat.S_IEXEC)
old = os.environ["PATH"]; os.environ["PATH"] = shim_dir + os.pathsep + old
try:
    write_shim([f"opensearch {URL} index gate-emails"])
    code, text = run("--expect", "7")
    check("the address and the index name are read from the stack's SearchBackend output", code == 0 and "7 messages" in text and "matches" in text, text.strip().split("\n")[0][:90])
    write_shim(["dynamodb"])
    try:
        run(); ok = False
    except SystemExit as e:
        ok = "does not run with OpenSearch" in str(e)
    check("a stack without search says so, instead of failing mysteriously", ok)
finally:
    os.environ["PATH"] = old
server.shutdown()
print(f"\n{sum(RESULTS)} of {len(RESULTS)} checks passed")
raise SystemExit(0 if all(RESULTS) else 1)
