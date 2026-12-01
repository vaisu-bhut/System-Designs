"""
Tests the late handler (lambdas/late_data_handler/handler.py) behind the real ingest and delivery Lambdas, in memory.

    ENGINE_A=/path/to/engine_a.py ORIGINAL=/path/to/original/repo python3 tests/test_late.py
(ORIGINAL is optional: the repo you started from, used for the byte-for-byte reuse check.)
"""
import csv; csv.field_size_limit(2**31 - 1)
import ast, base64, hashlib, importlib.util, json, os, subprocess, sys, tempfile, types
from collections import defaultdict
from datetime import datetime, timezone
from decimal import Decimal

HERE = os.path.dirname(os.path.abspath(__file__))
ENGINE_A = os.environ.get("ENGINE_A", os.path.join(HERE, "..", "..", "email_lab", "engine_a.py"))
ORIGINAL = os.environ.get("ORIGINAL")
RESULTS = []
def check(name, ok, detail=""):
    RESULTS.append(ok); print(f"  [{'PASS' if ok else 'FAIL'}] {name}" + (f"  ({detail})" if detail else ""))

class ClientError(Exception):
    def __init__(self, code): super().__init__(code); self.response = {"Error": {"Code": code}}
bex = types.ModuleType("botocore.exceptions"); bex.ClientError = ClientError
bot = types.ModuleType("botocore"); bot.exceptions = bex
sys.modules["botocore"], sys.modules["botocore.exceptions"] = bot, bex

KINESIS, SQS_MSGS = [], []
STATS = defaultdict(lambda: {"duplicates": 0})
class FakeKinesis:
    def put_record(self, **kw): KINESIS.append((kw["PartitionKey"], json.loads(kw["Data"])))
class FakeSQS:
    def send_message(self, **kw): SQS_MSGS.append(json.loads(kw["MessageBody"]))
def no_floats(values):
    for v in values:
        if isinstance(v, float): raise TypeError("Float types are not supported. Use Decimal types instead.")   # what the boto3 resource does
class MailTable:
    def __init__(self): self.items, self.fail = {}, None
    def put_item(self, Item, ConditionExpression=None):
        if self.fail: raise ClientError(self.fail)
        no_floats(Item.values()); key = (Item["mailbox"], Item["sk"])
        if ConditionExpression and key in self.items: raise ClientError("ConditionalCheckFailedException")
        self.items[key] = dict(Item)
    def update_item(self, Key, UpdateExpression, ExpressionAttributeValues, ConditionExpression=None):
        no_floats(ExpressionAttributeValues.values()); st = STATS[Key["mailbox"]]
        if ConditionExpression:
            new = ExpressionAttributeValues[":lateness"]
            if "max_lateness_seconds" in st and not st["max_lateness_seconds"] < new: raise ClientError("ConditionalCheckFailedException")
            st["max_lateness_seconds"] = new
        else: st["duplicates"] += ExpressionAttributeValues.get(":n", ExpressionAttributeValues.get(":one", 0))
class PlainTable:
    def __init__(self): self.items = {}
    def get_item(self, Key): return {"Item": dict(self.items[Key["shard_id"]])} if Key["shard_id"] in self.items else {}
    def put_item(self, Item, ReturnValues=None):
        k = Item.get("shard_id") or Item["message_id"]; old = self.items.get(k); self.items[k] = dict(Item)
        return {"Attributes": dict(old)} if (ReturnValues == "ALL_OLD" and old) else {}
MAIL, WM, QUAR = MailTable(), PlainTable(), PlainTable()
TABLES = {"mail": MAIL, "watermarks": WM, "quarantine": QUAR}
b3 = types.ModuleType("boto3")
b3.client = lambda s, **k: FakeKinesis() if s == "kinesis" else FakeSQS()
b3.resource = lambda s, **k: types.SimpleNamespace(Table=lambda n: TABLES[n])
sys.modules["boto3"] = b3
os.environ.update(CLICKSTREAM_NAME="stream", QUARANTINE_TABLE="quarantine", MAIL_TABLE="mail", WATERMARK_TABLE="watermarks",
                  LATE_QUEUE_URL="queue", WINDOW_SIZE_SECONDS="86400", GRACE_PERIOD_SECONDS="3600")
def load(rel, name):
    spec = importlib.util.spec_from_file_location(name, os.path.join(HERE, "..", "lambdas", rel, "handler.py"))
    m = importlib.util.module_from_spec(spec); spec.loader.exec_module(m); return m
ingest, delivery, late = load("event_producer", "ingest"), load("window_aggregator", "delivery"), load("late_data_handler", "late")

def shard_of(mailbox): return 0 if int(hashlib.md5(mailbox.encode()).hexdigest(), 16) < 2**127 else 1
def kin_record(rec, seq):
    return {"eventID": f"shardId-00000000000{shard_of(rec['mailbox'])}:{seq}", "kinesis": {"data": base64.b64encode(json.dumps(rec).encode()).decode(), "sequenceNumber": str(seq)}}
def sqs_event(messages, start=0): return {"Records": [{"messageId": f"sqs-{start + i}", "body": json.dumps(m)} for i, m in enumerate(messages)]}
def total_duplicates(): return sum(s["duplicates"] for s in STATS.values())

print("THE WHOLE PIPELINE: ingest, delivery, late handler")
d = tempfile.mkdtemp()
subprocess.run([sys.executable, ENGINE_A, "--count", "5000", "--seed", "1", "--out", d], capture_output=True, check=True)
rows = list(csv.DictReader(open(f"{d}/emails.csv")))
accepted = 0
for r in rows:
    n = len(KINESIS)
    ingest.lambda_handler({"headers": {"X-Received-At": r["received_at"]}, "body": json.dumps({"message_id": r["message_id"], "to": r["to"], "from": r["sender"], "subject": r["subject"], "body": r["body"], "date": r["date"]})}, None)
    accepted += len(KINESIS) > n
buffers, batches, seq = {0: [], 1: []}, [], 0
for pk, rec in KINESIS:
    seq += 1; s = shard_of(rec["mailbox"]); buffers[s].append(kin_record(rec, seq))
    if len(buffers[s]) == 25: batches.append(buffers[s]); buffers[s] = []
batches += [b for b in buffers.values() if b]
for b in batches: delivery.lambda_handler({"Records": b}, None)
late_msgs = list(SQS_MSGS); failures = []
for i in range(0, len(late_msgs), 10):
    failures += late.lambda_handler(sqs_event(late_msgs[i:i + 10], i), None)["batchItemFailures"]
check("the late handler processes every message in the queue without a failure", not failures, f"{len(late_msgs)} messages")
items = list(MAIL.items.values()); day_start = datetime.fromisoformat("2026-11-10T00:00:00+00:00")
inbox = [i for i in items if i["folder"] == "inbox"]; late_items = [i for i in items if i["folder"] == "late"]
check("every accepted delivery ends as a new mail item (inbox or late) or a counted duplicate: nothing lost, nothing double", accepted == len(items) + total_duplicates(), f"{accepted} = {len(items)} + {total_duplicates()}")
check("every unique accepted email is in the mail table exactly once", {rec["message_id"] for _, rec in KINESIS} == {i["message_id"] for i in items} and len({i["message_id"] for i in items}) == len(items), f"{len(inbox)} inbox + {len(late_items)} late")
check("late items are in folder 'late', carry a positive lateness as a Decimal, and belong to a window before today",
      late_items and all(isinstance(i["lateness_seconds"], Decimal) and i["lateness_seconds"] > 0 and datetime.fromisoformat(i["window_start"]) < day_start for i in late_items))
mx = defaultdict(Decimal)
for i in late_items: mx[i["mailbox"]] = max(mx[i["mailbox"]], i["lateness_seconds"])
check("the largest lateness kept per mailbox equals the largest among its late items", all(STATS[m].get("max_lateness_seconds") == v for m, v in mx.items()), f"{len(mx)} mailboxes with late mail")
check("rule folders are applied to late mail too", all(set(i.get("folders", set())) == {w for w in ("invoice", "meeting", "newsletter") if w in i["subject"].lower()} for i in late_items))
print(f"    inbox {len(inbox)}, late {len(late_items)}, duplicates collapsed {total_duplicates()}; the most late: {max(i['lateness_seconds'] for i in late_items):.0f} s")

print("\nREDELIVERY AND DUPLICATES")
snapshot = {k: dict(v) for k, v in MAIL.items.items()}; dups_before = total_duplicates(); fails = []
for i in range(0, len(late_msgs), 10): fails += late.lambda_handler(sqs_event(late_msgs[i:i + 10], 9000 + i), None)["batchItemFailures"]
check("SQS delivers the whole queue a SECOND time: no failure, and the mail table is unchanged", not fails and MAIL.items == snapshot)
check("...and each redelivered message is counted as a duplicate", total_duplicates() - dups_before == len(late_msgs), f"+{total_duplicates() - dups_before}")
orig_inbox = inbox[0]; msg = {"event": {"message_id": orig_inbox["message_id"], "mailbox": orig_inbox["mailbox"], "from": "x@y", "subject": orig_inbox["subject"], "body": "x", "event_time": orig_inbox["event_time"], "received_at": orig_inbox["received_at"]},
                            "window_start": orig_inbox["window_start"], "window_end": "2026-11-11T00:00:00+00:00", "watermark_at_arrival": "2026-11-11T02:00:00+00:00", "lateness_seconds": 100.0}
d0 = total_duplicates(); late.lambda_handler(sqs_event([msg]), None)
check("a LATE copy of an email already delivered on time collapses into the original, which stays in the inbox",
      MAIL.items[(orig_inbox["mailbox"], orig_inbox["sk"])]["folder"] == "inbox" and total_duplicates() == d0 + 1)

print("\nROBUSTNESS")
good = late_msgs[0]
r = late.lambda_handler({"Records": [{"messageId": "bad1", "body": "{not json"}, {"messageId": "bad2", "body": "{}"}, {"messageId": "ok", "body": json.dumps(good)}]}, None)
check("malformed messages are reported as failures, and the good one is still processed", [f["itemIdentifier"] for f in r["batchItemFailures"]] == ["bad1", "bad2"])
MAIL.fail = "ProvisionedThroughputExceededException"
fresh = {**good, "event": {**good["event"], "message_id": "brand-new"}}
r = late.lambda_handler(sqs_event([fresh]), None); MAIL.fail = None
check("a real DynamoDB failure is reported as a failure (SQS retries it), not mistaken for a duplicate", r["batchItemFailures"] == [{"itemIdentifier": "sqs-0"}])
STATS["probe"] = {"duplicates": 0}
for s_ in (45.0, 10.0, 80.5, 80.5):
    m = {**good, "event": {**good["event"], "mailbox": "probe", "message_id": f"p{s_}"}, "lateness_seconds": s_}
    late.lambda_handler(sqs_event([m]), None)
check("the maximum lateness is the true maximum (45.0, 10.0, 80.5, 80.5 -> 80.5), not the last value", STATS["probe"]["max_lateness_seconds"] == Decimal("80.5"))

print("\nCOPIES AND REUSE")
def fn(path):
    src = open(path).read(); return {n.name: ast.dump(n) for n in ast.parse(src).body if isinstance(n, (ast.FunctionDef, ast.ClassDef))}
dp, lp = os.path.join(HERE, "..", "lambdas", "window_aggregator", "handler.py"), os.path.join(HERE, "..", "lambdas", "late_data_handler", "handler.py")
dfn, lfn = fn(dp), fn(lp)
check("BadRecord, _parse_event_time, folders_for, build_item and put_mail are identical in the delivery and late Lambdas", all(dfn[n] == lfn[n] for n in ("BadRecord", "_parse_event_time", "folders_for", "build_item", "put_mail")))
check("FOLDER_RULES is the same in both Lambdas", delivery.FOLDER_RULES == late.FOLDER_RULES)
if ORIGINAL and os.path.exists(os.path.join(ORIGINAL, "lambdas", "late_data_handler", "handler.py")):
    ofn = fn(os.path.join(ORIGINAL, "lambdas", "late_data_handler", "handler.py"))
    check("lambda_handler is byte-for-byte the original's (one failed message must not fail the batch)", ofn["lambda_handler"] == lfn["lambda_handler"])
else: print("  (skipped: set ORIGINAL to compare lambda_handler with the original repo)")
print(f"\n{sum(RESULTS)} of {len(RESULTS)} checks passed"); sys.exit(0 if all(RESULTS) else 1)
