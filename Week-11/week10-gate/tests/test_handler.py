"""test_handler: the mail server's Lambda, against a fake DynamoDB table.   python3 tests/test_handler.py"""
import json, os, sys
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "handler"))
import handler as H
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "scripts", "standin"))
from fake_table import FakeTable

RESULTS = []
def check(name, ok, detail=""):
    RESULTS.append(bool(ok)); print(f"  [{'PASS' if ok else 'FAIL'}] {name}" + (f"  ({detail})" if detail else ""))

class Clock:
    """A clock that moves forward exactly one millisecond per reading, so that message ids are strictly ordered in these tests."""
    def __init__(self):
        self.t = 1_700_000_000.0
    def time(self):
        self.t += 0.001
        return self.t
H.time = Clock()

def call(method, resource, body=None, qs=None, claims=None):
    event = {"httpMethod": method, "resource": resource, "path": resource, "body": json.dumps(body) if body is not None else None, "queryStringParameters": qs}
    if claims is not None:
        event["requestContext"] = {"authorizer": {"claims": claims}}
    r = H.handler(event, None)
    return r["statusCode"], json.loads(r["body"])

def fresh(page_size=5):
    H._table_override = FakeTable(page_size)
    return H._table_override

print("SENDING")
t = fresh()
status, body = call("POST", "/emails", {"mailbox": "user-002", "subject": "Quarterly Report", "body": "numbers"})
check("a valid message is stored and answered with 201 and its id", status == 201 and body["mailbox"] == "user-002" and len(t.items) == 1 and t.items[0]["id"] == body["id"])
check("with the gate off the server says nobody asked who the sender was", body["sent_by"] == "nobody-asked" and t.items[0]["sent_by"] == "nobody-asked")
status, body = call("POST", "/emails", {"mailbox": "user-002", "subject": "from the bot"}, claims={"client_id": "abc123", "scope": "mail/write"})
check("with the gate on, the verified client_id of the token is recorded as the sender", status == 201 and body["sent_by"] == "abc123" and t.items[-1]["sent_by"] == "abc123")
check("the subject is stored in lowercase too, for searching", t.items[0]["subject_lc"] == "quarterly report")
fresh(); call("POST", "/emails", {"mailbox": "m", "subject": "s", "body": "x" * 5000})
check("a long body is cut at 2,000 characters", len(H._table().items[0]["body"]) == 2000)
for label, payload in (("a mailbox with capitals and a slash", {"mailbox": "User/2", "subject": "x"}), ("no mailbox", {"subject": "x"}), ("a mailbox of 41 characters", {"mailbox": "a" * 41, "subject": "x"})):
    t = fresh(); status, body = call("POST", "/emails", payload)
    check(f"refused with 400 and nothing stored: {label}", status == 400 and not t.items and "error" in body)
t = fresh(); status, body = call("POST", "/emails", {"mailbox": "m", "subject": "   ", "body": "no subject at all"})
check("an EMPTY subject is not a reason to refuse mail (the Week 8 rule): 201, stored as it is", status == 201 and t.items[0]["subject"] == "" and t.items[0]["body"] == "no subject at all")
t = fresh(); status, body = call("POST", "/emails", {"mailbox": "m", "subject": "s" * 1500})
check("a very long subject is cut at 1,000 characters, not refused", status == 201 and len(t.items[0]["subject"]) == 1000)
t = fresh(); status, body = call("POST", "/emails", {"mailbox": "m"})
check("a message with no subject field at all is delivered with an empty one", status == 201 and t.items[0]["subject"] == "")
status, body = H.handler({"httpMethod": "POST", "resource": "/emails", "body": "not json{", "queryStringParameters": None}, None)["statusCode"], None
check("a body that is not JSON is refused with 400", status == 400)
t = fresh(); [call("POST", "/emails", {"mailbox": "m", "subject": f"s{i}"}) for i in range(3)]
check("ids sort by time (to the millisecond), so the newest message has the largest id", [i["id"] for i in t.items] == sorted(i["id"] for i in t.items))
H.time = type("Frozen", (), {"time": staticmethod(lambda: 1_700_000_000.0)})
t = fresh(); [call("POST", "/emails", {"mailbox": "m", "subject": f"s{i}"}) for i in range(50)]
ids = [i["id"] for i in t.items]
check("two messages in the SAME millisecond share a time prefix but never an id (their order is arbitrary: ids are time-ordered only to the millisecond)", len(set(ids)) == 50 and len({i.split("-")[0] for i in ids}) == 1)
H.time = Clock()

print("\nSEARCHING")
t = fresh(page_size=5)
for n in range(50):
    call("POST", "/emails", {"mailbox": "user-002", "subject": ("Lantern festival %d" % n) if n % 5 == 0 else ("Other news %d" % n)})
call("POST", "/emails", {"mailbox": "user-003", "subject": "Lantern for somebody else"})
status, body = call("GET", "/search", qs={"mailbox": "user-002", "q": "lantern"})
check("search finds every matching message although matches are spread over many pages (10 of 50, pages of 5)", status == 200 and body["count"] == 10, f"found {body['count']}, {t.queries} queries")
check("it asked for more than one page: a filter is applied AFTER a page is read, so one query would have missed matches", t.queries > 1)
check("only the one mailbox is searched: nothing from user-003", all("somebody else" not in h["subject"] for h in body["hits"]))
status, body = call("GET", "/search", qs={"mailbox": "user-002", "q": "LANTERN"})
check("the search ignores capitals", body["count"] == 10)
check("the newest match comes first", body["hits"][0]["subject"] == "Lantern festival 45" and body["hits"][-1]["subject"] == "Lantern festival 0")
status, body = call("GET", "/search", qs={"mailbox": "user-002"})
check("with no q, the newest messages are listed, at most 20", status == 200 and body["count"] == 20 and len(body["hits"]) == 20)
status, body = call("GET", "/search", qs={"mailbox": "user-002", "q": "no-such-word"})
check("no match is an empty answer, not an error", status == 200 and body["count"] == 0 and body["hits"] == [])
status, body = call("GET", "/search", qs={"mailbox": "user-002", "q": "news"}, claims={"client_id": "reader-1"})
check("the answer says who asked, when the gate is on", body["caller"] == "reader-1")
status, body = call("GET", "/search", qs={"mailbox": "user-002", "q": "news"})
check("and null when it is off", body["caller"] is None)
check("a missing or malformed mailbox is refused with 400", call("GET", "/search", qs=None)[0] == 400 and call("GET", "/search", qs={"mailbox": "A B"})[0] == 400)

print("\nTHE TABLE IS CREATED ONCE PER CONTAINER, NOT ONCE PER REQUEST")
import unittest.mock as mock
H._table_override, H._table_cache = None, None
os.environ["TABLE_NAME"] = "t"
with mock.patch("boto3.resource") as resource:
    resource.return_value.Table.return_value.query.return_value = {"Items": []}
    for _ in range(5):
        call("GET", "/search", qs={"mailbox": "m"})
check("five requests create ONE boto3 resource (it was one per request: seconds of CPU at 128 MB)", resource.call_count == 1, f"{resource.call_count} created")
H._table_override, H._table_cache = FakeTable(page_size=5), None

print("\nROUTING")
check("an unknown route is 404", call("GET", "/inbox")[0] == 404 and call("POST", "/search")[0] == 404 and call("GET", "/emails")[0] == 404)
print(f"\n{sum(RESULTS)} of {len(RESULTS)} checks passed")
raise SystemExit(0 if all(RESULTS) else 1)
