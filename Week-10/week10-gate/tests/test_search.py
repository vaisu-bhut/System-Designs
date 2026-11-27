"""test_search: the mail server with OpenSearch, against a fake domain that refuses unsigned requests.   python3 tests/test_search.py

The Lambda's REAL code runs, including its REAL request signing (botocore). The domain is a fake: this proves our code and our signing,
not what the real domain answers."""
import json, os, sys, urllib.request, urllib.error
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "handler")); sys.path.insert(0, os.path.join(HERE, "..", "scripts", "standin"))
import handler as H
from fake_search import make_fake_server
from fake_table import FakeTable

RESULTS = []
def check(name, ok, detail=""):
    RESULTS.append(bool(ok)); print(f"  [{'PASS' if ok else 'FAIL'}] {name}" + (f"  ({detail})" if detail else ""))

server, fake = make_fake_server()
URL = f"http://127.0.0.1:{server.server_address[1]}"
CREDS = {"AWS_REGION": "us-east-1", "AWS_ACCESS_KEY_ID": "AKIDEXAMPLEFAKE", "AWS_SECRET_ACCESS_KEY": "fake-secret", "AWS_SESSION_TOKEN": "fake-token"}
os.environ.update(CREDS); os.environ.update({"SEARCH_ENDPOINT": URL, "SEARCH_INDEX": "gate-emails"})

class Clock:
    def __init__(self): self.t = 1_700_000_000.0
    def time(self): self.t += 0.001; return self.t
H.time = Clock()

def fresh():
    fake.indices.clear(); fake.requests.clear(); fake.fail_next = 0
    H._client = None; H._table_override = FakeTable(page_size=25)
    return H._table_override

def call(method, resource, body=None, qs=None, claims=None):
    event = {"httpMethod": method, "resource": resource, "path": resource, "body": json.dumps(body) if body is not None else None, "queryStringParameters": qs}
    if claims is not None:
        event["requestContext"] = {"authorizer": {"claims": claims}}
    r = H.handler(event, None)
    return r["statusCode"], json.loads(r["body"])

def post(mailbox, subject, **extra):
    return call("POST", "/emails", {"mailbox": mailbox, "subject": subject, **extra})

print("THE FAKE DOMAIN IS IAM-ONLY, LIKE THE REAL ONE")
try:
    urllib.request.urlopen(urllib.request.Request(URL + "/gate-emails/_count")); status = 200
except urllib.error.HTTPError as e:
    status = e.code
check("an UNSIGNED request is refused with 403", status == 403)

print("\nINDEXING")
t = fresh()
status, body = post("user-002", "Lantern festival", message_id="m1@mail.example.test", body="see you there")
check("a message is stored in DynamoDB AND indexed: 201, indexed true", status == 201 and body["indexed"] is True and len(t.items) == 1)
check("the index was created with one shard, no replicas, and a keyword mailbox", (lambda m: m["settings"]["index"]["number_of_replicas"] == 0 and m["settings"]["index"]["number_of_shards"] == 1 and m["mappings"]["properties"]["mailbox"]["type"] == "keyword" and m["mappings"]["properties"]["subject"]["type"] == "text")(fake.indices["gate-emails"]["mapping"]))
check("the document id is mailbox:message_id, and the document has the fields we search and show", list(fake.indices["gate-emails"]["docs"]) == ["user-002:m1@mail.example.test"] and set(fake.indices["gate-emails"]["docs"]["user-002:m1@mail.example.test"]) == {"mailbox", "subject", "body", "received_at", "sent_by"})
check("EVERY request to the domain was signed (SigV4, service es, region us-east-1)", fake.requests and all(r["signed"] and r["scope"].endswith("/us-east-1/es/aws4_request") for r in fake.requests), f"{len(fake.requests)} requests")
for n in range(20):
    post("user-002", f"Report {n}")
check("the index is created ONCE however many messages follow (one PUT of the index in 21 posts)", sum(1 for r in fake.requests if r["method"] == "PUT" and r["path"] == "/gate-emails") == 1)
H._client = None
status, body = post("user-002", "after a restart")
check("a new Lambda container finds the index already there (a 400 'already exists' is fine) and indexes", status == 201 and body["indexed"] is True)
n_before = len(t.items)
post("user-002", "Lantern festival", message_id="m1@mail.example.test"); post("user-002", "Lantern festival", message_id="m1@mail.example.test")
check("posting the same message_id again REPLACES it: no copy in DynamoDB, no copy in the index (idempotent)", len(t.items) == n_before and len(fake.indices["gate-emails"]["docs"]) == len(t.items))
check("a message_id with characters we do not allow is refused with 400", post("m", "s", message_id="a b/c")[0] == 400)
status, body = post("user-003", "who sent this", claims=None) if False else call("POST", "/emails", {"mailbox": "user-003", "subject": "who sent this"}, claims={"client_id": "writer-1"})
check("the verified sender travels into the index", fake.indices["gate-emails"]["docs"][f"user-003:{body['id']}"]["sent_by"] == "writer-1")

print("\nSEARCHING")
t = fresh()
for n in range(60):
    post("user-002", f"Lantern festival {n}" if n % 3 == 0 else f"Other news {n}", message_id=f"m{n}@x")
post("user-002", "Lanterns for everybody", message_id="plural@x"); post("user-003", "Lantern for somebody else", message_id="other@x")
status, body = call("GET", "/search", qs={"mailbox": "user-002", "q": "lantern"})
check("OpenSearch answers: engine opensearch, and TOTAL is the true number of matches even though only 20 are returned", status == 200 and body["engine"] == "opensearch" and body["total"] == 20 and body["count"] == 20, f"total {body['total']}, count {body['count']}")
post("user-002", "Lantern extra one", message_id="extra@x")
status, body = call("GET", "/search", qs={"mailbox": "user-002", "q": "lantern"})
check("total keeps counting past 20 (21 now) while the list stays at 20", body["total"] == 21 and body["count"] == 20)
check("only the one mailbox is searched: nothing from user-003", all("somebody else" not in h["subject"] for h in body["hits"]) and call("GET", "/search", qs={"mailbox": "user-003", "q": "lantern"})[1]["total"] == 1)
check("matching is by WORD: 'lanterns' (plural) is a different word and is not found by 'lantern'", all("everybody" not in h["subject"] for h in body["hits"]))
status, body = call("GET", "/search", qs={"mailbox": "user-002", "q": "LANTERN festival"})
check("capitals do not matter, and several words rank messages with more of them first", body["total"] >= 21 and body["hits"][0]["subject"].lower().startswith("lantern festival"))
status, body = call("GET", "/search", qs={"mailbox": "user-002"})
check("with no words, the newest messages come first (by received_at)", body["total"] == 62 and body["count"] == 20 and body["hits"][0]["subject"] == "Lantern extra one")
check("no match is an empty answer, not an error", call("GET", "/search", qs={"mailbox": "user-002", "q": "zzz"})[1]["total"] == 0)
check("DynamoDB and the index agree: the same number of messages in each", len(t.items) == len(fake.indices["gate-emails"]["docs"]), f"{len(t.items)} each")
check("search hits carry id, subject, sender and score; the id has no mailbox prefix", set(body["hits"][0]) == {"id", "subject", "sent_by", "score"} and ":" not in body["hits"][0]["id"])
check("the answer names the caller", call("GET", "/search", qs={"mailbox": "user-002", "q": "news"}, claims={"client_id": "reader-1"})[1]["caller"] == "reader-1")

print("\nWHEN THE SEARCH ENGINE MISBEHAVES")
t = fresh(); post("m", "first")
fake.fail_next = 1
status, body = post("m", "during the outage")
check("an indexing failure does NOT lose the mail: 201, the message is in DynamoDB, indexed is false", status == 201 and body["indexed"] is False and any(i["subject"] == "during the outage" for i in t.items))
status, body = post("m", "after the outage")
check("the next message indexes normally again", body["indexed"] is True)
fake.fail_next = 1
status, body = call("GET", "/search", qs={"mailbox": "m", "q": "first"})
check("a search during an outage is an honest 502, not a silent empty answer", status == 502 and "did not answer" in body["error"])
check("and the next search works", call("GET", "/search", qs={"mailbox": "m", "q": "first"})[0] == 200)
t = fresh(); fake.fail_next = 1
status, body = post("m", "the index could not even be created")
check("if the index cannot be created the message is still kept, and the NEXT post tries again", status == 201 and body["indexed"] is False and post("m", "second try")[1]["indexed"] is True)
saved = {k: os.environ.pop(k) for k in ("AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY", "AWS_SESSION_TOKEN")}
os.environ.update({"AWS_EC2_METADATA_DISABLED": "true", "AWS_SHARED_CREDENTIALS_FILE": "/nonexistent", "AWS_CONFIG_FILE": "/nonexistent"})
t = fresh(); status, body = post("m", "no credentials")
check("with no AWS credentials to sign with, the mail is kept and indexing fails cleanly", status == 201 and body["indexed"] is False and len(t.items) == 1 and not fake.requests)
os.environ.update(saved)

print("\nWITHOUT OPENSEARCH NOTHING CHANGES")
del os.environ["SEARCH_ENDPOINT"]; t = fresh()
status, body = post("m", "plain")
check("no SEARCH_ENDPOINT: no indexed field, no request to any domain", status == 201 and "indexed" not in body and not fake.requests)
status, body = call("GET", "/search", qs={"mailbox": "m", "q": "plain"})
check("and search is the DynamoDB query, saying so", status == 200 and body["engine"] == "dynamodb" and body["count"] == 1)
server.shutdown()
print(f"\n{sum(RESULTS)} of {len(RESULTS)} checks passed")
raise SystemExit(0 if all(RESULTS) else 1)
