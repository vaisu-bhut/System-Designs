"""
Tests the indexer (lambdas/indexer/) against a FAKE search domain: the transform, the handler, its three kinds of failure, and the claim the whole
slice exists for: the LIVE path (DynamoDB stream records -> the handler) and the BATCH path (table items -> the same transform) build the same index.

    ENGINE_A=/path/to/engine_a.py python3 tests/test_indexer.py
The fake proves OUR code works; it proves nothing about the real domain (the real run is a separate step).
"""
import csv; csv.field_size_limit(2**31 - 1)
import importlib.util, json, logging, os, subprocess, sys, tempfile
from datetime import datetime, timezone
from decimal import Decimal

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.join(HERE, "..")
ENGINE_A = os.environ.get("ENGINE_A", os.path.join(ROOT, "..", "email_lab", "engine_a.py"))
RESULTS = []
def check(name, ok, detail=""):
    RESULTS.append(bool(ok)); print(f"  [{'PASS' if ok else 'FAIL'}] {name}" + (f"  ({detail})" if detail else ""))

for _name in ("EMAIL_API", "EMAIL_TARGET", "OPENSEARCH_URL", "OPENSEARCH_INDEX", "OPENSEARCH_REGION", "MAIL_TABLE", "AWS_PROFILE", "AWS_DEFAULT_PROFILE"):
    os.environ.pop(_name, None)                  # the tests must not see (or touch) the real stack the person running them has set up in their shell
os.environ.update({"AWS_REGION": "us-east-1", "AWS_DEFAULT_REGION": "us-east-1", "AWS_ACCESS_KEY_ID": "AKIDEXAMPLEFAKE", "AWS_SECRET_ACCESS_KEY": "fake-secret",
                   "AWS_SESSION_TOKEN": "fake-token", "OPENSEARCH_INDEX": "week8-mail", "LOG_LEVEL": "INFO",
                   "MAIL_TABLE": "t", "WATERMARK_TABLE": "w", "LATE_QUEUE_URL": "q", "WINDOW_SIZE_SECONDS": "86400", "GRACE_PERIOD_SECONDS": "3600"})
sys.path.insert(0, os.path.join(ROOT, "lambdas", "indexer")); sys.path.insert(0, HERE)
from fake_search import make_fake_server
server, fake = make_fake_server()
os.environ["OPENSEARCH_URL"] = f"http://127.0.0.1:{server.server_address[1]}"
from boto3.dynamodb.types import TypeSerializer
import mail_doc, search_client
import handler as indexer

def load(folder):
    spec = importlib.util.spec_from_file_location(f"{folder}_handler", os.path.join(ROOT, "lambdas", folder, "handler.py"))
    module = importlib.util.module_from_spec(spec); spec.loader.exec_module(module); return module
delivery = load("window_aggregator")             # its own build_item makes the test items: if the table's shape ever changes, this test notices

class LogCapture(logging.Handler):
    def __init__(self): super().__init__(); self.lines = []
    def emit(self, record): self.lines.append((record.levelname, record.getMessage()))
capture = LogCapture(); logging.getLogger().addHandler(capture)

serializer = TypeSerializer()
def typed(d): return {k: serializer.serialize(v) for k, v in d.items()}
def rec(name, item, seq):
    r = {"eventName": name, "dynamodb": {"Keys": typed({"mailbox": item["mailbox"], "sk": item["sk"]}), "SequenceNumber": seq}}
    if name != "REMOVE": r["dynamodb"]["NewImage"] = typed(item)
    return r
def mail(mailbox="user-002", mid="m1@x", subject="invoice report", body="hello", folder="inbox", day=10, lateness=None, from_="a@x"):
    when = datetime(2026, 11, day, 12, 0, 0, tzinfo=timezone.utc)
    item = delivery.build_item({"mailbox": mailbox, "message_id": mid, "from": from_, "subject": subject, "body": body, "received_at": when.isoformat(), "_event_dt": when},
                               folder, when.replace(hour=0))
    if lateness is not None: item["lateness_seconds"] = Decimal(str(lateness))
    return item
def stats_item(mailbox="user-002"): return {"mailbox": mailbox, "sk": "#stats", "duplicates": Decimal("3")}
def run(records): return indexer.lambda_handler({"Records": records}, None)
def reset():
    fake.indices.clear(); fake.requests.clear(); fake.item_failures.clear(); fake.fail_next = 0; capture.lines.clear(); indexer._client = None
INDEX = "week8-mail"

print("THE TRANSFORM (mail item -> document)")
item = mail(body="x" * 3000, subject="Invoice Report")
doc = mail_doc.mail_to_doc(item)
check("a delivered item becomes a document with only mapped fields, all JSON-safe", set(doc) <= set(search_client.MAPPING["mappings"]["properties"]) and json.dumps(doc), sorted(doc)[:4])
check("the document id is the item's own key: mailbox|sk", mail_doc.doc_id(item) == f'user-002|{item["sk"]}')
check("the body is cut at 2,000 characters and body_chars keeps the true length 3,000", len(doc["body"]) == 2000 and doc["body_chars"] == 3000)
check("the subject is kept as written (the index lowercases words, the document does not)", doc["subject"] == "Invoice Report")
check("folders: a set becomes a sorted list", mail_doc.mail_to_doc(mail(subject="meeting invoice"))["folders"] == ["invoice", "meeting"])
check("no rule folder: an empty list, never missing", mail_doc.mail_to_doc(mail(subject="lunch"))["folders"] == [])
late = mail_doc.mail_to_doc(mail(folder="late", lateness=54623))
check("a late item keeps lateness_seconds, as a plain number", late["lateness_seconds"] == 54623.0 and isinstance(late["lateness_seconds"], float) and late["folder"] == "late")
check("an on-time item has no lateness_seconds", "lateness_seconds" not in doc)
check("a '#stats' item is not mail", not mail_doc.is_mail_item(stats_item()) and mail_doc.is_mail_item(item))
try:
    mail_doc.mail_to_doc({"mailbox": "u", "sk": "s"}); ok = False
except mail_doc.BadItem as e:
    ok = "message_id" in str(e)
check("an item without a required field is a BadItem that names the field", ok)
check("an empty subject is accepted (the Week 8 rule says deliver)", mail_doc.mail_to_doc(mail(subject=""))["subject"] == "")
check("the same item gives the same document twice (no clock, nothing random)", mail_doc.mail_to_doc(item) == mail_doc.mail_to_doc(item))

print("\nTHE HANDLER")
reset()
batch = [rec("INSERT", mail(mid=f"m{i}@x"), f"seq-{i}") for i in range(3)]
answer = run(batch)
check("three INSERT records: three documents, no failures reported", answer == {"batchItemFailures": []} and len(fake.indices[INDEX]["docs"]) == 3)
check("the index was created with the strict mapping, once", fake.indices[INDEX]["mapping"] == search_client.MAPPING and sum(1 for r in fake.requests if r["method"] == "PUT") == 1)
check("every request to the domain was SIGNED, and the bulk was sent as NDJSON", all(r["signed"] for r in fake.requests) and any(r["content_type"] == "application/x-ndjson" for r in fake.requests))
before = json.dumps(fake.indices[INDEX]["docs"], sort_keys=True)
run(batch)
check("the same batch again changes nothing (idempotent)", json.dumps(fake.indices[INDEX]["docs"], sort_keys=True) == before and len(fake.indices[INDEX]["docs"]) == 3)
check("a second batch in the same container does not create the index again", sum(1 for r in fake.requests if r["method"] == "PUT") == 1)
run([rec("MODIFY", mail(mid="m0@x", subject="changed subject"), "seq-9")])
check("a MODIFY replaces the document", fake.indices[INDEX]["docs"][mail_doc.doc_id(mail(mid="m0@x"))]["subject"] == "changed subject")
gone = mail(mid="m1@x")
run([rec("REMOVE", gone, "seq-10")])
check("a REMOVE deletes the document", mail_doc.doc_id(gone) not in fake.indices[INDEX]["docs"] and len(fake.indices[INDEX]["docs"]) == 2)
capture.lines.clear()
answer = run([rec("REMOVE", gone, "seq-11")])
last_summary = [m for l, m in capture.lines if "indexer_batch" in m][-1]
check("a REMOVE of a document that is not there is a success: nothing to retry, no error in the log, counted as deleted",
      answer == {"batchItemFailures": []} and not any(l == "ERROR" for l, _ in capture.lines) and "deleted=1" in last_summary and "rejected=0" in last_summary, last_summary[-60:])
before_requests = len(fake.requests)
capture.lines.clear()
answer = run([rec("MODIFY", stats_item(), "seq-12"), rec("INSERT", stats_item("user-005"), "seq-13")])
last_summary = [m for l, m in capture.lines if "indexer_batch" in m][-1]
check("stats items are ignored QUIETLY (they change on every duplicate): no request to the domain, no error in the log, ignored=2",
      answer == {"batchItemFailures": []} and len(fake.requests) == before_requests and not any(l == "ERROR" for l, _ in capture.lines)
      and "ignored=2" in last_summary and not any("#stats" in k for k in fake.indices[INDEX]["docs"]), last_summary[-60:])
again = mail(mid="m7@x")
run([rec("INSERT", again, "seq-14"), rec("REMOVE", again, "seq-15")])
check("an INSERT and a REMOVE of one id in one batch end as deleted (order is kept)", mail_doc.doc_id(again) not in fake.indices[INDEX]["docs"])

print("\nTHE THREE KINDS OF FAILURE")
reset()
items = [mail(mid=f"f{i}@x") for i in range(4)]
fake.item_failures[mail_doc.doc_id(items[2])] = (429, "es_rejected_execution_exception")
answer = run([rec("INSERT", it, f"seq-{i}") for i, it in enumerate(items)])
docs = fake.indices[INDEX]["docs"]
check("one item refused with 429: ONLY its sequence number is reported for retry", answer == {"batchItemFailures": [{"itemIdentifier": "seq-2"}]}, answer["batchItemFailures"])
check("the other three documents were indexed", len(docs) == 3 and mail_doc.doc_id(items[2]) not in docs)
fake.item_failures.clear()
answer = run([rec("INSERT", items[2], "seq-2")])
check("the retry of just that record succeeds", answer == {"batchItemFailures": []} and len(docs) == 4)
reset()
fake.item_failures[mail_doc.doc_id(items[0])] = (503, "unavailable_shards_exception")
answer = run([rec("INSERT", items[0], "seq-0"), rec("INSERT", items[1], "seq-1")])
check("a 5xx on one item is also a temporary failure: reported for retry", answer == {"batchItemFailures": [{"itemIdentifier": "seq-0"}]})
reset()
fake.item_failures[mail_doc.doc_id(items[1])] = (400, "mapper_parsing_exception")
answer = run([rec("INSERT", items[0], "seq-0"), rec("INSERT", items[1], "seq-1"), rec("INSERT", items[2], "seq-2")])
check("a permanent 400 is NOT reported for retry (retrying cannot fix it) and does not block the others", answer == {"batchItemFailures": []} and len(fake.indices[INDEX]["docs"]) == 2)
check("the permanent refusal is a loud log line that names the cause and the id", any(l == "ERROR" and "index_rejected" in m and "mapper_parsing_exception" in m and "f1@x" in m for l, m in capture.lines))
reset()
broken = mail(mid="b@x"); del broken["message_id"]
answer = run([rec("INSERT", items[0], "seq-0"), rec("INSERT", broken, "seq-1"), rec("INSERT", items[2], "seq-2")])
check("an item that cannot become a document is logged and skipped, the rest are indexed", answer == {"batchItemFailures": []} and len(fake.indices[INDEX]["docs"]) == 2
      and any("index_rejected" in m and "message_id" in m for _, m in capture.lines))
reset()
run([rec("INSERT", items[0], "seq-0")])
fake.fail_next = 1
try:
    run([rec("INSERT", items[1], "seq-1")]); raised = False
except search_client.SearchError:
    raised = True
check("when the whole request fails, the function RAISES, so Lambda retries the batch", raised and len(fake.indices[INDEX]["docs"]) == 1)
check("the retry of the batch then succeeds", run([rec("INSERT", items[1], "seq-1")]) == {"batchItemFailures": []} and len(fake.indices[INDEX]["docs"]) == 2)
fresh = search_client.SearchClient(os.environ["OPENSEARCH_URL"], INDEX)
try:
    fresh.ensure_index(); ok = True
except search_client.SearchError:
    ok = False
check("creating an index that already exists is tolerated (a cold start after the first)", ok)
os.environ["OPENSEARCH_REGION"] = "eu-west-1"
other = search_client.SearchClient(os.environ["OPENSEARCH_URL"], INDEX); other.count()
check("the signature names the DOMAIN's region (OPENSEARCH_REGION), not the Lambda's: eu-west-1, not us-east-1", fake.requests[-1]["region"] == "eu-west-1")
del os.environ["OPENSEARCH_REGION"]
fresh.count(); check("without OPENSEARCH_REGION the Lambda's own region is used", fake.requests[-1]["region"] == "us-east-1")
check("count() reports the documents, and None for an index that is not there", fresh.count() == 2 and search_client.SearchClient(os.environ["OPENSEARCH_URL"], "nothing").count() is None)

print("\nTHE CLAIM: THE LIVE PATH AND THE BATCH PATH BUILD THE SAME INDEX (real rows of the practice day)")
tmp = tempfile.mkdtemp()
subprocess.run([sys.executable, ENGINE_A, "--count", "5000", "--seed", "1", "--minutes", "2", "--out", tmp], check=True, capture_output=True)
rows = list(csv.DictReader(open(os.path.join(tmp, "emails.csv"), newline="", encoding="utf-8")))
items, seen = [], set()
for r in rows[:1500] + [x for x in rows[1500:] if len(x["body"]) > 2000]:
    try:
        when = delivery._parse_event_time(r["date"])
    except delivery.BadRecord:
        continue                                                                  # an unparseable date or no timezone: the front door quarantines it
    key = (r["to"], r["message_id"])
    if key in seen or len(r["body"]) > 200_000: continue                          # a duplicate, or a body too large: not delivered either
    seen.add(key)
    items.append(delivery.build_item({"mailbox": r["to"].split("@")[0], "message_id": r["message_id"], "from": r["sender"], "subject": r["subject"], "body": r["body"],
                                      "received_at": r["received_at"], "_event_dt": when}, "inbox", when.replace(hour=0, minute=0, second=0)))
reset()
records = []
for n, it in enumerate(items):
    records.append(rec("INSERT", it, f"s{n}"))
    if n % 50 == 0: records.append(rec("MODIFY", stats_item(it["mailbox"]), f"stat{n}"))
for start in range(0, len(records), 100):
    run(records[start:start + 100])
live = fake.indices[INDEX]["docs"]
batch_path = {mail_doc.doc_id(it): mail_doc.mail_to_doc(it) for it in items}
check(f"{len(items)} real mail items: the index holds exactly that many documents (stats items excluded)", len(live) == len(items) == len(batch_path), f"{len(live)}")
check("LIVE equals BATCH: every document is identical, key for key", live == batch_path)
long_row = [it for it in items if it["body_chars"] > 2000]
check("a real row with a long body: cut to 2,000 in the index, true length kept", long_row and all(len(live[mail_doc.doc_id(it)]["body"]) == 2000 and live[mail_doc.doc_id(it)]["body_chars"] == it["body_chars"] for it in long_row), f"{len(long_row)} such row(s)")
check("no document in the index has a body longer than 2,000 characters", all(len(d["body"]) <= 2000 for d in live.values()))
check("every request over the whole run was signed", all(r["signed"] for r in fake.requests))

server.shutdown()
print(f"\n{sum(RESULTS)} of {len(RESULTS)} checks passed")
raise SystemExit(0 if all(RESULTS) else 1)
