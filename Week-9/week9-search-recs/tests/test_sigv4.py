"""
test_sigv4: the client's AWS request signing, checked by an INDEPENDENT verifier.   python3 tests/test_sigv4.py

Needs botocore (pip install boto3). No network and no AWS: a small server in this file plays the part of the domain's front door.

How the checking works, and why it can be trusted:
  1. verify_sigv4() below is written from the SigV4 specification with nothing but hmac and hashlib. It is first run on the example
     request published in AWS's own SigV4 test suite ("get-vanilla"); it must reproduce AWS's signature exactly. Only then is it used as a judge.
  2. The judge then checks every request the real client sends over real HTTP: GET, JSON POST with a query string, NDJSON bulk, a path with
     an @ sign, temporary credentials with a session token. A tampered body, a wrong secret and an unsigned request must all be REFUSED.
What this does NOT show: that AWS accepts the requests. Only the real domain can show that (scripts/aws_check.py).
"""
import hashlib
import hmac
import json
import os
import re
import subprocess
import sys
import threading
import time
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "scripts"))

try:
    import botocore                                                     # noqa: F401
except ImportError:
    print("botocore is not installed: pip install boto3")
    sys.exit(2)
from os_client import OpenSearch, OpenSearchAuthError, OpenSearchError  # noqa: E402

RESULTS = []


def check(name, ok, detail=""):
    RESULTS.append(bool(ok))
    print(f"  [{'PASS' if ok else 'FAIL'}] {name}" + (f"  ({detail})" if detail else ""))


# --------------------------------------------------------------------------------------------------------------------
# the independent judge, written from the specification
# --------------------------------------------------------------------------------------------------------------------
def _hmac(key, message):
    return hmac.new(key, message.encode(), hashlib.sha256).digest()


def sigv4_signature(secret, method, path, query, headers, signed_headers, body, amz_date, scope_date, region, service):
    canonical_headers = "".join(f"{name}:{' '.join(headers[name].split())}\n" for name in signed_headers)
    pairs = sorted((urllib.parse.quote(k, safe="-_.~"), urllib.parse.quote(v, safe="-_.~")) for k, v in urllib.parse.parse_qsl(query, keep_blank_values=True))
    canonical = "\n".join([method, urllib.parse.quote(path, safe="/~"), "&".join(f"{k}={v}" for k, v in pairs), canonical_headers,
                           ";".join(signed_headers), hashlib.sha256(body).hexdigest()])
    scope = f"{scope_date}/{region}/{service}/aws4_request"
    to_sign = "\n".join(["AWS4-HMAC-SHA256", amz_date, scope, hashlib.sha256(canonical.encode()).hexdigest()])
    key = _hmac(("AWS4" + secret).encode(), scope_date)
    for part in (region, service, "aws4_request"):
        key = _hmac(key, part)
    return hmac.new(key, to_sign.encode(), hashlib.sha256).hexdigest()


AUTH_RE = re.compile(r"AWS4-HMAC-SHA256 Credential=([^/]+)/(\d{8})/([^/]+)/([^/]+)/aws4_request, SignedHeaders=([^,]+), Signature=([0-9a-f]{64})")


def verify_sigv4(method, target, headers, body, keys, service="es", region="us-east-1", expect_token=None):
    """headers: lowercase names. Returns (ok, reason)."""
    match = AUTH_RE.match(headers.get("authorization", ""))
    if not match:
        return False, "no valid Authorization header"
    access_key, scope_date, got_region, got_service, signed, signature = match.groups()
    signed_headers = signed.split(";")
    if access_key not in keys:
        return False, "unknown access key"
    if (got_region, got_service) != (region, service):
        return False, f"scope is {got_region}/{got_service}, expected {region}/{service}"
    if any(h not in headers for h in signed_headers) or "host" not in signed_headers or "x-amz-date" not in signed_headers:
        return False, "a signed header is missing, or host or x-amz-date is not signed"
    if expect_token is not None and (headers.get("x-amz-security-token") != expect_token or "x-amz-security-token" not in signed_headers):
        return False, "the session token is missing or not signed"
    sent = datetime.strptime(headers["x-amz-date"], "%Y%m%dT%H%M%SZ").replace(tzinfo=timezone.utc)
    if abs((datetime.now(timezone.utc) - sent).total_seconds()) > 300:
        return False, "the request time is more than 5 minutes off"
    path, _, query = target.partition("?")
    expected = sigv4_signature(keys[access_key], method, path, query, headers, signed_headers, body, headers["x-amz-date"], scope_date, region, service)
    return (True, "ok") if hmac.compare_digest(expected, signature) else (False, "the signature does not match")


# --------------------------------------------------------------------------------------------------------------------
# a stand-in for the domain's front door
# --------------------------------------------------------------------------------------------------------------------
KEYS = {"AKIDTEST": "test-secret-key-0123456789"}


class Door(BaseHTTPRequestHandler):
    log, open_mode, expect_token = [], False, None

    def log_message(self, *a):
        pass

    def reply(self, status, body):
        data = json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def handle_any(self, method):
        body = self.rfile.read(int(self.headers.get("Content-Length", 0)))
        headers = {k.lower(): v for k, v in self.headers.items()}
        type(self).log.append({"method": method, "path": self.path, "headers": headers, "body": body})
        if not type(self).open_mode:
            if "authorization" not in headers:
                return self.reply(403, {"Message": f"User: anonymous is not authorized to perform: es:ESHttp{method.title()} because no resource-based policy allows the es:ESHttp{method.title()} action"})
            ok, why = verify_sigv4(method, self.path, headers, body, KEYS, expect_token=type(self).expect_token)
            if not ok:
                return self.reply(403, {"message": f"The request signature we calculated does not match the signature you provided ({why})"})
        path = self.path.split("?")[0]
        if path == "/":
            return self.reply(200, {"version": {"distribution": "opensearch", "number": "3.7.0", "lucene_version": "10.x"}})
        if path == "/_cluster/health":
            return self.reply(200, {"status": "green", "number_of_nodes": 1, "active_shards": 2, "unassigned_shards": 0})
        if path == "/_cat/nodes":
            return self.reply(200, [{"name": "node-1", "node.role": "dimr", "heap.percent": "41", "ram.percent": "88", "cpu": "3"}])
        if path == "/_cat/indices":
            return self.reply(200, [{"index": "emails", "health": "green", "docs.count": "4950", "store.size": "3mb"}, {"index": ".kibana_1", "health": "green", "docs.count": "1", "store.size": "5kb"}])
        if path == "/_bulk":
            return self.reply(200, {"took": 1, "errors": False, "items": [{"index": {"_id": "1", "status": 201}}]})
        return self.reply(200, {"ok": True, "path": self.path, "body_bytes": len(body)})

    def do_GET(self):
        self.handle_any("GET")

    def do_POST(self):
        self.handle_any("POST")

    def do_PUT(self):
        self.handle_any("PUT")


def start_door(open_mode=False, expect_token=None):
    handler = type("D", (Door,), {"log": [], "open_mode": open_mode, "expect_token": expect_token})
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server, f"http://127.0.0.1:{server.server_address[1]}", handler


def set_env(**kw):
    for k, v in kw.items():
        if v is None:
            os.environ.pop(k, None)
        else:
            os.environ[k] = v


BASE_ENV = dict(AWS_ACCESS_KEY_ID="AKIDTEST", AWS_SECRET_ACCESS_KEY=KEYS["AKIDTEST"], AWS_SESSION_TOKEN=None, OPENSEARCH_AUTH="sigv4", OPENSEARCH_AWS_REGION="us-east-1",
                AWS_EC2_METADATA_DISABLED="true", AWS_SHARED_CREDENTIALS_FILE="/nonexistent/credentials", AWS_CONFIG_FILE="/nonexistent/config", AWS_PROFILE=None,
                OPENSEARCH_USER=None, OPENSEARCH_URL=None, AWS_REGION=None, AWS_DEFAULT_REGION=None)
set_env(**BASE_ENV)

print("THE JUDGE ITSELF")
vector = sigv4_signature("wJalrXUtnFEMI/K7MDENG+bPxRfiCYEXAMPLEKEY", "GET", "/", "", {"host": "example.amazonaws.com", "x-amz-date": "20150830T123600Z"}, ["host", "x-amz-date"], b"",
                         "20150830T123600Z", "20150830", "us-east-1", "service")
check("the judge reproduces the signature in AWS's published SigV4 example (get-vanilla) exactly", vector == "5fa00fa31553b73ebf1942676e86291e8372ff2a2260956d9b8aae1d763fbf31", vector[:16] + "...")

print("\nTHE CLIENT'S SIGNED REQUESTS, JUDGED OVER REAL HTTP")
server, url, door = start_door()
client = OpenSearch(url)
check("the client signs because it was told to (OPENSEARCH_AUTH=sigv4) and reports it", client.signing and client.region == "us-east-1" and "SigV4" in client.describe_auth(), client.describe_auth()[:70])
status, body = client.get("/")
check("a signed GET / is accepted by the judge", status == 200 and body["version"]["number"] == "3.7.0")
status, body = client.post("/emails/_search", {"query": {"match": {"subject": "report invoice"}}, "size": 3}, params={"cancel_after_time_interval": "1000ms", "pretty": "true"})
check("a signed JSON POST with a query string and a body is accepted (the body and the query string are both covered by the signature)", status == 200 and body["body_bytes"] > 10, door.log[-1]["path"])
result = client.bulk([({"index": {"_index": "emails", "_id": "m1"}}, {"subject": "hello"}), ({"index": {"_index": "emails", "_id": "m2"}}, {"subject": "world"})])
check("a signed NDJSON bulk request is accepted", result.status == 200 and door.log[-1]["path"] == "/_bulk" and door.log[-1]["headers"]["content-type"] == "application/x-ndjson")
status, body = client.get("/emails/_doc/m000000@mail.example.test")
check("a path with an @ sign (a message_id) is signed correctly", status == 200 and door.log[-1]["path"] == "/emails/_doc/m000000@mail.example.test")
headers = door.log[-1]["headers"]
check("every request carries Authorization, X-Amz-Date and a signed host header, for service es in us-east-1",
      "AWS4-HMAC-SHA256" in headers["authorization"] and "/us-east-1/es/aws4_request" in headers["authorization"] and "x-amz-date" in headers
      and re.search(r"SignedHeaders=[^,]*\bhost\b", headers["authorization"]) is not None)

print("\nWHAT MUST BE REFUSED")
signed = client._sign("POST", url + "/emails/_search", b'{"size": 1}', {"Content-Type": "application/json", "Accept": "application/json"})
request = urllib.request.Request(url + "/emails/_search", data=b'{"size": 999999}', method="POST", headers=signed)
try:
    urllib.request.urlopen(request, timeout=10)
    tampered = None
except urllib.error.HTTPError as err:
    tampered = err.code
check("a request whose BODY was changed after signing is refused with HTTP 403", tampered == 403, f"HTTP {tampered}")
status, body = OpenSearch(url, auth="none").request("GET", "/", check=False)
check("an UNSIGNED request is refused with HTTP 403 and the 'anonymous' message", status == 403 and "anonymous" in body["Message"], f"HTTP {status}")
set_env(AWS_SECRET_ACCESS_KEY="a-different-secret")
try:
    OpenSearch(url).get("/")
    wrong = None
except OpenSearchError as err:
    wrong = err
check("a request signed with the WRONG secret is refused with HTTP 403 (the error carries the status)", wrong is not None and wrong.status == 403 and "signature" in str(wrong), str(wrong)[:90] if wrong else "")
set_env(AWS_SECRET_ACCESS_KEY=KEYS["AKIDTEST"])
server.shutdown()

print("\nTEMPORARY CREDENTIALS (as with aws sso login or an assumed role)")
server, url, door = start_door(expect_token="TOKEN-123")
set_env(AWS_SESSION_TOKEN="TOKEN-123")
status, body = OpenSearch(url).get("/")
check("with a session token, the token is sent AND signed, and the judge accepts the request", status == 200 and door.log[-1]["headers"].get("x-amz-security-token") == "TOKEN-123")
set_env(AWS_SESSION_TOKEN=None)
server.shutdown()

print("\nHOW THE CLIENT DECIDES, WITHOUT ANY NETWORK CALL")
set_env(OPENSEARCH_AUTH=None, OPENSEARCH_AWS_REGION=None)
aws = OpenSearch("https://search-week9-search-abc123xyz.us-east-1.es.amazonaws.com")
check("an address ending in .amazonaws.com means SigV4, and the region is read from the address", aws.signing and aws.region == "us-east-1")
check("a localhost address means no authentication", not OpenSearch("http://localhost:9200").signing and OpenSearch("http://localhost:9200").auth is None and "none" in OpenSearch("http://localhost:9200").describe_auth())
check("a user name means HTTP basic auth, even for an AWS address", not OpenSearch("https://x.us-east-1.es.amazonaws.com", user="admin", password="pw").signing and OpenSearch("https://x.us-east-1.es.amazonaws.com", user="admin", password="pw").auth.startswith("Basic "))
check("auth='none' overrides the address (this is how the unsigned security check is made)", not OpenSearch("https://x.us-east-1.es.amazonaws.com", auth="none").signing)
set_env(OPENSEARCH_AWS_REGION="eu-west-1")
check("OPENSEARCH_AWS_REGION overrides the region read from the address", OpenSearch("https://x.us-east-1.es.amazonaws.com").region == "eu-west-1")
set_env(OPENSEARCH_AWS_REGION=None)
try:
    OpenSearch("https://custom.example.com", auth="sigv4")
    no_region = None
except OpenSearchAuthError as err:
    no_region = str(err)
check("when the region cannot be told, the client says to set OPENSEARCH_AWS_REGION", no_region is not None and "OPENSEARCH_AWS_REGION" in no_region)
try:
    OpenSearch("http://localhost:9200", auth="banana")
    bad = None
except ValueError as err:
    bad = str(err)
check("an unknown OPENSEARCH_AUTH value is rejected with a clear message", bad is not None and "sigv4, basic or none" in bad)

print("\nWHEN SIGNING IS IMPOSSIBLE")
set_env(AWS_ACCESS_KEY_ID=None, AWS_SECRET_ACCESS_KEY=None, OPENSEARCH_AUTH="sigv4", OPENSEARCH_AWS_REGION="us-east-1")
try:
    OpenSearch("http://127.0.0.1:9").get("/")
    nocred = None
except OpenSearchAuthError as err:
    nocred = str(err)
check("with no AWS credentials the client says so (and how to fix it) instead of failing obscurely", nocred is not None and "no AWS credentials" in nocred and "aws sso login" in nocred, (nocred or "")[:60])
set_env(AWS_ACCESS_KEY_ID="AKIDTEST", AWS_SECRET_ACCESS_KEY=KEYS["AKIDTEST"])
saved = {k: sys.modules.get(k) for k in ("botocore", "botocore.session")}
sys.modules["botocore"] = None
sys.modules["botocore.session"] = None
try:
    OpenSearch("http://127.0.0.1:9").get("/")
    nolib = None
except OpenSearchAuthError as err:
    nolib = str(err)
for k, v in saved.items():
    sys.modules[k] = v
check("without botocore the client says to pip install boto3", nolib is not None and "pip install boto3" in nolib, (nolib or "")[:60])

print("\nSCRIPTS/AWS_CHECK.PY AGAINST THE STAND-IN FRONT DOOR")
def run_check(url, **env):
    full = {**os.environ, "OPENSEARCH_URL": url, "OPENSEARCH_AUTH": "sigv4", "OPENSEARCH_AWS_REGION": "us-east-1"}
    full.update(env)
    p = subprocess.run([sys.executable, os.path.join(ROOT, "scripts", "aws_check.py")], capture_output=True, text=True, env=full, timeout=60)
    return p.returncode, p.stdout + p.stderr
server, url, door = start_door()
code, out = run_check(url)
check("a healthy, protected domain: exit 0, the version, a node, the indexes of yours (not the dot-indexes), and the unsigned request refused",
      code == 0 and "opensearch 3.7.0" in out and "node-1" in out and "emails: 4950 documents" in out and ".kibana" not in out and "refused with HTTP 403, as it should be" in out, out.strip().split("\n")[-1][:70])
code, out = run_check(url, AWS_SECRET_ACCESS_KEY="the-wrong-secret")
check("a domain that refuses the signed request: exit 1 and an explanation of the usual causes", code == 1 and "REFUSED the signed request" in out and "es:ESHttp*" in out)
server.shutdown()
server, url, door = start_door(open_mode=True)
code, out = run_check(url)
check("an OPEN domain (it accepts the unsigned request): exit 1 and a loud warning", code == 1 and "WARNING: an UNSIGNED request was answered with HTTP 200" in out)
server.shutdown()
code, out = run_check("http://127.0.0.1:9")
check("no domain at the address: exit 2 and a clear message, no traceback", code == 2 and "Traceback" not in out and "cannot reach" in out)
print(f"\n{sum(RESULTS)} of {len(RESULTS)} checks passed")
sys.exit(0 if all(RESULTS) else 1)
