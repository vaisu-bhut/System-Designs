"""
Tests the delivery Lambda (lambdas/window_aggregator/handler.py) behind the real ingest Lambda, in memory.
Every row of the practice dataset goes through ingest, the accepted emails are batched by shard (as Kinesis would),
and the delivery Lambda files them. Checks follow from the policy, not from the delivery code's own output.

    ENGINE_A=/path/to/engine_a.py python3 tests/test_delivery.py
"""
import csv; csv.field_size_limit(2**31 - 1)
import base64, hashlib, importlib.util, json, os, subprocess, sys, tempfile, types
from collections import defaultdict
from datetime import datetime, timedelta, timezone

HERE = os.path.dirname(os.path.abspath(__file__))
ENGINE_A = os.environ.get("ENGINE_A", os.path.join(HERE, "..", "..", "email_lab", "engine_a.py"))
RESULTS = []
def check(name, ok, detail=""):
    RESULTS.append(ok); print(f"  [{'PASS' if ok else 'FAIL'}] {name}" + (f"  ({detail})" if detail else ""))

class ClientError(Exception):
    def __init__(self, code): super().__init__(code); self.response = {"Error": {"Code": code}}
bex = types.ModuleType("botocore.exceptions"); bex.ClientError = ClientError
bot = types.ModuleType("botocore"); bot.exceptions = bex
sys.modules["botocore"], sys.modules["botocore.exceptions"] = bot, bex

KINESIS, SQS_MSGS, STATS = [], [], defaultdict(int)
class FakeKinesis:
    def put_record(self, **kw): KINESIS.append((kw["PartitionKey"], json.loads(kw["Data"])))
class FakeSQS:
    def send_message(self, **kw): SQS_MSGS.append((json.loads(kw["MessageBody"]), len(kw["MessageBody"].encode())))
class MailTable:
    def __init__(self): self.items, self.fail = {}, None
    def put_item(self, Item, ConditionExpression=None):
        if self.fail: raise ClientError(self.fail)
        key = (Item["mailbox"], Item["sk"])
        if ConditionExpression and key in self.items: raise ClientError("ConditionalCheckFailedException")
        self.items[key] = dict(Item)
    def update_item(self, Key, UpdateExpression, ExpressionAttributeValues): STATS[Key["mailbox"]] += ExpressionAttributeValues[":n"]
class PlainTable:   # quarantine and watermark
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
ingest, delivery = load("event_producer", "ingest"), load("window_aggregator", "delivery")
STATS = defaultdict(int)

def shard_of(mailbox): return 0 if int(hashlib.md5(mailbox.encode()).hexdigest(), 16) < 2**127 else 1
def kin_record(rec, seq):
    return {"eventID": f"shardId-00000000000{shard_of(rec['mailbox'])}:{seq}", "kinesis": {"data": base64.b64encode(json.dumps(rec).encode()).decode(), "sequenceNumber": str(seq)}}
def run_batches(batches):
    for batch in batches: delivery.lambda_handler({"Records": batch}, None)

print("THE DATASET, END TO END")
d = tempfile.mkdtemp()
subprocess.run([sys.executable, ENGINE_A, "--count", "5000", "--seed", "1", "--out", d], capture_output=True, check=True)
rows = list(csv.DictReader(open(f"{d}/emails.csv"))); truth = list(csv.DictReader(open(f"{d}/truth.csv")))
accepted = []        # (row, truth, record)
for r, t in zip(rows, truth):
    n = len(KINESIS)
    ingest.lambda_handler({"headers": {"X-Received-At": r["received_at"]}, "body": json.dumps({"message_id": r["message_id"], "to": r["to"], "from": r["sender"], "subject": r["subject"], "body": r["body"], "date": r["date"]})}, None)
    if len(KINESIS) > n: accepted.append((r, t, KINESIS[-1][1]))
buffers, batches, seq = {0: [], 1: []}, [], 0
for r, t, rec in accepted:
    seq += 1; s = shard_of(rec["mailbox"]); buffers[s].append(kin_record(rec, seq))
    if len(buffers[s]) == 25: batches.append(buffers[s]); buffers[s] = []
batches += [b for b in buffers.values() if b]
per_batch = []     # (late messages the delivery Lambda added, late messages an independent watermark calculation expects)
wm_run = {}
def expected_late(batch):
    recs = [json.loads(base64.b64decode(k["kinesis"]["data"])) for k in batch]; shard = batch[0]["eventID"].split(":")[0]
    before = wm_run.get(shard); evs = [datetime.fromisoformat(x["event_time"]) for x in recs]
    n = 0
    for ev in evs:
        start = ev.replace(hour=0, minute=0, second=0)
        if before and before >= start + timedelta(days=1, hours=1): n += 1
    wm_run[shard] = max([before] + evs) if before else max(evs)
    return n
ok = True
try:
    for b in batches:
        want = expected_late(b); n0 = len(SQS_MSGS); delivery.lambda_handler({"Records": b}, None); per_batch.append((len(SQS_MSGS) - n0, want))
except Exception as e: ok = False; print("    raised:", type(e).__name__, e)
check("all batches are processed without an exception", ok, f"{len(batches)} batches of up to 25")
check("in EVERY batch the number of late emails equals an independent calculation from the watermark as it stood before the batch", all(a == b for a, b in per_batch), f"{sum(a for a, b in per_batch)} late in total; differing batches: {sum(1 for a, b in per_batch if a != b)}")

items = list(MAIL.items.values()); dup_total = sum(STATS.values()); late_ids = {m["event"]["message_id"] for m, _ in SQS_MSGS}
check("every accepted delivery ends in exactly one place: a new mail item, a collapsed duplicate, or the late queue",
      len(accepted) == len(items) + dup_total + len(SQS_MSGS), f"{len(accepted)} = {len(items)} + {dup_total} + {len(SQS_MSGS)}")
check("no email is stored twice (one item per message_id)", len({i["message_id"] for i in items}) == len(items))
check("every accepted unique email is either delivered or in the late queue", {rec["message_id"] for _, _, rec in accepted} <= ({i["message_id"] for i in items} | late_ids))
day_start = datetime.fromisoformat("2026-11-10T00:00:00+00:00")
msg_rows = defaultdict(list)
for r, t, rec in accepted: msg_rows[rec["message_id"]].append((t, rec))
delivered_ids = {i["message_id"] for i in items}
today_late = [mid for mid, lst in msg_rows.items() if len(lst) == 1 and datetime.fromisoformat(lst[0][1]["event_time"]) >= day_start and mid in late_ids and mid not in delivered_ids]
check("mail dated today is never late", not today_late, f"{sum(1 for l in msg_rows.values() if len(l) == 1 and datetime.fromisoformat(l[0][1]['event_time']) >= day_start)} emails dated today")
yest = [(float(lst[0][0]["arrival_s"]), mid) for mid, lst in msg_rows.items() if len(lst) == 1 and datetime.fromisoformat(lst[0][1]["event_time"]) < day_start]
late_yest = [a for a, mid in yest if mid in late_ids and mid not in delivered_ids]; on_time_yest = [a for a, mid in yest if mid in delivered_ids]
check("mail dated yesterday: late after the grace, EXCEPT in quiet hours when the shard's watermark lags; that hole ends before 03:00",
      all(a < 10800 for a in on_time_yest) and all(a >= 3600 for a in late_yest), f"{len(late_yest)} late; {len(on_time_yest)} delivered on time, the latest arriving at {max(on_time_yest) / 3600:.2f} h")
print(f"    late queue: {len(SQS_MSGS)} messages; mail items: {len(items)} ({sum(1 for i in items if i['folder'] == 'inbox')} inbox); collapsed duplicates: {dup_total}")
expect_wm = {}
for r, t, rec in accepted:
    s = f"shardId-00000000000{shard_of(rec['mailbox'])}"; ev = datetime.fromisoformat(rec["event_time"]); expect_wm[s] = max(expect_wm.get(s, ev), ev)
check("each shard's final watermark is the largest event_time delivered to it", all(datetime.fromisoformat(WM.items[s]["watermark"]) == v for s, v in expect_wm.items()), str({s: WM.items[s]["watermark"][11:19] for s in sorted(WM.items)}))
check("rule folders: invoice, meeting, newsletter match the subject, case-insensitively; empty subjects have none",
      all(set(i.get("folders", set())) == {w for w in ("invoice", "meeting", "newsletter") if w in i["subject"].lower()} for i in items))
check("mail reads back ordered by when it was SENT (the sort key starts with event_time)", all(a <= b for mb in {i["mailbox"] for i in items} for a, b in zip(*[iter(sorted(i["sk"] for i in items if i["mailbox"] == mb))] * 2)))
biggest = max(items, key=lambda i: len(i["body"]))
check("the largest delivered body (about 190 KB) is stored and the item stays under DynamoDB's 400 KB limit", len(biggest["body"]) > 150000 and len(json.dumps(biggest).encode()) < 400000, f"{len(biggest['body'])//1000} KB body")

print("\nRETRIES AND DUPLICATES")
before = {k: dict(v) for k, v in MAIL.items.items()}; sqs_before = len(SQS_MSGS); stats_before = dup_total
WM.items.clear()      # replaying the log from the start also means starting the watermarks again
try: run_batches(batches); ok = True
except Exception as e: ok = False
check("replaying the whole stream from the start raises nothing", ok)
check("...and leaves the mail table exactly as it was (idempotent delivery)", MAIL.items == before)
late_second = len(SQS_MSGS) - sqs_before
check("...the same watermark path gives the same number of late emails the second time", late_second == sqs_before, f"{late_second} again")
check("...and every on-time delivery now collides with the copy already there", sum(STATS.values()) - stats_before == len(accepted) - late_second, f"+{sum(STATS.values()) - stats_before}")

print("\nWINDOW BOUNDARIES (hand-made records)")
def one(event_time, wm=None, mailbox="user-001", body="x", mid="t1", received="2026-11-11T12:00:00+00:00"):
    WM.items.clear(); MAIL.items.clear(); SQS_MSGS.clear()
    if wm: WM.items["shardId-000000000000"] = {"shard_id": "shardId-000000000000", "watermark": wm}
    rec = {"message_id": mid, "mailbox": mailbox, "from": "a@x", "subject": "s", "body": body, "event_time": event_time, "received_at": received}
    delivery.lambda_handler({"Records": [kin_record(rec, 1)]}, None)
    return "late" if SQS_MSGS else ("inbox" if MAIL.items else "dropped")
check("dated 23:30 yesterday, watermark 00:59:59 today: still inside the grace -> delivered", one("2026-11-09T23:30:00+00:00", "2026-11-10T00:59:59+00:00") == "inbox")
check("same email, watermark exactly 01:00:00 today: the window is closed -> late", one("2026-11-09T23:30:00+00:00", "2026-11-10T01:00:00+00:00") == "late")
check("dated 00:30 today, watermark 05:00 today: today's window is open -> delivered", one("2026-11-10T00:30:00+00:00", "2026-11-10T05:00:00+00:00") == "inbox")
check("the first email ever (no watermark yet) is delivered, however old", one("2026-11-01T00:00:00+00:00") == "inbox")
one("2026-11-09T12:00:00+00:00", "2026-11-10T05:00:00+00:00", body="b" * 200000, mid="big")
check("a late email with a 200,000-character body fits in one SQS message (limit 262,144 bytes)", SQS_MSGS and SQS_MSGS[0][1] < 262144, f"{SQS_MSGS[0][1]} bytes")

print("\nBAD RECORDS AND FAILURES")
WM.items.clear(); MAIL.items.clear(); SQS_MSGS.clear()
good = {"message_id": "g", "mailbox": "user-001", "from": "a@x", "subject": "ok", "body": "b", "event_time": "2026-11-10T08:00:00+00:00", "received_at": "2026-11-10T08:00:05+00:00"}
bad = [{"eventID": "shardId-000000000000:9", "kinesis": {"data": base64.b64encode(b"{not json").decode(), "sequenceNumber": "9"}},
       kin_record({**good, "message_id": "future", "event_time": "2026-11-12T08:00:00+00:00"}, 10), kin_record({**good, "message_id": "nomailbox", "mailbox": ""}, 11),
       kin_record({**good, "message_id": "naive", "event_time": "2026-11-10T08:00:00"}, 12), kin_record(good, 13)]
try: delivery.lambda_handler({"Records": bad}, None); ok = True
except Exception: ok = False
check("a batch with 4 bad records and 1 good one does not crash", ok)
check("only the good email was delivered", [i["message_id"] for i in MAIL.items.values()] == ["g"])
MAIL.fail = "ProvisionedThroughputExceededException"
try: delivery.lambda_handler({"Records": [kin_record({**good, "message_id": "h"}, 20)]}, None); ok = False
except ClientError: ok = True
MAIL.fail = None
check("a real DynamoDB failure is raised (so the batch is retried), not mistaken for a duplicate", ok)
print(f"\n{sum(RESULTS)} of {len(RESULTS)} checks passed"); sys.exit(0 if all(RESULTS) else 1)
