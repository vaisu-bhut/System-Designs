"""
Tests the ingest Lambda (lambdas/event_producer/handler.py) in memory: no AWS, no Artillery.
Generates the practice dataset with engine A, feeds every row through the handler as an API Gateway event,
and compares each outcome with the private truth labels.

    ENGINE_A=/path/to/engine_a.py python3 tests/test_ingest.py
"""
import csv; csv.field_size_limit(2**31 - 1)
import importlib.util, json, os, subprocess, sys, tempfile, types
from datetime import datetime, timedelta, timezone

HERE = os.path.dirname(os.path.abspath(__file__))
ENGINE_A = os.environ.get("ENGINE_A", os.path.join(HERE, "..", "..", "email_lab", "engine_a.py"))
RESULTS = []
def check(name, ok, detail=""):
    RESULTS.append(ok); print(f"  [{'PASS' if ok else 'FAIL'}] {name}" + (f"  ({detail})" if detail else ""))

class ClientError(Exception): pass
bex = types.ModuleType("botocore.exceptions"); bex.ClientError = ClientError
bot = types.ModuleType("botocore"); bot.exceptions = bex
sys.modules["botocore"], sys.modules["botocore.exceptions"] = bot, bex
KINESIS, QUARANTINE = [], {}
class FakeKinesis:
    fail = False
    def put_record(self, **kw):
        if self.fail: raise ClientError("ProvisionedThroughputExceeded")
        KINESIS.append((kw["PartitionKey"], json.loads(kw["Data"])))
class FakeTable:
    fail = False
    def put_item(self, Item):
        if self.fail: raise ClientError("ProvisionedThroughputExceeded")
        QUARANTINE[Item["message_id"]] = Item
KIN, TABLE = FakeKinesis(), FakeTable()
b3 = types.ModuleType("boto3"); b3.client = lambda s, **k: KIN; b3.resource = lambda s, **k: types.SimpleNamespace(Table=lambda n: TABLE)
sys.modules["boto3"] = b3
os.environ.update(CLICKSTREAM_NAME="stream", QUARANTINE_TABLE="quarantine")
spec = importlib.util.spec_from_file_location("ingest", os.path.join(HERE, "..", "lambdas", "event_producer", "handler.py"))
ingest = importlib.util.module_from_spec(spec); spec.loader.exec_module(ingest)

def post(mail, received="2026-11-10T12:00:00.000+00:00", headers=True, raw=None):
    ev = {"headers": {"X-Received-At": received, "X-Replay-Seq": "1"} if headers else None, "body": raw if raw is not None else json.dumps(mail)}
    r = ingest.lambda_handler(ev, None); return r["statusCode"], json.loads(r["body"])
GOOD = {"message_id": "m1", "to": "User-007@example.test", "from": "a@example.test", "subject": "hello", "body": "text", "date": "2026-11-10T11:59:00+00:00"}

print("THE DATASET, ALL ROWS")
d = tempfile.mkdtemp()
subprocess.run([sys.executable, ENGINE_A, "--count", "5000", "--seed", "1", "--out", d], capture_output=True, check=True)
rows = list(csv.DictReader(open(f"{d}/emails.csv"))); truth = list(csv.DictReader(open(f"{d}/truth.csv")))
first = {}
for t in truth:
    if t["anomaly"] != "duplicate": first[t["message_id"]] = t
outcome = {}     # seq -> (status, reason)
for r in rows:
    mail = {"message_id": r["message_id"], "to": r["to"], "from": r["sender"], "subject": r["subject"], "body": r["body"], "date": r["date"]}
    code, body = post(mail, received=r["received_at"])
    assert code == 202, (code, body)
    outcome[r["seq"]] = (body["status"], body.get("reason"))
check("every row is answered 202 (nothing is refused outright)", len(outcome) == 5000)

def expected(t, r):
    a = (first[t["duplicate_of"]] if t["anomaly"] == "duplicate" else t)["anomaly"]
    row = r if t["anomaly"] != "duplicate" else next(x for x in rows if x["message_id"] == t["duplicate_of"])
    if a == "bad_naive": return ("quarantined", "no_timezone")
    if a in ("bad_malformed", "bad_format"): return ("quarantined", "unparseable_date")
    if a == "skew_future": return ("quarantined", "future_date")
    if a == "huge_body": return ("quarantined", "body_too_large") if len(row["body"]) > 200000 else ("accepted", None)
    if a == "bad_future":
        parsed = datetime.fromisoformat(row["date"]); recv = datetime.fromisoformat(row["received_at"])
        return ("quarantined", "future_date") if parsed > recv + timedelta(seconds=60) else ("accepted", None)
    return ("accepted", None)
wrong = [(t["seq"], t["anomaly"], outcome[t["seq"]], expected(t, r)) for t, r in zip(truth, rows) if outcome[t["seq"]] != expected(t, r)]
check("every row's outcome matches its truth label", not wrong, f"{len(wrong)} wrong; first: {wrong[:2]}")
reasons = {}
for st, rs in outcome.values(): reasons[rs or st] = reasons.get(rs or st, 0) + 1
print("    outcomes:", dict(sorted(reasons.items())))
check("ordinary mail, empty subjects, empty bodies and the slow-clock sender are all accepted",
      all(outcome[t["seq"]][0] == "accepted" for t in truth if t["anomaly"] in ("none", "empty_subject", "empty_body", "skew_past")))
check("duplicates get the same outcome as their originals", all(outcome[t["seq"]] == outcome[first[t["duplicate_of"]]["seq"]] for t in truth if t["anomaly"] == "duplicate"))
bf = [t for t in truth if t["anomaly"] == "bad_future"]; nq = sum(1 for t in bf if outcome[t["seq"]][0] == "quarantined")
print(f"    bad_future rows quarantined: {nq} of {len(bf)} (the rest are not in the future relative to received_at)")
acc = [(r, t) for r, t in zip(rows, truth) if outcome[t["seq"]][0] == "accepted"]
check("the number of Kinesis records equals the number of accepted rows", len(KINESIS) == len(acc), f"{len(KINESIS)}")
ok_keys = all(pk == r["to"].split("@")[0] and rec["mailbox"] == pk for (pk, rec), (r, t) in zip(KINESIS, acc))
check("the partition key is the recipient's mailbox", ok_keys)
check("subject, body, sender and message_id arrive unchanged", all(rec["subject"] == r["subject"] and rec["body"] == r["body"] and rec["from"] == r["sender"] and rec["message_id"] == r["message_id"] for (pk, rec), (r, t) in zip(KINESIS, acc)))
check("event_time is UTC with no microseconds; received_at is the header value", all(rec["event_time"].endswith("+00:00") and "." not in rec["event_time"] and rec["received_at"] == datetime.fromisoformat(r["received_at"]).astimezone(timezone.utc).isoformat() for (pk, rec), (r, t) in zip(KINESIS, acc)))
check("an offset date (for example -05:00) is converted to the right UTC instant", all(datetime.fromisoformat(rec["event_time"]) == datetime.fromisoformat(r["date"]).astimezone(timezone.utc).replace(microsecond=0) for (pk, rec), (r, t) in zip(KINESIS, acc)))
check("quarantine keeps one item per unique message_id", len(QUARANTINE) == len({r["message_id"] for r, t in zip(rows, truth) if outcome[t["seq"]][0] == "quarantined"}), f"{len(QUARANTINE)} items")
big = [q for q in QUARANTINE.values() if q["reason"] == "body_too_large"]
check("a quarantined big email keeps its size but never its body", all("body" not in q and q["body_chars"] > 200000 for q in big) and len(big) >= 1, f"{len(big)} too large")

print("\nEDGE CASES")
KINESIS.clear(); QUARANTINE.clear()
check("not JSON -> 400", post(None, raw="{nope")[0] == 400)
check("a JSON list -> 400", post(None, raw="[1,2]")[0] == 400)
check("missing message_id -> 400", post({**GOOD, "message_id": ""})[0] == 400)
check("missing 'from' -> 400", post({k: v for k, v in GOOD.items() if k != "from"})[0] == 400)
check("a recipient with no @ is quarantined as bad_recipient", post({**GOOD, "to": "nobody"})[1].get("reason") == "bad_recipient")
check("a missing date is quarantined as no_date", post({k: v for k, v in GOOD.items() if k != "date"})[1].get("reason") == "no_date")
check("a date with a Z suffix is accepted", post({**GOOD, "date": "2026-11-10T11:59:00Z"})[1].get("status") == "accepted")
check("59 seconds ahead is tolerated; 61 seconds ahead is quarantined",
      post({**GOOD, "date": "2026-11-10T12:00:59+00:00"})[1].get("status") == "accepted" and post({**GOOD, "date": "2026-11-10T12:01:01+00:00"})[1].get("reason") == "future_date")
check("a date-only value counts as having no timezone", post({**GOOD, "date": "2026-11-10"})[1].get("reason") == "no_timezone")
code, body = post({k: v for k, v in GOOD.items() if k not in ("subject", "body")})
check("missing subject and body fields are delivered as empty", code == 202 and KINESIS[-1][1]["subject"] == "" and KINESIS[-1][1]["body"] == "")
code, body = post({**GOOD, "date": "2026-11-10T11:59:00+00:00"}, headers=False)
check("without the header the wall clock is used (a 2026 date is then 'in the past')", code == 202 and body["status"] == "accepted")
code, body = post({**GOOD, "date": "2999-01-01T00:00:00+00:00"}, headers=False)
check("...and a date in 2999 is still caught as future_date", body.get("reason") == "future_date")
ev = {"headers": {"x-received-at": "2026-11-10T12:00:00Z"}, "body": json.dumps({**GOOD, "date": "2026-11-10T11:00:00+00:00"})}
check("the header name is matched in any letter case", ingest.lambda_handler(ev, None)["statusCode"] == 202)
KIN.fail = True; check("a Kinesis failure -> 500 (the mail is not silently dropped)", post(GOOD)[0] == 500); KIN.fail = False
TABLE.fail = True; check("a quarantine write failure -> 500", post({**GOOD, "date": "bad"})[0] == 500); TABLE.fail = False
print(f"\n{sum(RESULTS)} of {len(RESULTS)} checks passed"); sys.exit(0 if all(RESULTS) else 1)
