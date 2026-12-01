"""
Tests the read API (lambdas/reader/handler.py) as the black-box grader will use it, against a REAL DynamoDB emulator (moto).
The whole pipeline runs first: all 5,000 rows of the practice dataset go through ingest, delivery and the late handler on real tables.
Every answer of the read API is compared with an expectation worked out independently from the dataset.

    ENGINE_A=/path/to/engine_a.py python3 tests/test_reader.py        (needs: pip install "moto[dynamodb]")
"""
import csv; csv.field_size_limit(2**31 - 1)
import base64, hashlib, importlib.util, json, os, random, subprocess, sys, tempfile
from collections import defaultdict
from datetime import datetime, timedelta, timezone

os.environ.update(AWS_DEFAULT_REGION="us-east-1", AWS_ACCESS_KEY_ID="test", AWS_SECRET_ACCESS_KEY="test")
import boto3
from moto import mock_aws

HERE = os.path.dirname(os.path.abspath(__file__))
ENGINE_A = os.environ.get("ENGINE_A", os.path.join(HERE, "..", "..", "email_lab", "engine_a.py"))
RESULTS = []
def check(name, ok, detail=""):
    RESULTS.append(ok); print(f"  [{'PASS' if ok else 'FAIL'}] {name}" + (f"  ({detail})" if detail else ""))

KINESIS, SQS_MSGS = [], []
class FakeKinesis:
    def put_record(self, **kw): KINESIS.append((kw["PartitionKey"], json.loads(kw["Data"])))
class FakeSQS:
    def send_message(self, **kw): SQS_MSGS.append(json.loads(kw["MessageBody"]))
def shard_of(mailbox): return 0 if int(hashlib.md5(mailbox.encode()).hexdigest(), 16) < 2**127 else 1
def kin_record(rec, seq):
    return {"eventID": f"shardId-00000000000{shard_of(rec['mailbox'])}:{seq}", "kinesis": {"data": base64.b64encode(json.dumps(rec).encode()).decode(), "sequenceNumber": str(seq)}}

with mock_aws():
    ddb = boto3.resource("dynamodb")
    for name, keys in (("mail", [("mailbox", "HASH"), ("sk", "RANGE")]), ("quarantine", [("message_id", "HASH")]), ("watermarks", [("shard_id", "HASH")])):
        ddb.create_table(TableName=name, KeySchema=[{"AttributeName": a, "KeyType": k} for a, k in keys],
                         AttributeDefinitions=[{"AttributeName": a, "AttributeType": "S"} for a, _ in keys], BillingMode="PAY_PER_REQUEST")
    os.environ.update(CLICKSTREAM_NAME="stream", QUARANTINE_TABLE="quarantine", MAIL_TABLE="mail", WATERMARK_TABLE="watermarks",
                      LATE_QUEUE_URL="queue", WINDOW_SIZE_SECONDS="86400", GRACE_PERIOD_SECONDS="3600")
    def load(rel, name):
        spec = importlib.util.spec_from_file_location(name, os.path.join(HERE, "..", "lambdas", rel, "handler.py"))
        m = importlib.util.module_from_spec(spec); spec.loader.exec_module(m); return m
    ingest, delivery, late, reader = load("event_producer", "ingest"), load("window_aggregator", "delivery"), load("late_data_handler", "late"), load("reader", "reader")
    ingest.kinesis_client, delivery.sqs_client = FakeKinesis(), FakeSQS()

    print("THE PIPELINE ON A REAL DynamoDB EMULATOR")
    d = tempfile.mkdtemp()
    subprocess.run([sys.executable, ENGINE_A, "--count", "5000", "--seed", "1", "--out", d], capture_output=True, check=True)
    rows = list(csv.DictReader(open(f"{d}/emails.csv"))); truth = list(csv.DictReader(open(f"{d}/truth.csv")))
    first = {t["message_id"]: t for t in truth if t["anomaly"] != "duplicate"}; row_of = {}
    for r in rows: row_of.setdefault(r["message_id"], r)
    accepted_deliveries = 0
    for r in rows:
        n = len(KINESIS)
        ingest.lambda_handler({"headers": {"X-Received-At": r["received_at"]}, "body": json.dumps({"message_id": r["message_id"], "to": r["to"], "from": r["sender"], "subject": r["subject"], "body": r["body"], "date": r["date"]})}, None)
        accepted_deliveries += len(KINESIS) > n
    buffers, batches, seq = {0: [], 1: []}, [], 0
    for pk, rec in KINESIS:
        seq += 1; s = shard_of(rec["mailbox"]); buffers[s].append(kin_record(rec, seq))
        if len(buffers[s]) == 25: batches.append(buffers[s]); buffers[s] = []
    batches += [b for b in buffers.values() if b]
    for b in batches: delivery.lambda_handler({"Records": b}, None)
    late_msgs = list(SQS_MSGS); failures = []
    for i in range(0, len(late_msgs), 10):
        failures += late.lambda_handler({"Records": [{"messageId": f"s{i + j}", "body": json.dumps(m)} for j, m in enumerate(late_msgs[i:i + 10])]}, None)["batchItemFailures"]
    check("ingest, delivery and the late handler run on real tables with no failure", not failures and len(late_msgs) > 0, f"{len(batches)} batches, {len(late_msgs)} late messages")

    # ---- expectations worked out from the dataset alone ----
    def reason_expected(r, t):
        a = t["anomaly"]
        if a == "bad_naive": return "no_timezone"
        if a in ("bad_malformed", "bad_format"): return "unparseable_date"
        if a == "skew_future": return "future_date"
        if a == "huge_body": return "body_too_large" if len(r["body"]) > 200000 else None
        if a == "bad_future": return "future_date" if datetime.fromisoformat(r["date"]) > datetime.fromisoformat(r["received_at"]) + timedelta(seconds=60) else None
        return None
    quarantined = {}
    for r, t in zip(rows, truth):
        src = row_of[r["message_id"]] if t["anomaly"] == "duplicate" else r; srct = first[t["duplicate_of"]] if t["anomaly"] == "duplicate" else t
        reason = reason_expected(src, srct)
        if reason: quarantined[r["message_id"]] = reason
    delivered = {mid: row_of[mid] for mid in row_of if mid not in quarantined}
    box = lambda r: r["to"].split("@")[0].lower()
    by_box = defaultdict(set)
    for mid, r in delivered.items(): by_box[box(r)].add(mid)
    def event_utc(r): return datetime.fromisoformat(r["date"]).astimezone(timezone.utc).replace(microsecond=0)

    def get(route, path=None, query=None):
        resp = reader.lambda_handler({"resource": route, "pathParameters": path, "queryStringParameters": query}, None)
        return resp["statusCode"], json.loads(resp["body"]), len(resp["body"])
    boxes = sorted(by_box)

    print("\nTHE OUTPUT CONTRACT")
    inbox, latef, ok_union, ok_disjoint, ok_sorted, ok_body, biggest = {}, {}, True, True, True, True, 0
    for m in boxes:
        s1, b1, n1 = get("/mailboxes/{mailbox}/inbox", {"mailbox": m}); s2, b2, n2 = get("/mailboxes/{mailbox}/late", {"mailbox": m}); biggest = max(biggest, n1)
        inbox[m] = b1["messages"]; latef[m] = b2["messages"]
        ids1, ids2 = {x["message_id"] for x in inbox[m]}, {x["message_id"] for x in latef[m]}
        ok_union &= (ids1 | ids2) == by_box[m] and s1 == s2 == 200 and b1["count"] == len(inbox[m]); ok_disjoint &= not (ids1 & ids2)
        ok_sorted &= all(a["event_time"] <= b["event_time"] for lst in (inbox[m], latef[m]) for a, b in zip(lst, lst[1:]))
        ok_body &= all("body" not in x and x["body_chars"] == len(row_of[x["message_id"]]["body"]) for lst in (inbox[m], latef[m]) for x in lst)
    check("inbox + late of each of the 50 mailboxes is exactly what should have been delivered to it (none missing, none extra)", ok_union, f"{sum(len(v) for v in inbox.values())} inbox + {sum(len(v) for v in latef.values())} late")
    check("no email is in both the inbox and the late folder", ok_disjoint)
    check("every list is ordered by when the mail was SENT", ok_sorted)
    check("bodies are never returned, and body_chars equals the body's length in the file, for every message", ok_body, f"biggest list response {biggest // 1000} KB")
    check("every late message reports a positive lateness_seconds", all(x["lateness_seconds"] > 0 for v in latef.values() for x in v) and all("lateness_seconds" not in x for v in inbox.values() for x in v))
    ok_days = True
    for m in boxes:
        parts = []
        for day in ("2026-11-09", "2026-11-10"):
            s, b, _ = get("/mailboxes/{mailbox}/inbox", {"mailbox": m}, {"day": day}); parts += b["messages"]
            ok_days &= all(x["event_time"].startswith(day) for x in b["messages"])
        ok_days &= [x["message_id"] for x in parts] == [x["message_id"] for x in inbox[m]]
    check("inbox?day=... returns exactly that day's mail, and the two days together are the whole inbox", ok_days)
    check("a bad day format -> 400; an unknown mailbox -> an empty list; an unknown route -> 404", get("/mailboxes/{mailbox}/inbox", {"mailbox": "user-000"}, {"day": "yesterday"})[0] == 400
          and get("/mailboxes/{mailbox}/inbox", {"mailbox": "nobody"})[1]["count"] == 0 and get("/nothing")[0] == 404)
    for word in ("invoice", "meeting", "newsletter"):
        got, want = set(), {mid for mid, r in delivered.items() if word in r["subject"].lower()}
        for m in boxes:
            for x in get("/mailboxes/{mailbox}/folders/{name}", {"mailbox": m, "name": word})[1]["messages"]: got.add(x["message_id"])
        check(f"folder '{word}': exactly the delivered mail whose subject contains it (inbox and late together)", got == want, f"{len(got)} emails")
    check("an unknown folder name -> 404", get("/mailboxes/{mailbox}/folders/{name}", {"mailbox": "user-000", "name": "spam"})[0] == 404)
    s, q, _ = get("/quarantine")
    check("quarantine lists exactly the emails that must be there, each with the right reason", s == 200 and {m["message_id"]: m["reason"] for m in q["messages"]} == quarantined, f"{q['count']} emails")
    check("quarantine?reason=future_date returns only those", {m["message_id"] for m in get("/quarantine", None, {"reason": "future_date"})[1]["messages"]} == {m for m, r in quarantined.items() if r == "future_date"})
    check("a quarantined email keeps its body size but never its body", all("body" not in m for m in q["messages"]) and max(m["body_chars"] for m in q["messages"]) > 200000)
    rng = random.Random(5); mismatches = 0; asked = 0
    ranges = [(None, None), ("2026-11-10", "2026-11-10"), ("2026-11-09", "2026-11-09"), ("2026-11-10T08:00:00+00:00", "2026-11-10T12:00:00+00:00"), ("2026-11-10T12:00:00+00:00", None)]
    for _ in range(40):
        m, word, (lo, hi) = rng.choice(boxes), rng.choice(["invoice", "meeting", "newsletter", "report", "window"]), rng.choice(ranges)
        query = {"mailbox": m, "q": word.upper() if rng.random() < 0.3 else word}
        if lo: query["from"] = lo
        if hi: query["to"] = hi
        got = {x["message_id"] for x in get("/search", None, query)[1]["messages"]}
        want = {mid for mid in by_box[m] if word in delivered[mid]["subject"].lower() and (lo is None or event_utc(delivered[mid]).isoformat() >= lo) and (hi is None or event_utc(delivered[mid]).isoformat() <= hi + "~")}
        mismatches += got != want; asked += 1
    check("40 random searches (mailbox, keyword in any letter case, date range) return exactly the right messages", mismatches == 0, f"{asked} asked, {mismatches} wrong")
    check("search without q or without mailbox -> 400", get("/search", None, {"mailbox": "user-000"})[0] == 400 and get("/search", None, {"q": "x"})[0] == 400)
    s, st, _ = get("/stats"); t = st["totals"]
    check("stats totals: inbox + late = unique delivered mail, and delivered + duplicates = accepted deliveries",
          t["inbox"] + t["late"] == len(delivered) and t["inbox"] + t["late"] + t["duplicates_collapsed"] == accepted_deliveries, f"{t['inbox']} + {t['late']} + {t['duplicates_collapsed']} = {accepted_deliveries}")
    check("stats: quarantined count and counts by reason are right", t["quarantined"] == len(quarantined) and t["quarantined_by_reason"] == {r: list(quarantined.values()).count(r) for r in set(quarantined.values())})
    check("stats: per-mailbox inbox and late counts match the lists", all(st["mailboxes"][m]["inbox"] == len(inbox[m]) and st["mailboxes"][m]["late"] == len(latef[m]) for m in boxes))
    check("stats: the largest lateness per mailbox matches the late folder", all(abs(st["mailboxes"][m]["max_lateness_seconds"] - max([x["lateness_seconds"] for x in latef[m]] or [0])) < 0.01 for m in boxes))

    print("\nPAGING")
    reader.PAGE_LIMIT = 37
    paged_ok = all([x["message_id"] for x in get("/mailboxes/{mailbox}/inbox", {"mailbox": m})[1]["messages"]] == [x["message_id"] for x in inbox[m]] for m in boxes[:8])
    check("with 37 items per page, a mailbox still comes back complete and in the same order", paged_ok)
    check("...and /stats and /quarantine give the same answers when paged", get("/stats")[1] == st and get("/quarantine")[1] == q)
    reader.PAGE_LIMIT = None
print(f"\n{sum(RESULTS)} of {len(RESULTS)} checks passed"); sys.exit(0 if all(RESULTS) else 1)
