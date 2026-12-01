"""
Tests scripts/health_check.py, the read-only look at the DEPLOYED system, with stand-ins for every AWS service it asks (CloudFormation, Lambda, SQS,
CloudWatch, DynamoDB, OpenSearch Service), a stand-in mail API and the stand-in search domain.

    python3 tests/test_health_check.py
The system is made to fail in about twenty different ways, and each failure must show on the right line with the right severity. It also proves the
script only DESCRIBES, GETS and LISTS (it changes nothing) unless --probe is given. This does not test AWS: the real run is the test of that.
"""
import contextlib, io, json, os, re, sys, threading, urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
HERE = os.path.dirname(os.path.abspath(__file__))
for _name in ("EMAIL_API", "EMAIL_TARGET", "OPENSEARCH_URL", "OPENSEARCH_INDEX", "OPENSEARCH_REGION", "MAIL_TABLE", "AWS_PROFILE", "AWS_DEFAULT_PROFILE"):
    os.environ.pop(_name, None)                  # the tests must not see (or touch) the real stack the person running them has set up in their shell
os.environ.update({"AWS_REGION": "us-east-1", "AWS_ACCESS_KEY_ID": "AKIDEXAMPLEFAKE", "AWS_SECRET_ACCESS_KEY": "fake-secret", "AWS_SESSION_TOKEN": "fake-token"})
sys.path.insert(0, os.path.join(HERE, "..", "scripts")); sys.path.insert(0, os.path.join(HERE, "..", "lambdas", "indexer")); sys.path.insert(0, HERE)
import health_check
from search_client import SearchClient as RealSearchClient
from fake_search import make_fake_server
RESULTS = []
def check(name, ok, detail=""):
    RESULTS.append(bool(ok)); print(f"  [{'PASS' if ok else 'FAIL'}] {name}" + (f"  ({detail})" if detail else ""))

DOMAIN = "https://search-week9-search-icigcvmmkvc7kjqxiwbxttdc2m.us-east-1.es.amazonaws.com"
search_server, fake_search = make_fake_server()
SEARCH_URL = f"http://127.0.0.1:{search_server.server_address[1]}"
health_check.SearchClient = lambda endpoint, index, region=None: RealSearchClient(SEARCH_URL, index, region=region)          # the real client, pointed at the stand-in

class Api:
    """The mail API: /health, /stats, search on both engines, and the probe's POST /emails, inbox and search."""
    def __init__(self): self.reset()
    def reset(self):
        self.methods, self.messages, self.health, self.delivered, self.opensearch, self.dynamodb, self.invoice_total = [], {}, 200, 4877, 200, 200, 49
    def handle(self, method, path, query, body):
        self.methods.append(method)
        params = dict(urllib.parse.parse_qsl(query))
        if path == "/prod/health": return self.health, {"status": "ok"} if self.health == 200 else {"message": "boom"}
        if path == "/prod/stats":
            late = min(66, self.delivered)
            return 200, {"totals": {"inbox": self.delivered - late, "late": late, "duplicates_collapsed": 48 if self.delivered else 0, "quarantined": 73 if self.delivered else 0}, "mailboxes": {f"u{i}": {} for i in range(50 if self.delivered else 0)}}
        if method == "POST" and path == "/prod/emails":
            self.messages[body["message_id"]] = body["subject"]; return 202, {"status": "accepted"}
        if path == "/prod/mailboxes/smoke/inbox": return 200, {"messages": [{"message_id": i} for i in self.messages]}
        if path == "/prod/search":
            word = params["q"]
            hits = [{"message_id": i} for i, s in self.messages.items() if word in re.findall(r"[a-z0-9]+", s.lower())]
            if word != "invoice" or hits:
                return (200, {"count": len(hits), "total": len(hits), "engine": "opensearch", "messages": hits}) if params.get("engine") == "opensearch" else (200, {"count": len(hits), "messages": hits})
            if params.get("engine") == "opensearch":
                return (200, {"count": self.invoice_total, "total": self.invoice_total, "engine": "opensearch", "messages": []}) if self.opensearch == 200 else (self.opensearch, {"error": "the search engine did not answer"})
            return (200, {"count": self.invoice_total, "messages": []}) if self.dynamodb == 200 else (self.dynamodb, {"error": "boom"})
        return 404, {}
api = Api()
class H(BaseHTTPRequestHandler):
    def _go(self, method):
        url = urllib.parse.urlparse(self.path); raw = self.rfile.read(int(self.headers.get("Content-Length") or 0))
        status, answer = api.handle(method, url.path, url.query, json.loads(raw) if raw else None)
        data = json.dumps(answer).encode(); self.send_response(status); self.send_header("Content-Type", "application/json"); self.send_header("Content-Length", str(len(data))); self.end_headers(); self.wfile.write(data)
    do_GET = lambda self: self._go("GET")
    do_POST = lambda self: self._go("POST")
    def log_message(self, *a): pass
api_server = ThreadingHTTPServer(("127.0.0.1", 0), H); threading.Thread(target=api_server.serve_forever, daemon=True).start()
BASE = f"http://127.0.0.1:{api_server.server_address[1]}/prod/"

class World:
    """What AWS would say. Every answer is the shape boto3 returns, trimmed to the keys the script reads."""
    def __init__(self, search=True):
        self.calls, self.search = [], search
        self.status, self.missing = "UPDATE_COMPLETE", False
        self.functions = {n: {"State": "Active", "LastUpdateStatus": "Successful"} for n in ("week8-event-producer", "week8-window-aggregator", "week8-late-data-handler", "week8-reader", "week8-indexer")}
        self.functions["week8-indexer"]["Environment"] = {"Variables": {"OPENSEARCH_URL": DOMAIN, "OPENSEARCH_INDEX": "week8-mail"}}
        self.mappings = {n: [{"State": "Enabled", "LastProcessingResult": "OK"}] for n in ("week8-window-aggregator", "week8-late-data-handler", "week8-indexer")}
        self.queues = {u: (0, 0) for u in ("late", "late-dlq", "stream-failures", "index-failures")}
        self.alarms, self.stream, self.processing = [], {"StreamEnabled": True, "StreamViewType": "NEW_IMAGE"}, False
    def outputs(self):
        o = {"ApiEndpoint": BASE, "MailTableName": "week8-mail", "LateQueueUrl": "late", "LateDlqUrl": "late-dlq", "StreamFailuresQueueUrl": "stream-failures"}
        if self.search: o.update({"SearchEndpoint": DOMAIN, "SearchIndex": "week8-mail", "IndexFailuresQueueUrl": "index-failures"})
        return o
    def answer(self, service, method, kw):
        self.calls.append((service, method))
        if service == "cloudformation":
            if self.missing: raise RuntimeError("An error occurred (ValidationError) when calling the DescribeStacks operation: Stack with id Week8StreamStack does not exist")
            return {"Stacks": [{"StackStatus": self.status, "Outputs": [{"OutputKey": k, "OutputValue": v} for k, v in self.outputs().items()]}]}
        if service == "lambda" and method == "get_function_configuration": return self.functions[kw["FunctionName"]]
        if service == "lambda": return {"EventSourceMappings": self.mappings.get(kw["FunctionName"], [])}
        if service == "sqs":
            visible, flight = self.queues[kw["QueueUrl"]]; return {"Attributes": {"ApproximateNumberOfMessages": str(visible), "ApproximateNumberOfMessagesNotVisible": str(flight)}}
        if service == "cloudwatch": return {"MetricAlarms": [{"AlarmName": n, "AlarmDescription": "d"} for n in self.alarms]}
        if service == "dynamodb": return {"Table": {"TableStatus": "ACTIVE", "StreamSpecification": self.stream}}
        if service == "opensearch": return {"DomainStatus": {"Processing": self.processing, "Endpoint": DOMAIN[8:]}}
        raise AssertionError((service, method))
class Stub:
    def __init__(self, service, world): self.service, self.world = service, world
    def __getattr__(self, method): return lambda **kw: self.world.answer(self.service, method, kw)

def index_with(count):
    fake_search.indices.clear()
    if count is not None: fake_search.indices["week8-mail"] = {"mapping": {"mappings": {}, "settings": {"index": {}}}, "docs": {f"d{i}": {} for i in range(count)}}

def run(world=None, *argv, index=4877, **api_state):
    """One health check against a world; api_state sets the mail API's behavior (health=500, opensearch=503, dynamodb=500 ...)."""
    world = world or World(); api.reset(); index_with(index); fake_search.requests.clear(); health_check.STATUSES.clear()
    for name, value in api_state.items(): setattr(api, name, value)
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        code = health_check.main(["--stack", "Week8StreamStack", *argv], client_factory=lambda service, region=None: Stub(service, world))
    return code, out.getvalue(), world
def line(text, pattern): return next((l for l in text.splitlines() if re.search(pattern, l)), "")
def has(text, status, pattern): return re.search(rf"\[ {status} \] .*{pattern}", text) is not None

print("A HEALTHY SYSTEM")
code, text, world = run(World(search=False), index=None)
check("with no search index in the stack, only the baseline is checked, says so, and is READY (exit 0)", code == 0 and "the search index is OFF" in text and "READY" in text and "NOT READY" not in text and "index failures" not in text and "domain" not in text, f"{text.count('[ PASS ]')} PASS")
code, text, world = run()
check("a healthy system WITH the search index: every check passes and the verdict is READY (exit 0)", code == 0 and "0 WARN, 0 FAIL: READY" in text, line(text, "PASS,"))
check("it checks the domain, the table's stream, the Indexer's settings and event source, the index against the table, a search on each engine, and the index-failure queue",
      all(has(text, "PASS", p) for p in ("the domain week9-search is up", "writes NEW images to a stream", "same domain and index as the stack", "DynamoDB-stream event source of week8-indexer is Enabled",
                                         "the index holds 4,877 documents: exactly the 4,877", "on OpenSearch works: 49", "on DynamoDB works: 49", "the index-failures queue is empty")))
check("it reports what the system holds: delivered, mailboxes, duplicates, quarantined", "4,877 delivered messages in 50 mailboxes" in text and "48 duplicates collapsed" in text and "73 quarantined" in text)

print("\nIT ONLY LOOKS")
check("every AWS call it made was a describe, get or list: nothing was changed", all(m.startswith(("describe_", "get_", "list_")) for _, m in world.calls), f"{len(world.calls)} calls")
check("every HTTP request to the API was a GET (the domain's count is a GET too)", set(api.methods) == {"GET"} and all(r["method"] == "GET" for r in fake_search.requests), str(set(api.methods)))

print("\nTHE BASELINE FAILS")
w = World(); w.status = "UPDATE_ROLLBACK_COMPLETE"; code, text, _ = run(w)
check("a rolled-back stack: FAIL, NOT READY, exit 1", code == 1 and has(text, "FAIL", "is UPDATE_ROLLBACK_COMPLETE") and "NOT READY" in text)
w = World(); w.status = "UPDATE_IN_PROGRESS"; code, text, _ = run(w)
check("a deploy still running: WARN telling you to run it again, and no FAIL", code == 0 and has(text, "WARN", "deploy is still running"))
w = World(); w.missing = True; code, text, _ = run(w)
check("a stack that does not exist: one clear FAIL, NOT READY, no traceback", code == 1 and has(text, "FAIL", "cannot be described") and "NOT READY: the stack could not be described" in text and "Traceback" not in text)
code, text, _ = run(World(), health=500)
check("an API whose /health answers 500: FAIL", code == 1 and has(text, "FAIL", "does not answer GET /health"))
w = World(); w.functions["week8-reader"] = {"State": "Failed", "LastUpdateStatus": "Failed", "LastUpdateStatusReason": "the function could not be updated"}; code, text, _ = run(w)
check("a Lambda that is Failed: FAIL with the reason", code == 1 and has(text, "FAIL", "the Lambda week8-reader is Failed") and "could not be updated" in text)
w = World(); w.queues["late-dlq"] = (3, 0); code, text, _ = run(w)
check("messages in the dead-letter queue: FAIL (exit 1)", code == 1 and has(text, "FAIL", "late-events dead-letter queue holds 3"))
w = World(); w.queues["late"] = (12, 4); code, text, _ = run(w)
check("messages in the late-events queue are only a WARN (it drains after a replay): exit 0", code == 0 and has(text, "WARN", "late-events queue holds 16") and "0 FAIL" in text)
w = World(); w.alarms = ["Week8-Aggregator-Errors"]; code, text, _ = run(w)
check("an Errors alarm in ALARM: FAIL", code == 1 and has(text, "FAIL", "alarm Week8-Aggregator-Errors"))
w = World(); w.alarms = ["Week8-LateEvents", "Week8-IteratorAge"]; code, text, _ = run(w)
check("a lag alarm (late events, iterator age) in ALARM: WARN only", code == 0 and has(text, "WARN", "alarm Week8-LateEvents") and has(text, "WARN", "alarm Week8-IteratorAge"))
w = World(); w.mappings["week8-window-aggregator"] = [{"State": "Disabled"}]; code, text, _ = run(w)
check("a Kinesis event source that is Disabled: FAIL", code == 1 and has(text, "FAIL", "Kinesis event source of week8-window-aggregator is Disabled"))

print("\nTHE SEARCH PART FAILS")
w = World(); w.stream = {}; code, text, _ = run(w)
check("the mail table's stream is not enabled: FAIL", code == 1 and has(text, "FAIL", "stream is not enabled with NEW_IMAGE"))
w = World(); w.mappings["week8-indexer"] = [{"State": "Enabled", "LastProcessingResult": "PROBLEM: Function call failed"}]; code, text, _ = run(w)
check("an Indexer event source that is Enabled but whose last result is a PROBLEM: FAIL with the text", code == 1 and has(text, "FAIL", "last result is a problem") and "Function call failed" in text)
w = World(); w.mappings["week8-indexer"] = [{"State": "Enabled", "LastProcessingResult": "No records processed"}]; code, text, _ = run(w)
check("'No records processed' is fine (nothing has been written since)", code == 0 and has(text, "PASS", "DynamoDB-stream event source of week8-indexer is Enabled, last result: No records processed"))
w = World(); w.mappings["week8-indexer"] = [{"State": "Creating"}]; code, text, _ = run(w)
check("an Indexer event source still Creating: WARN, not FAIL", code == 0 and has(text, "WARN", "event source of week8-indexer is Creating"))
w = World(); w.functions["week8-indexer"]["Environment"]["Variables"]["OPENSEARCH_URL"] = "https://elsewhere"; code, text, _ = run(w)
check("an Indexer pointed at a different domain than the stack's output: FAIL", code == 1 and has(text, "FAIL", "Indexer's OPENSEARCH_URL or OPENSEARCH_INDEX differs"))
w = World(); w.processing = True; code, text, _ = run(w)
check("a domain processing a configuration change: WARN", code == 0 and has(text, "WARN", "domain week9-search is processing"))
w = World(); w.queues["index-failures"] = (2, 0); code, text, _ = run(w)
check("messages in the index-failures queue: FAIL that points at scripts/reindex.py", code == 1 and has(text, "FAIL", "index-failures queue holds 2") and "scripts/reindex.py" in text)
w = World(); w.alarms = ["Week8-Index-Failures"]; code, text, _ = run(w)
check("the Index-Failures alarm in ALARM: FAIL", code == 1 and has(text, "FAIL", "alarm Week8-Index-Failures"))

print("\nTHE INDEX AGAINST THE TABLE")
code, text, _ = run(World(), index=None)
check("an index that does not exist yet: WARN that says where it comes from, exit 0", code == 0 and has(text, "WARN", "index week8-mail does not exist yet") and "scripts/reindex.py" in text)
code, text, _ = run(World(), index=4000)
check("an index behind the table: WARN with the gap and the remedy", code == 0 and has(text, "WARN", "index holds 4,000 documents and the table 4,877: 877 behind") and "scripts/reindex.py" in text)
code, text, _ = run(World(), index=5000)
check("an index with MORE documents than the table: FAIL (it holds what the table does not)", code == 1 and has(text, "FAIL", "index holds 5,000 documents but the table only 4,877"))
code, text, _ = run(World(), index=0)
check("an empty index: WARN on the count and WARN that the search finds nothing", code == 0 and has(text, "WARN", "index holds 0 documents") and "0 FAIL" in text)

print("\nA VIRGIN SYSTEM (just deployed from nothing: an empty table, and no index until the first write)")
code, text, _ = run(World(), index=None, delivered=0, invoice_total=0)
check("an empty table and no index: READY (exit 0), with WARN lines that say the index does not exist yet, and no traceback",
      code == 0 and "Traceback" not in text and has(text, "INFO", "holds 0 delivered messages in 0 mailboxes") and has(text, "WARN", "index week8-mail does not exist yet") and "0 FAIL: READY" in text, line(text, "PASS,"))
check("a search through the Reader on a virgin system works (an empty answer, not an error) and says the index has nothing", has(text, "WARN", "on OpenSearch works: 0 match") and has(text, "PASS", "on DynamoDB works: 0 match"))
code, text, _ = run(World(), index=0, delivered=0, invoice_total=0)
check("an index that exists but is empty, next to an empty table: the counts agree (PASS: exactly the 0 delivered)", code == 0 and has(text, "PASS", "the index holds 0 documents: exactly the 0 delivered messages"))
code, text, _ = run(World(), index=4877, delivered=0, invoice_total=0)
check("a STALE index next to an empty table (a destroy and a fresh deploy left the old index behind): FAIL that says so and gives the exact command that fixes it",
      code == 1 and has(text, "FAIL", "index week8-mail holds 4,877 documents but the table is EMPTY: a STALE index") and "python3 scripts/delete_index.py week8-mail --yes" in text)
code, text, _ = run(World(), index=4877)
check("after the replay (the table and the index both at 4,877) the same system is READY with NO warning at all", code == 0 and "0 WARN, 0 FAIL: READY" in text)

print("\nTHE REAL SEARCH PATH")
code, text, _ = run(World(), opensearch=503)
check("the Reader answering 503 on engine=opensearch: FAIL, with a pointer to the Reader's log", code == 1 and has(text, "FAIL", "engine=opensearch does not work") and "week8-reader log" in text)
code, text, _ = run(World(), dynamodb=500)
check("the Reader failing on engine=dynamodb: FAIL", code == 1 and has(text, "FAIL", "engine=dynamodb does not work"))

print("\nTHE PROBE (the only part that writes)")
code, text, _ = run(World(), "--probe")
check("--probe sends exactly ONE email (the only POST) and reports it readable and searchable", code == 0 and api.methods.count("POST") == 1 and has(text, "PASS", "probe email was readable in the inbox") and has(text, "PASS", "searchable on OpenSearch"))
code, text, _ = run(World())
check("without --probe there is no POST at all", "POST" not in api.methods)
code, text, _ = run(World(), "--api", "http://127.0.0.1:9/prod/")
check("an API that cannot be reached: the checks that need it FAIL, with no traceback", code == 1 and "Traceback" not in text and has(text, "FAIL", "does not answer GET /health"))

api_server.shutdown(); search_server.shutdown()
print(f"\n{sum(RESULTS)} of {len(RESULTS)} checks passed")
raise SystemExit(0 if all(RESULTS) else 1)
