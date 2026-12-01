"""
Tests the reader's OpenSearch search (lambdas/reader/handler.py, GET /search) and the engine switch.

  - the two search_client.py copies (indexer and reader) are byte for byte identical;
  - what the reader sends to the domain, and what it makes of the answer (the message shape, the date bounds, truncation, errors);
  - the engine switch: no silent fallback, and the DynamoDB path unchanged;
  - THE WHOLE CHAIN at full scale: the practice day goes through ingest, delivery and the late handler on a DynamoDB emulator (as in test_reader.py),
    the resulting table is replayed through the indexer into a FAKE search domain, and every search is compared with an expectation worked out
    independently from the dataset, and with the DynamoDB engine on the same table.

    ENGINE_A=/path/to/engine_a.py python3 tests/test_search_reader.py        (needs: pip install "moto[dynamodb]")
The fake proves OUR code works; it proves nothing about the real domain or its analyzer.
"""
import csv; csv.field_size_limit(2**31 - 1)
import base64, hashlib, importlib.util, json, os, random, subprocess, sys, tempfile
from collections import defaultdict
from datetime import datetime, timedelta, timezone

for _name in ("EMAIL_API", "EMAIL_TARGET", "OPENSEARCH_URL", "OPENSEARCH_INDEX", "OPENSEARCH_REGION", "MAIL_TABLE", "AWS_PROFILE", "AWS_DEFAULT_PROFILE"):
    os.environ.pop(_name, None)                  # the tests must not see (or touch) the real stack the person running them has set up in their shell
os.environ.update(AWS_DEFAULT_REGION="us-east-1", AWS_REGION="us-east-1", AWS_ACCESS_KEY_ID="test", AWS_SECRET_ACCESS_KEY="test", AWS_SESSION_TOKEN="fake-token")
from decimal import Decimal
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
    subprocess.run([sys.executable, ENGINE_A, "--count", os.environ.get("ROWS", "5000"), "--seed", "1", "--out", d], capture_output=True, check=True)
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

    # =====================================================================================================================================
    #  From here on: the search
    # =====================================================================================================================================
    sys.path.insert(0, os.path.join(HERE, "..", "lambdas", "indexer")); sys.path.insert(0, os.path.join(HERE, "..", "lambdas", "reader")); sys.path.insert(0, HERE)
    from fake_search import make_fake_server
    from boto3.dynamodb.types import TypeSerializer
    import mail_doc, search_client
    server, fake = make_fake_server()
    URL = f"http://127.0.0.1:{server.server_address[1]}"
    os.environ["OPENSEARCH_URL"] = URL
    indexer = load("indexer", "indexer")
    serializer = TypeSerializer()
    def typed(d): return {k: serializer.serialize(v) for k, v in d.items()}
    def rec(item, seq, name="INSERT"):
        return {"eventName": name, "dynamodb": {"Keys": typed({"mailbox": item["mailbox"], "sk": item["sk"]}), "SequenceNumber": str(seq), "NewImage": typed(item)}}
    def index_items(items):
        fake.indices.clear(); fake.requests.clear(); fake.searches.clear(); indexer._client = None; reader._search_client = None
        records = [rec(it, n) for n, it in enumerate(items)]
        for start in range(0, len(records), 100):
            indexer.lambda_handler({"Records": records[start:start + 100]}, None)
    def mail(mailbox, mid, subject, day=10, hour=12, folder="inbox", lateness=None):
        when = datetime(2026, 11, day, hour, 0, 0, tzinfo=timezone.utc)
        item = delivery.build_item({"mailbox": mailbox, "message_id": mid, "from": "a@x", "subject": subject, "body": "secret body", "received_at": when.isoformat(),
                                    "_event_dt": when}, folder, when.replace(hour=0))
        if lateness is not None: item["lateness_seconds"] = Decimal(str(lateness))
        return item
    def read(**params):
        resp = reader.lambda_handler({"resource": "/search", "queryStringParameters": params}, None)
        return resp["statusCode"], json.loads(resp["body"])
    ids = lambda body: [m["message_id"] for m in body["messages"]]

    print("\nTHE TWO COPIES OF THE CLIENT")
    sha = lambda name: hashlib.sha256(open(os.path.join(HERE, "..", "lambdas", name, "search_client.py"), "rb").read()).hexdigest()
    check("the reader's search_client.py is byte for byte the indexer's (each Lambda is packaged alone, so a copy must never drift)", sha("reader") == sha("indexer"))

    print("\nTHE OPENSEARCH SEARCH, on a small hand-made mailbox")
    small = [mail("user-002", "m1", "Invoice report March", 10), mail("user-002", "m2", "monthly reports", 10), mail("user-002", "m3", "REPORT final", 11),
             mail("user-002", "m4", "newsletter letter from the river", 12), mail("user-002", "m5", "newsletter only", 12),
             mail("user-002", "m6", "invoice late notice", 9, folder="late", lateness=3600), mail("user-005", "m7", "report for another mailbox", 10)]
    small += [mail("dates", f"d{n}", "alpha", day=8 + n) for n in range(5)]
    index_items(small)
    status, body = read(mailbox="user-002", q="report")
    check("a whole-word search: 'report' finds 'Invoice report March' and 'REPORT final', not 'monthly reports', not another mailbox",
          status == 200 and sorted(ids(body)) == ["m1", "m3"] and body["count"] == 2 and body["total"] == 2 and body["engine"] == "opensearch", ids(body))
    check("it is case-insensitive in both directions", sorted(ids(read(mailbox="user-002", q="REPORT")[1])) == ["m1", "m3"] and sorted(ids(read(mailbox="user-002", q="Report")[1])) == ["m1", "m3"])
    letter = read(mailbox="user-002", q="letter")[1]
    substring_hits = sorted(i["message_id"] for i in small if i["mailbox"] == "user-002" and "letter" in i["subject_lc"])
    check("WHOLE WORD against SUBSTRING: 'letter' finds m4 ('... letter ...') but NOT m5 ('newsletter'); a substring search would find both",
          ids(letter) == ["m4"] and substring_hits == ["m4", "m5"], f"whole word {ids(letter)}, substring {substring_hits}")
    check("several words: every word must be present: 'invoice report' finds only m1", ids(read(mailbox="user-002", q="invoice report")[1]) == ["m1"])
    late = read(mailbox="user-002", q="invoice late")[1]
    check("a late message carries lateness_seconds and folder late", ids(late) == ["m6"] and late["messages"][0]["lateness_seconds"] == 3600.0 and late["messages"][0]["folder"] == "late")
    first = body["messages"][0]
    check("the message has the contract's fields plus a score, and NO body", set(first) == {"message_id", "from", "subject", "event_time", "received_at", "folder", "folders", "body_chars", "score"}
          and "body" not in first and isinstance(first["folders"], list) and first["subject"] == "Invoice report March", sorted(first))
    sent = fake.searches[-1] if fake.searches else {}
    check("what was sent: a size of 10,000, the true total, the body excluded, a mailbox filter and a range on the sort key",
          sent.get("size") == 10000 and sent.get("track_total_hits") is True and sent.get("_source") == {"excludes": ["body"]}
          and {"term": {"mailbox": "user-002"}} in sent["query"]["bool"]["filter"] and any("range" in f and "sk" in f["range"] for f in sent["query"]["bool"]["filter"]))
    check("ties are broken by the sort key, oldest first (m1 before m3)", ids(body) == ["m1", "m3"])
    check("every request to the domain was signed", all(r["signed"] for r in fake.requests))

    print("\nTHE DATE BOUNDS (the same string bounds on the sort key as the DynamoDB path)")
    days = lambda **kw: sorted(i[-1] for i in ids(read(mailbox="dates", q="alpha", **kw)[1]))
    check("no bounds: all five days", days() == ["0", "1", "2", "3", "4"])
    check("from=2026-11-10: days 10, 11, 12", days(**{"from": "2026-11-10"}) == ["2", "3", "4"])
    check("to=2026-11-10: days 8, 9, 10 (a date as 'to' includes the whole day)", days(to="2026-11-10") == ["0", "1", "2"])
    check("from=to=2026-11-10: just that day", days(**{"from": "2026-11-10", "to": "2026-11-10"}) == ["2"])
    check("from a datetime: from=2026-11-10T13 leaves out the noon mail of the 10th", days(**{"from": "2026-11-10T13"}) == ["3", "4"])

    print("\nSIZE, EMPTY AND BROKEN")
    reader.MAX_HITS = 1
    status, short = read(mailbox="user-002", q="report")
    reader.MAX_HITS = 10_000
    check("more matches than the window: count is what came back, total the truth, truncated says so", short["count"] == 1 and short["total"] == 2 and short.get("truncated") is True)
    check("not truncated when everything fits: no truncated key", "truncated" not in body)
    status, nobody = read(mailbox="nobody", q="report")
    check("an unknown mailbox is an empty list (200), as in the DynamoDB path", status == 200 and nobody == {"count": 0, "total": 0, "engine": "opensearch", "messages": []} or
          (status == 200 and nobody["count"] == 0 and nobody["messages"] == []))
    check("mailbox and q are required (400), exactly as before", read(mailbox="user-002")[0] == 400 and read(q="x")[0] == 400)
    fake.indices.clear(); reader._search_client = None
    status, empty = read(mailbox="user-002", q="report")
    check("no index yet (nothing indexed): an empty answer (200), not an error", status == 200 and empty["count"] == 0 and empty["engine"] == "opensearch")

    print("\nTHE ENGINE SWITCH (no silent fallback)")
    index_items(small)
    calls = []
    real_query = reader._query_mailbox
    reader._query_mailbox = lambda *a: calls.append(a) or [{"message_id": "d1", "event_time": "2026-11-10T12:00:00+00:00", "folder": "inbox", "subject": "from dynamodb"}]
    before = len(fake.requests)
    status, old = read(mailbox="user-002", q="Report", engine="dynamodb")
    check("engine=dynamodb takes the old path: the substring filter, the lowercased q, no request to the domain",
          status == 200 and calls and calls[0][3] == "contains(#slc, :q)" and calls[0][5] == {":q": "report"} and len(fake.requests) == before)
    check("the DynamoDB answer keeps the ORIGINAL contract: no engine, no total, no score", set(old) == {"count", "messages"} and "score" not in old["messages"][0])
    calls.clear(); before = len(fake.requests)
    status, default = read(mailbox="user-002", q="report")
    check("without engine=, with OPENSEARCH_URL set: OpenSearch answers", status == 200 and default["engine"] == "opensearch" and not calls and len(fake.requests) > before)
    check("engine=opensearch asked for explicitly: OpenSearch answers", read(mailbox="user-002", q="report", engine="opensearch")[1]["engine"] == "opensearch")
    check("an unknown engine is a 400 that names the choices", read(mailbox="user-002", q="report", engine="banana")[0] == 400)
    fake.fail_next = 1; calls.clear(); reader._search_client = None
    status, down = read(mailbox="user-002", q="report")
    check("the domain down: 503 with a message, and NO fallback to DynamoDB (it would answer a different question)", status == 503 and "engine=dynamodb" in down["error"] and not calls, down.get("error", "")[:60])
    del os.environ["OPENSEARCH_URL"]
    status, plain = read(mailbox="user-002", q="report")
    check("without OPENSEARCH_URL: the default is DynamoDB (a deployment without a domain still works)", status == 200 and calls and "engine" not in plain)
    status, refused = read(mailbox="user-002", q="report", engine="opensearch")
    check("without OPENSEARCH_URL, engine=opensearch is a 400 that says why, not a quiet DynamoDB answer", status == 400 and "OPENSEARCH_URL" in refused["error"])
    reader._query_mailbox = real_query
    os.environ["OPENSEARCH_URL"] = URL; reader._search_client = None

    print("\nTHE WHOLE CHAIN AT FULL SCALE (real table -> stream -> indexer -> fake domain -> reader, against the dataset and against DynamoDB)")
    table_items, kwargs = [], {}
    while True:
        page = ddb.Table("mail").scan(**kwargs)
        table_items += page["Items"]
        if "LastEvaluatedKey" not in page: break
        kwargs["ExclusiveStartKey"] = page["LastEvaluatedKey"]
    mail_items = [i for i in table_items if mail_doc.is_mail_item(i)]
    index_items(table_items)                                           # the stats items ride along, as they would on the stream
    docs = fake.indices[indexer.INDEX]["docs"]
    expected_delivered = sum(len(v) for v in by_box.values())
    check("the index holds exactly the mail in the table: the stats items are left out", len(docs) == len(mail_items) == expected_delivered, f"{len(docs)} documents, {len(table_items) - len(mail_items)} stats items skipped")
    check("LIVE equals BATCH: the documents the stream built equal the transform applied to a table scan, key for key", docs == {mail_doc.doc_id(i): mail_doc.mail_to_doc(i) for i in mail_items})
    by_folder = lambda rows: sorted((f, sum(1 for r in rows if r["folder"] == f)) for f in {r["folder"] for r in rows})
    check("the inbox and late split is the same in the table and in the index", by_folder(mail_items) == by_folder(docs.values()), str(by_folder(docs.values())))

    import re as _re
    tokens = lambda text: _re.findall(r"[a-z0-9]+", text.lower())
    class_words, inner_words = ("report", "invoice", "lantern", "meeting", "newsletter"), ("letter", "river", "table")
    def hits(box_name, word, engine, **bounds):
        status, answer = read(mailbox=box_name, q=word, engine=engine, **bounds)
        assert status == 200, (status, answer)
        return answer
    wrong, parity_wrong, checked = [], [], 0
    for box_name in boxes:
        for word in class_words + inner_words:
            expected = {mid for mid in by_box[box_name] if word in tokens(delivered[mid]["subject"])}
            answer = hits(box_name, word, "opensearch"); checked += 1
            if {m["message_id"] for m in answer["messages"]} != expected or answer["total"] != len(expected) or answer["count"] != answer["total"]:
                wrong.append((box_name, word))
    check(f"OPENSEARCH against the dataset: all {len(boxes)} mailboxes x {len(class_words) + len(inner_words)} words ({checked} searches) return exactly the whole-word set", not wrong, str(wrong[:3]))
    for box_name in boxes:
        for word in class_words:
            a, b = hits(box_name, word, "opensearch"), hits(box_name, word, "dynamodb")
            if {m["message_id"] for m in a["messages"]} != {m["message_id"] for m in b["messages"]}: parity_wrong.append((box_name, word))
    check("the two ENGINES agree on the five class words, in every mailbox (substring and whole word coincide on this vocabulary)", not parity_wrong, str(parity_wrong[:3]))
    differ, explained = {}, True
    for word, longer in (("letter", "newsletter"), ("river", "driver"), ("table", "stable")):
        sub = whole = 0
        for box_name in boxes:
            a = {m["message_id"]: m for m in hits(box_name, word, "opensearch")["messages"]}
            b = {m["message_id"]: m for m in hits(box_name, word, "dynamodb")["messages"]}
            sub, whole = sub + len(b), whole + len(a)
            explained = explained and set(a) <= set(b) and all(longer in tokens(b[i]["subject"]) for i in set(b) - set(a))
        differ[word] = (sub, whole)
    check("on 'letter', 'river' and 'table' the engines DIFFER, and every difference is a longer word (newsletter, driver, stable) the substring search caught",
          explained and all(s > w for s, w in differ.values()), "substring / whole word: " + ", ".join(f"{w} {s}/{n}" for w, (s, n) in differ.items()))
    bound_wrong = []
    for lo, hi in (("2026-11-10T06", "2026-11-10T18"), ("2026-11-10", None), (None, "2026-11-10T12")):
        bounds = {k: v for k, v in (("from", lo), ("to", hi)) if v}
        for box_name in boxes[:12]:
            for word in class_words:
                a, b = hits(box_name, word, "opensearch", **bounds), hits(box_name, word, "dynamodb", **bounds)
                if {m["message_id"] for m in a["messages"]} != {m["message_id"] for m in b["messages"]}: bound_wrong.append((box_name, word, bounds))
    check("DATE BOUNDS: the two engines cut the same slice of a mailbox (3 ranges x 12 mailboxes x 5 words)", not bound_wrong, str(bound_wrong[:2]))
    sample = hits(boxes[0], "meeting", "opensearch")
    order = [(-m["score"], m["event_time"], m["message_id"]) for m in sample["messages"]]
    check("the answers are in order: best score first, ties oldest first; no body anywhere; every message has a score",
          order == sorted(order) and all("body" not in m and "score" in m for m in sample["messages"]) and sample["count"] > 0, f"{sample['count']} messages")
    check("every request over the whole run was signed", all(r["signed"] for r in fake.requests))
    server.shutdown()

print(f"\n{sum(RESULTS)} of {len(RESULTS)} checks passed")
raise SystemExit(0 if all(RESULTS) else 1)
