"""
it_search: the INTEGRATION script for the search index. Run it against a REAL OpenSearch: the Docker container of the Week 9 README.
It runs the real Indexer and Reader handlers against that node and checks what the offline tests can only ASSUME about OpenSearch.

    docker run -d --name opensearch -p 9200:9200 -p 9600:9600 -e "discovery.type=single-node" -e "DISABLE_SECURITY_PLUGIN=true" \\
               -e "OPENSEARCH_JAVA_OPTS=-Xms1g -Xmx1g" opensearchproject/opensearch:3.9.0          (the Week 9 command; use the tag that gave you 3.9.0)
    python3 tests/it_search.py                                     (the node at http://localhost:9200)
    python3 tests/it_search.py --csv path/to/emails.csv            (also: the practice day through the real handlers, 50 mailboxes x 8 words)

  PASS      the node did what the code assumes it does
  FAIL      the node did something else: the code (or this script) needs correcting; read the detail
  OBSERVED  a measurement to read, not a yes or no (the analyzer's tokens, the index refresh delay, how far real BM25 scores drift from the textbook)

SAFETY. It talks to a LOCAL node only (localhost, 127.0.0.1), unless you pass --allow-remote. It creates indexes whose names start with it8_ and
deletes exactly those at the end (--keep leaves them). It never touches any other index. The requests are SIGNED with dummy credentials (a node
with security off ignores them), so no AWS account is involved. At the bottom it prints a block to paste back.
A PASS against the stand-in server in tests/fake_search.py means NOTHING about OpenSearch: only a real node counts.
Needs: boto3 (pip install boto3). The --csv part also needs the practice day's emails.csv.
"""
import argparse
import csv
import importlib.util
import json
import math
import os
import re
import statistics
import sys
import time
import urllib.parse
from datetime import datetime, timezone
from decimal import Decimal

csv.field_size_limit(2**31 - 1)
HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.join(HERE, "..")
sys.path.insert(0, os.path.join(ROOT, "lambdas", "indexer"))
sys.path.insert(0, os.path.join(ROOT, "scripts"))
DOCKER = ('docker run -d --name opensearch -p 9200:9200 -p 9600:9600 -e "discovery.type=single-node" -e "DISABLE_SECURITY_PLUGIN=true" '
          '-e "OPENSEARCH_JAVA_OPTS=-Xms1g -Xmx1g" opensearchproject/opensearch:3.9.0')
ROWS, CREATED = [], []


def report(status, name, detail=""):
    ROWS.append((status, name, detail))
    print(f"[{status:8}] {name}" + (f"\n           {detail}" if detail else ""), flush=True)


def check(name, ok, detail=""):
    """PASS or FAIL. The detail is always shown for a FAIL (that is what you need to read) and for a PASS only when it is short."""
    shown = str(detail) if (not ok or (len(str(detail)) <= 90 and str(detail) not in ("{}", "[]", "()", "None"))) else ""
    report("PASS" if ok else "FAIL", name, shown)


def observed(name, detail=""):
    report("OBSERVED", name, detail)


def tokens(text):
    return re.findall(r"[a-z0-9]+", text.lower())


def textbook_bm25(docs, term, doc_tokens):
    """Textbook BM25 (k1 1.2, b 0.75) with Lucene's idf, over docs = the token lists of every document of the index."""
    n_docs, avgdl = len(docs), sum(len(d) for d in docs) / len(docs)
    holding = sum(1 for d in docs if term in d)
    idf = math.log(1 + (n_docs - holding + 0.5) / (holding + 0.5))
    tf = doc_tokens.count(term)
    return idf * tf * 2.2 / (tf + 1.2 * (0.25 + 0.75 * len(doc_tokens) / avgdl))


class Rig:
    """The real handlers, pointed at the node under test."""
    def __init__(self, endpoint):
        from boto3.dynamodb.types import TypeSerializer
        from search_client import SearchClient
        self.endpoint, self.serializer, self.SearchClient = endpoint, TypeSerializer(), SearchClient
        self.delivery = self._load("window_aggregator")
        self.indexer = self._load("indexer")
        self.reader = self._load("reader")
        sys.path.insert(0, os.path.join(ROOT, "lambdas", "reader"))

    def _load(self, folder):
        spec = importlib.util.spec_from_file_location(f"it_{folder}", os.path.join(ROOT, "lambdas", folder, "handler.py"))
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module

    def client(self, index):
        return self.SearchClient(self.endpoint, index)

    def new_index(self, label):
        name = f"it8_{self.stamp}_{label}"
        CREATED.append(name)
        return name

    def item(self, mailbox, mid, subject, day=10, hour=12, folder="inbox", lateness=None, body="secret body"):
        when = datetime(2026, 11, day, hour, 0, 0, tzinfo=timezone.utc)
        built = self.delivery.build_item({"mailbox": mailbox, "message_id": mid, "from": "a@x", "subject": subject, "body": body, "received_at": when.isoformat(),
                                          "_event_dt": when}, folder, when.replace(hour=0))
        if lateness is not None:
            built["lateness_seconds"] = Decimal(str(lateness))
        return built

    def typed(self, d):
        return {k: self.serializer.serialize(v) for k, v in d.items()}

    def index_items(self, index, items, name="INSERT"):
        """Through the REAL Indexer handler, as stream records, a hundred at a time."""
        self.indexer.INDEX, self.indexer._client = index, None
        records = [{"eventName": name, "dynamodb": {"Keys": self.typed({"mailbox": it["mailbox"], "sk": it["sk"]}), "SequenceNumber": str(n),
                                                    "NewImage": self.typed(it)}} for n, it in enumerate(items)]
        failures = []
        for start in range(0, len(records), 100):
            failures += self.indexer.lambda_handler({"Records": records[start:start + 100]}, None)["batchItemFailures"]
        self.client(index).refresh()
        return failures

    def read(self, index, **params):
        """Through the REAL Reader handler."""
        self.reader.OPENSEARCH_INDEX, self.reader._search_client = index, None
        response = self.reader.lambda_handler({"resource": "/search", "queryStringParameters": params}, None)
        return response["statusCode"], json.loads(response["body"])


def safe(fn, *args):
    try:
        fn(*args)
    except Exception as exc:                                       # a crash is a FAIL with its reason, never a silent stop
        report("FAIL", fn.__name__, f"{type(exc).__name__}: {exc}")


def cluster(rig):
    status, info = rig.client("x").request("GET", "/")
    check("the node answers a SIGNED request (dummy credentials, security off)", status == 200 and "version" in info, f"HTTP {status}")
    version = info.get("version", {})
    observed("the node", f"{version.get('distribution', '?')} {version.get('number', '?')}, Lucene {version.get('lucene_version', '?')}")


def mapping(rig):
    from search_client import MAPPING
    idx = rig.new_index("mapping")
    client = rig.client(idx)
    client.ensure_index()
    _, got = client.request("GET", f"/{idx}/_mapping")
    mappings = got[idx]["mappings"]
    wanted = MAPPING["mappings"]["properties"]
    wrong = {name: (mappings.get("properties", {}).get(name, {}).get("type"), spec["type"]) for name, spec in wanted.items() if mappings.get("properties", {}).get(name, {}).get("type") != spec["type"]}
    check("the index was created with OUR mapping: every field has the type we declared", not wrong, str(wrong))
    check("the mapping is STRICT (an undeclared field is refused)", mappings.get("dynamic") == "strict", f"dynamic = {mappings.get('dynamic')!r}")
    _, settings = client.request("GET", f"/{idx}/_settings")
    flat = settings[idx]["settings"]["index"]
    check("one shard and no replicas (so a single node stays green)", flat.get("number_of_shards") == "1" and flat.get("number_of_replicas") == "0", str({k: flat.get(k) for k in ("number_of_shards", "number_of_replicas")}))
    status, health = client.request("GET", f"/_cluster/health/{idx}")
    observed("the index's health", health.get("status", f"HTTP {status}") if isinstance(health, dict) else str(health))
    first = client.bulk([("index", "a|1", {"mailbox": "a", "sk": "1", "message_id": "1", "subject": "ok", "folder": "inbox", "event_time": "x", "folders": []})])
    again = client.bulk([("index", "a|1", {"mailbox": "a", "sk": "1", "message_id": "1", "subject": "ok again", "folder": "inbox", "event_time": "x", "folders": []})])
    check("the same id twice: created (201) then replaced (200): a redelivery overwrites, never duplicates", first[0][0] == 201 and again[0][0] == 200 and client.count() == 1, f"{first[0][0]} then {again[0][0]}")
    deleted = client.bulk([("delete", "a|1", None), ("delete", "a|1", None)])
    check("a delete of a document that is gone answers 404 inside a 200 bulk, which the Indexer counts as success", deleted[0][0] == 200 and deleted[1][0] == 404, f"{deleted[0][0]} then {deleted[1][0]}")


def strict(rig):
    idx = rig.new_index("strict")
    client = rig.client(idx)
    client.ensure_index()
    good = {"mailbox": "u", "sk": "1", "message_id": "1", "subject": "fine", "folder": "inbox", "event_time": "x", "folders": []}
    results = client.bulk([("index", "good", good), ("index", "bad", {**good, "surprise": "an undeclared field"})])
    check("a bulk of one good and one bad document: the good one is created (201)", results[0][0] == 201, str(results[0]))
    check("the document with an undeclared field is refused with 400 strict_dynamic_mapping_exception, inside an HTTP 200 (hence every item is read)",
          results[1] == (400, "strict_dynamic_mapping_exception"), str(results[1]))


def analyzer(rig):
    idx = rig.new_index("analyzer")
    client = rig.client(idx)
    client.ensure_index()
    _, ans = client.request("POST", f"/{idx}/_analyze", {"field": "subject", "text": "Invoice-2026 Reports: Newsletter"})
    got = [t["token"] for t in ans.get("tokens", [])]
    check("the analyzer lowercases and splits on hyphens and punctuation, and does NOT stem ('reports' stays 'reports')", got == ["invoice", "2026", "reports", "newsletter"], str(got))
    _, ans = client.request("POST", f"/{idx}/_analyze", {"field": "subject", "text": "newsletter letter"})
    got = [t["token"] for t in ans.get("tokens", [])]
    check("'letter' and 'newsletter' are different tokens, so a whole-word search for 'letter' cannot find 'newsletter'", got == ["newsletter", "letter"], str(got))
    _, ans = client.request("POST", f"/{idx}/_analyze", {"field": "subject", "text": "river's driver_stable e-mail"})
    observed("tokens of \"river's driver_stable e-mail\" (the edge cases of the word rules)", str([t["token"] for t in ans.get("tokens", [])]))


SMALL = lambda rig: [rig.item("user-002", "m1", "Invoice report March", 10), rig.item("user-002", "m2", "monthly reports", 10), rig.item("user-002", "m3", "REPORT final", 11),
                     rig.item("user-002", "m4", "newsletter letter from the river", 12), rig.item("user-002", "m5", "newsletter only", 12),
                     rig.item("user-002", "m6", "invoice late notice", 9, folder="late", lateness=3600), rig.item("user-005", "m7", "report for another mailbox", 10)] + \
                    [rig.item("dates", f"d{n}", "alpha", day=8 + n) for n in range(5)]


def semantics(rig):
    idx = rig.new_index("small")
    items = SMALL(rig)
    check("the real Indexer handler indexes the hand-made mailbox with no failure", rig.index_items(idx, items) == [], f"{len(items)} items")
    ids = lambda body: sorted(m["message_id"] for m in body["messages"])
    status, body = rig.read(idx, mailbox="user-002", q="report")
    check("WHOLE WORD: 'report' finds m1 and m3, not 'reports' (m2), not another mailbox's mail", status == 200 and ids(body) == ["m1", "m3"] and body["total"] == 2 and body["engine"] == "opensearch", str(ids(body)))
    check("case-insensitive both ways", ids(rig.read(idx, mailbox="user-002", q="REPORT")[1]) == ["m1", "m3"] and ids(rig.read(idx, mailbox="user-002", q="Report")[1]) == ["m1", "m3"])
    check("'letter' finds m4 but NOT m5 ('newsletter'): the real analyzer, not a substring", ids(rig.read(idx, mailbox="user-002", q="letter")[1]) == ["m4"])
    check("several words: every one must be present ('invoice report' finds only m1)", ids(rig.read(idx, mailbox="user-002", q="invoice report")[1]) == ["m1"])
    late = rig.read(idx, mailbox="user-002", q="invoice late")[1]
    check("a late message carries lateness_seconds 3600.0 and folder late", ids(late) == ["m6"] and late["messages"][0].get("lateness_seconds") == 3600.0 and late["messages"][0]["folder"] == "late")
    first = body["messages"][0]
    check("the message has the contract's fields plus a score, and no body", set(first) == {"message_id", "from", "subject", "event_time", "received_at", "folder", "folders", "body_chars", "score"}, str(sorted(first)))
    days = lambda **kw: sorted(i[-1] for i in ids(rig.read(idx, mailbox="dates", q="alpha", **kw)[1]))
    check("DATE BOUNDS on the keyword sk: no bounds gives all five days", days() == ["0", "1", "2", "3", "4"])
    check("from=2026-11-10 gives days 10, 11, 12", days(**{"from": "2026-11-10"}) == ["2", "3", "4"])
    check("to=2026-11-10 gives days 8, 9, 10 (the whole day is included)", days(to="2026-11-10") == ["0", "1", "2"])
    check("from=to=2026-11-10 gives just that day", days(**{"from": "2026-11-10", "to": "2026-11-10"}) == ["2"])
    check("from=2026-11-10T13 leaves out the noon mail of the 10th", days(**{"from": "2026-11-10T13"}) == ["3", "4"])
    rig.reader.MAX_HITS = 1
    _, short = rig.read(idx, mailbox="user-002", q="report")
    rig.reader.MAX_HITS = 10_000
    check("a window smaller than the matches: count 1, the TRUE total 2 (track_total_hits), truncated", short["count"] == 1 and short["total"] == 2 and short.get("truncated") is True, str({k: short[k] for k in ("count", "total")}))
    status, nobody = rig.read(idx, mailbox="nobody", q="report")
    check("an unknown mailbox is an empty list (200)", status == 200 and nobody["count"] == 0)
    status, absent = rig.read("it8_does_not_exist", mailbox="user-002", q="report")
    check("a missing index is an empty list (200), through the error text the Reader looks for", status == 200 and absent["count"] == 0, f"HTTP {status}")
    try:
        rig.client("it8_does_not_exist").search({"query": {"match_all": {}}})
        text = "(no error)"
    except Exception as exc:
        text = str(exc)
    check("the real error for a missing index contains 'index_not_found_exception' (the Reader depends on that exact text)", "index_not_found_exception" in text, text[:100])


def roundtrip(rig):
    from mail_doc import doc_id, mail_to_doc
    from reindex import compare, fetch_all
    items = SMALL(rig)
    live, built = rig.new_index("live"), rig.new_index("built")
    rig.index_items(live, items)
    client = rig.client(built)
    client.ensure_index()
    docs = {doc_id(it): mail_to_doc(it) for it in items}
    client.bulk([("index", i, d) for i, d in docs.items()])
    client.refresh()
    read_live = fetch_all(rig.client(live))
    check("a document read back from the index equals the document sent: _source is returned exactly (lateness 3600.0 included)", read_live == docs)
    check("reindex.compare says the index built by the stream path and the one built by the batch path are IDENTICAL", compare(read_live, fetch_all(client)) == ([], [], []))
    c = rig.client(live)
    check("a search window of 10,000 is accepted", c.search({"size": 10000, "query": {"match_all": {}}})["hits"]["total"]["value"] == len(items))
    try:
        c.search({"size": 10001, "query": {"match_all": {}}})
        text = "(accepted)"
    except Exception as exc:
        text = str(exc)
    check("a window of 10,001 is refused (this is why the Reader asks for at most 10,000)", "400" in text, text[:130])
    observed("the refusal of a window of 10,001", text[:220])


def refresh(rig):
    idx = rig.new_index("refresh")
    client = rig.client(idx)
    client.ensure_index()
    times = []
    for n in range(5):
        document = {"mailbox": "r", "sk": f"{n}", "message_id": f"r{n}", "subject": f"fresh{n}", "folder": "inbox", "event_time": "x", "folders": []}
        started = time.perf_counter()
        client.bulk([("index", f"r|{n}", document)])
        waited = None
        while time.perf_counter() - started < 10:
            if client.search({"size": 1, "query": {"bool": {"filter": [{"term": {"message_id": f"r{n}"}}]}}})["hits"]["total"]["value"]:
                waited = time.perf_counter() - started
                break
            time.sleep(0.05)
        times.append(waited)
        time.sleep(0.3)
    done = [t for t in times if t is not None]
    observed("how long after the bulk returns a new document can be SEARCHED (5 trials, no explicit refresh): the index's own share of the freshness delay",
             f"min {min(done):.2f} s  median {statistics.median(done):.2f} s  max {max(done):.2f} s" if done else "never within 10 s")
    check("every document became searchable within 5 seconds without a refresh", len(done) == 5 and max(done) <= 5.0)


def bm25(rig):
    idx = rig.new_index("bm25")
    fillers = ["alpha beta gamma", "delta epsilon", "zeta eta theta iota", "kappa lambda", "mu nu xi omicron pi", "rho sigma", "tau upsilon phi", "chi psi omega", "orange plum fig"]
    items = ([rig.item("bm", "A", "lantern"), rig.item("bm", "B", "lantern lantern winter"), rig.item("bm", "C", "balance quiet lantern")] +
             [rig.item("bm", f"f{n}", text, day=11) for n, text in enumerate(fillers)] +
             [rig.item("bm", "T1", "zebra crossing", day=9), rig.item("bm", "T2", "zebra crossing", day=11)])
    rig.index_items(idx, items)
    status, body = rig.read(idx, mailbox="bm", q="lantern")
    score = {m["message_id"]: m["score"] for m in body["messages"]}
    order = [m["message_id"] for m in body["messages"]]
    check("BM25 on the real node: a SHORTER subject with the same term count scores higher (A 'lantern' above C 'balance quiet lantern')", score.get("A", 0) > score.get("C", 1), str(score))
    check("BM25 on the real node: MORE occurrences at equal length score higher (B 'lantern lantern winter' above C)", score.get("B", 0) > score.get("C", 1), str(score))
    check("the Reader's answer is in non-increasing score order", [m["score"] for m in body["messages"]] == sorted((m["score"] for m in body["messages"]), reverse=True), str(order))
    _, ties = rig.read(idx, mailbox="bm", q="zebra")
    check("equal scores are broken by the sort key, the OLDER message first (T1 of the 9th before T2 of the 11th)", [m["message_id"] for m in ties["messages"]] == ["T1", "T2"] and ties["messages"][0]["score"] == ties["messages"][1]["score"], str([(m["message_id"], m["score"]) for m in ties["messages"]]))
    corpus = [tokens(it["subject"]) for it in items]
    drift = {m["message_id"]: abs(m["score"] - textbook_bm25(corpus, "lantern", tokens(next(i["subject"] for i in items if i["message_id"] == m["message_id"])))) /
             textbook_bm25(corpus, "lantern", tokens(next(i["subject"] for i in items if i["message_id"] == m["message_id"]))) for m in body["messages"]}
    observed("how far the real scores drift from the textbook formula (relative, per document)", ", ".join(f"{k} {v:.2%}" for k, v in sorted(drift.items())) + f"   (largest {max(drift.values()):.2%})")
    observed("the real scores", ", ".join(f"{k} {v:.4f}" for k, v in sorted(score.items())))


def scale(rig, path):
    idx = rig.new_index("scale")
    rows = list(csv.DictReader(open(path, newline="", encoding="utf-8")))
    items, seen = [], set()
    for r in rows:
        try:
            when = rig.delivery._parse_event_time(r["date"])
        except rig.delivery.BadRecord:
            continue
        key = (r["to"], r["message_id"])
        if key in seen or len(r["body"]) > 200_000:
            continue
        seen.add(key)
        items.append(rig.delivery.build_item({"mailbox": r["to"].split("@")[0], "message_id": r["message_id"], "from": r["sender"], "subject": r["subject"], "body": r["body"],
                                              "received_at": r["received_at"], "_event_dt": when}, "inbox", when.replace(hour=0, minute=0, second=0)))
    started = time.perf_counter()
    failures = rig.index_items(idx, items)
    seconds = time.perf_counter() - started
    check(f"the real Indexer handler indexed {len(items):,} items of the practice day with no failure", not failures, f"{seconds:.1f} s, {len(items) / seconds:,.0f} documents a second")
    count = rig.client(idx).count()
    check("the index holds exactly that many documents", count == len(items), f"{count:,} against {len(items):,}")
    by_box = {}
    for it in items:
        by_box.setdefault(it["mailbox"], []).append(it)
    class_words, inner_words = ("report", "invoice", "lantern", "meeting", "newsletter"), ("letter", "river", "table")
    wrong, totals = [], {w: [0, 0] for w in inner_words}
    for box, mails in sorted(by_box.items()):
        for word in class_words + inner_words:
            expected = {m["message_id"] for m in mails if word in tokens(m["subject"])}
            status, body = rig.read(idx, mailbox=box, q=word)
            if status != 200 or {m["message_id"] for m in body["messages"]} != expected or body["total"] != len(expected):
                wrong.append((box, word, len(expected), body.get("total")))
            if word in totals:
                totals[word][0] += len(expected)
                totals[word][1] += sum(1 for m in mails if word in m["subject"].lower())
    check(f"{len(by_box)} mailboxes x {len(class_words) + len(inner_words)} words ({len(by_box) * 8} searches through the real Reader): every answer is exactly the whole-word set computed from the data", not wrong, str(wrong[:3]))
    observed("whole word against SUBSTRING on this data, over every mailbox (the substring search is what the DynamoDB path does)", ", ".join(f"{w}: {a} whole-word / {b} substring" for w, (a, b) in totals.items()))


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--endpoint", default="http://localhost:9200", help="the node under test (default http://localhost:9200)")
    ap.add_argument("--csv", help="the practice day's emails.csv: adds the scale section")
    ap.add_argument("--keep", action="store_true", help="do not delete the it8_ indexes at the end")
    ap.add_argument("--allow-remote", action="store_true", help="allow an endpoint that is not on this machine (the script creates and deletes it8_ indexes there)")
    args = ap.parse_args(argv)
    host = urllib.parse.urlparse(args.endpoint).hostname
    if host not in ("localhost", "127.0.0.1", "::1") and not args.allow_remote:
        print(f"REFUSED: {args.endpoint} is not on this machine. This script creates and deletes indexes; point it at the Docker container, or pass --allow-remote if you mean it.")
        return 2
    if host in ("localhost", "127.0.0.1", "::1"):
        for name, value in (("AWS_ACCESS_KEY_ID", "local"), ("AWS_SECRET_ACCESS_KEY", "local"), ("AWS_SESSION_TOKEN", "local")):
            os.environ.setdefault(name, value)                                   # dummy: a node with security off ignores the signature
    for name, value in (("MAIL_TABLE", "t"), ("WATERMARK_TABLE", "w"), ("QUARANTINE_TABLE", "q"), ("LATE_QUEUE_URL", "q"), ("WINDOW_SIZE_SECONDS", "86400"), ("GRACE_PERIOD_SECONDS", "3600")):
        os.environ[name] = value                                                  # only so that the handlers can be imported: nothing here uses them
    os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")
    os.environ["OPENSEARCH_URL"], os.environ["OPENSEARCH_INDEX"] = args.endpoint, "it8_unused"
    try:
        import boto3  # noqa: F401
    except ImportError:
        print("this script needs boto3: pip install boto3")
        return 2
    rig = Rig(args.endpoint)
    rig.stamp = int(time.time())
    from search_client import SearchError
    try:
        rig.client("x").request("GET", "/")
    except SearchError as exc:
        print(f"cannot reach a node at {args.endpoint}: {exc}\nStart the Week 9 container first:\n  {DOCKER}\nand wait about 30 seconds for it to come up.")
        return 2
    print(f"IT SEARCH  against {args.endpoint}\n")
    for section in (cluster, mapping, strict, analyzer, semantics, roundtrip, refresh, bm25):
        safe(section, rig)
    if args.csv:
        safe(scale, rig, args.csv)
    else:
        print("[SKIPPED ] the practice day at scale (give --csv path/to/emails.csv to run it)")
    if args.keep:
        print(f"\nkept: {', '.join(CREATED)}")
    else:
        client = rig.client("x")
        for name in CREATED:
            client.request("DELETE", "/" + urllib.parse.quote(name, safe=""))
        left = [n for n in CREATED if client.request("GET", "/" + urllib.parse.quote(n, safe=""))[0] != 404]
        check("every it8_ index created here was deleted, and nothing else was touched", not left, str(left))
    counts = {s: sum(1 for r in ROWS if r[0] == s) for s in ("PASS", "FAIL", "OBSERVED")}
    print("\n=== PASTE THIS BACK " + "=" * 50)
    print(f"{counts['PASS']} PASS, {counts['FAIL']} FAIL, {counts['OBSERVED']} OBSERVED")
    for status, name, detail in ROWS:
        if status != "PASS":
            print(f"[{status}] {name}" + (f"\n    {detail}" if detail else ""))
    print("=" * 70)
    return 1 if counts["FAIL"] else 0


if __name__ == "__main__":
    sys.exit(main())
