"""
test_awscurl: scripts/awscurl.py, run as a real command against (a) the local stand-in server (Docker-like, no authentication) and
(b) the stand-in front door that verifies AWS signatures, loaded from tests/test_sigv4.py so there is ONE judge.   python3 tests/test_awscurl.py
Needs botocore for part (b) (pip install boto3). A pass shows the helper builds and sends requests correctly. It does not show what a real cluster answers.
"""
import json
import os
import subprocess
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "tests"))
sys.path.insert(0, os.path.join(ROOT, "scripts"))
RESULTS = []


def check(name, ok, detail=""):
    RESULTS.append(bool(ok))
    print(f"  [{'PASS' if ok else 'FAIL'}] {name}" + (f"  ({detail})" if detail else ""))


# the signing judge and the front door live in test_sigv4.py; everything BEFORE its first test is definitions, so load just that part
source = open(os.path.join(ROOT, "tests", "test_sigv4.py")).read().split('print("THE JUDGE ITSELF")')[0]
saved_env = dict(os.environ)
judge = {"__name__": "judge", "__file__": os.path.join(ROOT, "tests", "test_sigv4.py")}
exec(compile(source, "test_sigv4_definitions", "exec"), judge)
os.environ.clear()
os.environ.update(saved_env)                                   # the definitions set AWS variables; this test passes its own to each command

import fake_opensearch                                         # noqa: E402

server, URL, STATE = fake_opensearch.start()


def run(*args, url=URL, env=None, stdin=None):
    full = {k: v for k, v in saved_env.items() if not k.startswith(("OPENSEARCH_", "AWS_"))}
    full["OPENSEARCH_URL"] = url
    full.update(env or {})
    p = subprocess.run([sys.executable, os.path.join(ROOT, "scripts", "awscurl.py"), *args], capture_output=True, text=True, env=full, input=stdin, timeout=60)
    return p.returncode, p.stdout, p.stderr


print("AGAINST THE LOCAL STAND-IN (no authentication, like Docker)")
code, out, err = run("GET", "/_cluster/health")
check("a plain GET: exit 0, the JSON answer on standard output, the request line and the status on standard error",
      code == 0 and json.loads(out)["status"] == "green" and "HTTP 200" in err and "GET " + URL + "/_cluster/health" in err, err.strip().split("\n")[0][:70])
check("the request line names how it authenticates (none, for a local address)", "[none (no authentication)]" in err)
code, out, err = run("PUT", "/t_idx", '{"settings": {"index": {"number_of_shards": 1}}}')
check("PUT with a JSON body creates an index", code == 0 and json.loads(out)["acknowledged"] is True)
code, out, err = run("POST", "/t_idx/_search?size=1&timeout=1s", '{"query": {"match_all": {}}}')
last = STATE.requests[-1]
check("a query string inside the path is sent as parameters, and the JSON body arrives intact",
      code == 0 and last["params"] == {"size": "1", "timeout": "1s"} and json.loads(last["raw"]) == {"query": {"match_all": {}}} and last["content_type"] == "application/json", str(last["params"]))
path = os.path.join(tempfile.mkdtemp(), "q.json")
open(path, "w").write('{"query": {"match_all": {}}, "size": 2}')
code, out, err = run("POST", "/t_idx/_search", "@" + path)
check("a body read from a file with @file", code == 0 and json.loads(STATE.requests[-1]["raw"])["size"] == 2)
code, out, err = run("POST", "/t_idx/_search", "-", stdin='{"size": 3, "query": {"match_all": {}}}')
check("a body read from standard input with -", code == 0 and json.loads(STATE.requests[-1]["raw"])["size"] == 3)
before = len(STATE.requests)
code, out, err = run("POST", "/t_idx/_search", '{"query": ')
check("an invalid JSON body is refused locally with exit 2 and NOTHING is sent", code == 2 and "not valid JSON" in err and len(STATE.requests) == before)
code, out, err = run("GET", "/no_such_index/_count")
check("an error status: exit 1, the error JSON still printed, HTTP 404 on standard error", code == 1 and json.loads(out)["error"]["type"] == "index_not_found_exception" and "HTTP 404" in err)
BULK = '{"index": {"_index": "t_idx", "_id": "1"}}\n{"a": 1}\n{"index": {"_index": "t_idx", "_id": "2"}}\n{"a": 2}'
code, out, err = run("POST", "/_bulk", "-", stdin=BULK)
check("without --ndjson a bulk body is refused locally (it is two or more JSON documents, not one)", code == 2 and "not valid JSON" in err)
code, out, err = run("POST", "/_bulk", "-", "--ndjson", stdin=BULK)
last = STATE.requests[-1]
check("with --ndjson the body is sent as NDJSON with a final newline, and the bulk answer comes back",
      code == 0 and last["content_type"] == "application/x-ndjson" and last["raw"].endswith(b"\n") and json.loads(out)["errors"] is False and len(json.loads(out)["items"]) == 2)
code, out, err = run("GET", "/", url="http://127.0.0.1:9")
check("no cluster at the address: exit 2 and a clear message, no traceback", code == 2 and "cannot reach" in err and "Traceback" not in err)
code, out, err = run("get", "/_cluster/health")
check("the method is accepted in lower case", code == 0)

print("\nAGAINST THE SIGNATURE-VERIFYING FRONT DOOR (what AWS does)")
door, door_url, handler = judge["start_door"]()
signed = {"OPENSEARCH_AUTH": "sigv4", "OPENSEARCH_AWS_REGION": "us-east-1", "AWS_ACCESS_KEY_ID": "AKIDTEST", "AWS_SECRET_ACCESS_KEY": judge["KEYS"]["AKIDTEST"],
          "AWS_EC2_METADATA_DISABLED": "true", "AWS_SHARED_CREDENTIALS_FILE": "/nonexistent/credentials", "AWS_CONFIG_FILE": "/nonexistent/config"}
code, out, err = run("GET", "/_cluster/health", url=door_url, env=signed)
check("a signed GET is accepted: exit 0, the request line says SigV4, and the front door saw an Authorization header",
      code == 0 and "[SigV4]" in err and "authorization" in handler.log[-1]["headers"], err.strip().split("\n")[0][-30:])
code, out, err = run("POST", "/emails/_search?size=2", '{"query": {"match": {"subject": "report"}}}', url=door_url, env=signed)
check("a signed POST with a body and a query string is accepted", code == 0 and json.loads(out)["ok"] is True and handler.log[-1]["path"] == "/emails/_search?size=2")
code, out, err = run("GET", "/_cluster/health", url=door_url, env={**signed, "AWS_SECRET_ACCESS_KEY": "the-wrong-secret"})
check("a wrong secret: exit 1 and HTTP 403 with the signature complaint", code == 1 and "HTTP 403" in err and "signature" in out)
code, out, err = run("GET", "/_cluster/health", url=door_url, env={**signed, "OPENSEARCH_AUTH": "none"})
check("deliberately unsigned (OPENSEARCH_AUTH=none): exit 1 and the 'anonymous' refusal", code == 1 and "HTTP 403" in err and "anonymous" in out)
door.shutdown()
print(f"\n{sum(RESULTS)} of {len(RESULTS)} checks passed")
sys.exit(0 if all(RESULTS) else 1)
