"""
Tests scripts/reindex.py (the BATCH path that rebuilds the search index from the mail table) on a DynamoDB emulator (moto) and a FAKE search domain.

  - what it does on a small table: a dry run, a real run, running twice, bad items, a domain that says "slow down", one that refuses for good, one that is down;
  - THE CLAIM at full scale: the practice day goes through ingest, delivery and the late handler to the real table; the LIVE path (the table's stream records
    through the Indexer Lambda) builds one index; reindex.py builds a SECOND from the table; the two must be IDENTICAL, document for document, and equal what
    the dataset says was delivered.

    ENGINE_A=/path/to/engine_a.py python3 tests/test_reindex.py        (needs: pip install "moto[dynamodb]"; ROWS=250 for a quick run)
The fake proves OUR code works; it proves nothing about the real domain.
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
    #  From here on: the reindex
    # =====================================================================================================================================
    import contextlib, io
    for _name in ("OPENSEARCH_URL", "OPENSEARCH_INDEX", "OPENSEARCH_REGION"): os.environ.pop(_name, None)         # nothing from the real stack in the shell
    sys.path.insert(0, os.path.join(HERE, "..", "scripts")); sys.path.insert(0, os.path.join(HERE, "..", "lambdas", "indexer")); sys.path.insert(0, HERE)
    from fake_search import make_fake_server
    from boto3.dynamodb.types import TypeSerializer
    import mail_doc, search_client
    import reindex
    server, fake = make_fake_server()
    URL = f"http://127.0.0.1:{server.server_address[1]}"
    os.environ["OPENSEARCH_URL"] = URL                      # the Indexer Lambda reads its domain from the environment
    indexer = load("indexer", "indexer")
    serializer = TypeSerializer()
    def typed(d): return {k: serializer.serialize(v) for k, v in d.items()}
    def rec(item, seq):
        return {"eventName": "INSERT", "dynamodb": {"Keys": typed({"mailbox": item["mailbox"], "sk": item["sk"]}), "SequenceNumber": str(seq), "NewImage": typed(item)}}
    def reset():
        fake.indices.clear(); fake.requests.clear(); fake.searches.clear(); fake.item_failures.clear(); fake.fail_next = 0; indexer._client = None
    def run(*argv, sleep=lambda s: None):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = reindex.main(["--endpoint", URL, *argv], sleep=sleep)
        return code, out.getvalue()
    def mail(mailbox, mid, subject, day=10, folder="inbox", lateness=None):
        when = datetime(2026, 11, day, 12, 0, 0, tzinfo=timezone.utc)
        item = delivery.build_item({"mailbox": mailbox, "message_id": mid, "from": "a@x", "subject": subject, "body": "b" * 3000, "received_at": when.isoformat(), "_event_dt": when},
                                   folder, when.replace(hour=0))
        if lateness is not None: item["lateness_seconds"] = Decimal(str(lateness))
        return item
    bulk_requests = lambda: sum(1 for r in fake.requests if r["path"] == "/_bulk")

    print("\nTHE SCRIPT ON A SMALL TABLE")
    ddb.create_table(TableName="small", KeySchema=[{"AttributeName": "mailbox", "KeyType": "HASH"}, {"AttributeName": "sk", "KeyType": "RANGE"}],
                     AttributeDefinitions=[{"AttributeName": "mailbox", "AttributeType": "S"}, {"AttributeName": "sk", "AttributeType": "S"}], BillingMode="PAY_PER_REQUEST")
    small_table = ddb.Table("small")
    small = [mail("user-002", f"m{i}@x", f"subject {i} invoice", day=9 + i % 3, folder="late" if i == 3 else "inbox", lateness=3600 if i == 3 else None) for i in range(7)]
    for it in small: small_table.put_item(Item=it)
    small_table.put_item(Item={"mailbox": "user-002", "sk": "#stats", "duplicates": 2})
    small_table.put_item(Item={"mailbox": "user-005", "sk": "#stats", "duplicates": 1})
    reset()
    code, text = run("--table", "small", "--index", "idx", "--dry-run")
    check("a DRY RUN scans and transforms and writes NOTHING: no index, no request to the domain, and says what it would do",
          code == 0 and not fake.requests and "7 mail, 2 '#stats' skipped" in text and "7 documents would be indexed" in text, text.strip().splitlines()[-1])
    code, text = run("--table", "small", "--index", "idx")
    docs = fake.indices["idx"]["docs"]
    check("a real run indexes the 7 mail items and skips the 2 stats items; the index count equals the table's mail count: OK",
          code == 0 and len(docs) == 7 and "the table holds 7 mail items: OK" in text, f"{len(docs)} documents")
    class NoSuchStack:
        def describe_stacks(self, StackName):
            from botocore.exceptions import ClientError
            raise ClientError({"Error": {"Code": "ValidationError", "Message": "does not exist"}}, "DescribeStacks")
    real_client, saved_url = boto3.client, os.environ.pop("OPENSEARCH_URL"); boto3.client = lambda service, **kw: NoSuchStack(); reset()
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        code_dry = reindex.main(["--table", "small", "--dry-run"])                 # no endpoint anywhere, and the stack has none
    boto3.client = real_client; os.environ["OPENSEARCH_URL"] = saved_url
    check("a DRY RUN needs no domain at all: it works before the search index exists, writes nothing, and shows the first document (without its body)",
          code_dry == 0 and not fake.requests and "7 documents would be indexed" in out.getvalue() and "the first document (body left out)" in out.getvalue() and "'body'" not in out.getvalue()
          and "(none: a dry run needs no domain)" in out.getvalue())
    check("the first line says WHERE the table is read from (DynamoDB at https://dynamodb.us-east-1.amazonaws.com) and where the index is written",
          out.getvalue().splitlines()[0].startswith("REINDEX  table small (DynamoDB at https://dynamodb.us-east-1.amazonaws.com) -> index week8-mail at (none") and "(DRY RUN: nothing is written)" in out.getvalue().splitlines()[0])
    check("an endpoint override that sends the reads to a local DynamoDB would show in that line, not hide",
          "DynamoDB at http://localhost:8000" in reindex.header("week8-mail", "http://localhost:8000", "i", "https://x", False) and "DRY RUN" not in reindex.header("t", "u", "i", "e", False)
          and "DRY RUN" in reindex.header("t", "u", "i", "e", True))
    reset(); run("--table", "small", "--index", "idx")
    import shutil, subprocess, tempfile
    flat = tempfile.mkdtemp(); shutil.copy(os.path.join(HERE, "..", "scripts", "reindex.py"), flat)
    alone = subprocess.run([sys.executable, "reindex.py", "--dry-run"], cwd=flat, capture_output=True, text=True, env={k: v for k, v in os.environ.items() if k != "PYTHONPATH"})
    check("run ALONE in a flat folder (the files downloaded without their folders), it says what is missing and where to run it, instead of a bare ImportError",
          alone.returncode != 0 and "FULL email-key folder" in alone.stderr and "lambdas/indexer" in alone.stderr and "Traceback" not in alone.stderr, alone.stderr.strip()[:70])
    check("the index was created with the Indexer's strict mapping", fake.indices["idx"]["mapping"] == search_client.MAPPING)
    check("the documents are EXACTLY what the Indexer's own transform makes of the items (the same function, imported)",
          docs == {mail_doc.doc_id(i): mail_doc.mail_to_doc(i) for i in small} and reindex.mail_to_doc is mail_doc.mail_to_doc and reindex.SearchClient is search_client.SearchClient)
    check("every request was signed", all(r["signed"] for r in fake.requests))
    before = json.dumps(docs, sort_keys=True)
    code, text = run("--table", "small", "--index", "idx")
    check("running it AGAIN changes nothing (idempotent) and still reports OK", code == 0 and json.dumps(fake.indices["idx"]["docs"], sort_keys=True) == before and "OK" in text)
    reset(); run("--table", "small", "--index", "idx2", "--batch", "3")
    check("--batch 3 sends 7 documents in 3 bulk requests", bulk_requests() == 3, f"{bulk_requests()} requests")

    print("\nBAD INPUT AND A MISBEHAVING DOMAIN")
    small_table.put_item(Item={"mailbox": "user-009", "sk": "2026-11-10T00:00:00+00:00#x", "subject": "no message id", "event_time": "2026-11-10T00:00:00+00:00", "folder": "inbox"})
    reset()
    code, text = run("--table", "small", "--index", "idx")
    check("an item that cannot become a document: named in the output, the rest indexed, exit code 1", code == 1 and len(fake.indices["idx"]["docs"]) == 7 and "bad item: user-009" in text and "message_id" in text)
    small_table.delete_item(Key={"mailbox": "user-009", "sk": "2026-11-10T00:00:00+00:00#x"})
    reset(); first = mail_doc.doc_id(small[2]); fake.item_failures[first] = (429, "es_rejected_execution_exception")
    sleeps = []
    def relieve(seconds): sleeps.append(seconds); fake.item_failures.clear()
    code, text = run("--table", "small", "--index", "idx", sleep=relieve)
    check("a document answered 429 is RETRIED after a backoff and then indexed: exit 0, one retry", code == 0 and len(fake.indices["idx"]["docs"]) == 7 and len(sleeps) == 1 and "1 retries" in text and 0 < sleeps[0] <= 1.0, f"slept {sleeps}")
    reset(); fake.item_failures[first] = (503, "unavailable_shards_exception"); sleeps = []
    code, text = run("--table", "small", "--index", "idx", sleep=lambda s: sleeps.append(s))
    check("a document that STAYS refused with 503: retried 4 times with growing pauses, then reported as still failing: exit 1, the other 6 indexed",
          code == 1 and len(fake.indices["idx"]["docs"]) == 6 and "still failing after every retry 1" in text and len(sleeps) == 4 and sleeps == sorted(sleeps), f"{len(sleeps)} pauses")
    reset(); fake.item_failures[first] = (400, "mapper_parsing_exception"); sleeps = []
    code, text = run("--table", "small", "--index", "idx", sleep=lambda s: sleeps.append(s))
    check("a document refused for good (400) is NOT retried and is named: exit 1", code == 1 and not sleeps and "refused for good 1" in text and "refused:" in text and "mapper_parsing_exception" in text)
    reset(); run("--table", "small", "--index", "idx")                                      # a complete, good index first
    fake.item_failures[first] = (503, "unavailable_shards_exception")
    code, text = run("--table", "small", "--index", "idx")
    check("a document that keeps failing fails the run EVEN WHEN the index already holds it (so the count still matches): exit 1",
          code == 1 and "still failing after every retry 1" in text and "the table holds 7 mail items: OK" in text)
    fake.item_failures[first] = (400, "mapper_parsing_exception")
    code, text = run("--table", "small", "--index", "idx")
    check("and so does a document refused for good, under the same conditions", code == 1 and "refused for good 1" in text and "the table holds 7 mail items: OK" in text)
    reset(); fake.fail_next = 1
    code, text = run("--table", "small", "--index", "idx")
    check("a domain that is down at the start: a clear STOPPED line, exit 1, no traceback", code == 1 and "STOPPED" in text and "cannot create the index" in text)
    reset(); sleeps = []
    original_bulk = search_client.SearchClient.bulk; calls = {"n": 0}
    def flaky(self, actions):
        calls["n"] += 1
        if calls["n"] <= 2: raise search_client.SearchError("the bulk request failed: 503")
        return original_bulk(self, actions)
    search_client.SearchClient.bulk = flaky
    code, text = run("--table", "small", "--index", "idx", sleep=lambda s: sleeps.append(s))
    search_client.SearchClient.bulk = original_bulk
    check("a whole bulk request that fails twice is sent again and gets through: exit 0, 2 retries", code == 0 and len(fake.indices["idx"]["docs"]) == 7 and len(sleeps) == 2 and "2 retries" in text)
    from botocore.exceptions import ClientError
    class NoSuchStack:
        def describe_stacks(self, StackName): raise ClientError({"Error": {"Code": "ValidationError", "Message": f"Stack with id {StackName} does not exist"}}, "DescribeStacks")
    class OneStack:
        def describe_stacks(self, StackName): return {"Stacks": [{"Outputs": [{"OutputKey": "SearchEndpoint", "OutputValue": URL}, {"OutputKey": "SearchIndex", "OutputValue": "from-the-stack"}]}]}
    real_client, saved_url = boto3.client, os.environ.pop("OPENSEARCH_URL")           # hidden for these two checks: the point is that the address comes from the STACK
    boto3.client = lambda service, **kw: NoSuchStack()
    missing = reindex.stack_output("no-such-stack", "us-east-1", "SearchEndpoint")
    out = io.StringIO()
    try:
        with contextlib.redirect_stdout(out):
            reindex.main(["--table", "small", "--index", "idx", "--stack", "no-such-stack"]); named = False
    except SystemExit as e:
        named = "no domain address" in str(e) and "SearchEndpoint" in str(e)
    boto3.client = lambda service, **kw: OneStack()
    found = reindex.stack_output("any", "us-east-1", "SearchEndpoint")
    reset()
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        code = reindex.main(["--table", "small", "--stack", "any"])                      # no --endpoint, no --index: both come from the stack's outputs
    boto3.client = real_client
    os.environ["OPENSEARCH_URL"] = saved_url
    check("a stack that does not exist gives None, and with no endpoint a message that says what to do, not a traceback", missing is None and named)
    check("with no --endpoint and no --index, both come from the stack's outputs (SearchEndpoint, SearchIndex)", found == URL and code == 0 and "from-the-stack" in fake.indices and len(fake.indices["from-the-stack"]["docs"]) == 7)

    print("\nTHE COMPARISON")
    reset()
    live = [rec(it, n) for n, it in enumerate(small)]
    indexer.lambda_handler({"Records": live}, None)
    code, text = run("--table", "small", "--index", "rebuild", "--compare", "week8-mail")
    check("an index rebuilt from the table is IDENTICAL to the one the stream built: COMPARE says so, exit 0", code == 0 and "IDENTICAL, document for document" in text, text.strip().splitlines()[-1][:90])
    live_docs = fake.indices["week8-mail"]["docs"]
    gone = next(iter(live_docs)); del live_docs[gone]
    changed = sorted(live_docs)[0]; live_docs[changed] = {**live_docs[changed], "subject": "tampered"}
    live_docs["user-002|extra"] = dict(next(iter(live_docs.values())))
    code, text = run("--table", "small", "--index", "rebuild", "--compare", "week8-mail")
    check("with one document missing, one changed and one extra in the live index, COMPARE counts each and exits 1",
          code == 1 and "DIFFERENT: 1 only in rebuild, 1 only in week8-mail, 1 with different content" in text, [l for l in text.splitlines() if "COMPARE" in l][0][-75:])
    code, text = run("--table", "small", "--index", "week8-mail")
    check("reindexing INTO that damaged index repairs the missing and the changed document, but the extra one stays: the count check says DIFFERENT and the exit code is 1 (it does not pretend)",
          code == 1 and "DIFFERENT" in text and "the table holds 7 mail items" in text and len(live_docs) == 8 and live_docs[changed]["subject"] != "tampered")

    print("\nTHE CLAIM AT FULL SCALE (the real table of the practice day)")
    table_items, kwargs = [], {}
    while True:
        page = ddb.Table("mail").scan(**kwargs)
        table_items += page["Items"]
        if "LastEvaluatedKey" not in page: break
        kwargs["ExclusiveStartKey"] = page["LastEvaluatedKey"]
    mail_items = [i for i in table_items if mail_doc.is_mail_item(i)]
    reset()
    records = [rec(it, n) for n, it in enumerate(table_items)]                           # the stats items ride along on the stream, as they would
    for start in range(0, len(records), 100): indexer.lambda_handler({"Records": records[start:start + 100]}, None)
    expected_delivered = sum(len(v) for v in by_box.values())
    check("the LIVE path indexed exactly the delivered mail", len(fake.indices["week8-mail"]["docs"]) == len(mail_items) == expected_delivered, f"{len(mail_items):,} documents")
    code, text = run("--table", "mail", "--index", "rebuild", "--compare", "week8-mail")
    summary = [l.strip() for l in text.splitlines() if l.strip().startswith(("scanned", "indexed", "the index now", "COMPARE"))]
    check("reindex.py rebuilt the index from the table: its count equals the table's mail count and the dataset's delivered count", code == 0 and f"the table holds {expected_delivered:,} mail items: OK" in text, summary[2][:100])
    check("THE DATAFLOW CLAIM: the index rebuilt in BATCH is IDENTICAL, document for document, to the one the stream built LIVE", "IDENTICAL, document for document" in text and
          fake.indices["rebuild"]["docs"] == fake.indices["week8-mail"]["docs"], summary[3][:95])
    code, text = run("--table", "mail", "--index", "week8-mail", "--compare", "rebuild")
    check("reindexing INTO the live index leaves it unchanged (idempotent at full scale)", code == 0 and "IDENTICAL" in text and len(fake.indices["week8-mail"]["docs"]) == expected_delivered)
    check("every request over the whole run was signed", all(r["signed"] for r in fake.requests))
    server.shutdown()

print(f"\n{sum(RESULTS)} of {len(RESULTS)} checks passed")
raise SystemExit(0 if all(RESULTS) else 1)
