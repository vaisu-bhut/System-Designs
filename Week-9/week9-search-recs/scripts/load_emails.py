"""
load_emails: put the Week 8 emails into OpenSearch, so they can be searched.

    python3 scripts/load_emails.py path/to/emails.csv                 (the 5,000-email practice day, or the 500,000-email day500k)
    python3 scripts/load_emails.py day500k/emails.csv --limit 100000 --index emails

What it does, and why:
  * The mapping is EXPLICIT and "dynamic" is "strict": a field nobody declared is refused (Scenario A explains why that is a good idea).
  * The document id is the email's message_id, so the 50 duplicate deliveries of Week 8 replace themselves: 5,000 rows become 4,950 documents.
  * Only the first --body-chars characters of the body are indexed (default 2,000): a few bodies are 600 KB and would dominate the load time.
  * EVERY bulk response is checked for failures. The HTTP status alone says nothing about what happened to each document.
"""
import argparse
import csv
import os
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "scripts"))
from lib.mini_search import analyze            # noqa: E402
from os_client import OpenSearch, OpenSearchUnavailable   # noqa: E402

csv.field_size_limit(2**31 - 1)                  # the Week 8 gotcha: some bodies are 600 KB
KEYWORDS = ("invoice", "meeting", "newsletter")

MAPPING = {
    "settings": {"index": {"number_of_shards": 1, "number_of_replicas": 0}},      # one node: no replicas, so the index can be green
    "mappings": {
        "dynamic": "strict",
        "properties": {
            "message_id": {"type": "keyword"},
            "mailbox": {"type": "keyword"},
            "kind": {"type": "keyword"},
            "subject": {"type": "text"},
            "body": {"type": "text"},
            "hour": {"type": "integer"},
            "received_at": {"type": "date"},
        },
    },
}


def read_emails(path, body_chars=2000, limit=None):
    """Yields one search document per CSV row."""
    with open(path, newline="") as f:
        for n, row in enumerate(csv.DictReader(f)):
            if limit is not None and n >= limit:
                return
            first_word = analyze(row["subject"])[:1]
            yield {
                "message_id": row["message_id"],
                "mailbox": row["to"].split("@")[0],
                "kind": next((k for k in KEYWORDS if k in first_word), "other"),
                "subject": row["subject"],
                "body": row["body"][:body_chars],
                "hour": int(row["received_at"][11:13]),
                "received_at": row["received_at"],
            }


def load(client, path, index="emails", body_chars=2000, limit=None, batch=1000, recreate=True):
    if recreate:
        client.recreate_index(index, MAPPING)
    sent = failed = batches = 0
    first_failure = None
    pending = []
    t0 = time.time()

    def flush():
        nonlocal sent, failed, batches, first_failure
        result = client.bulk([({"index": {"_index": index, "_id": d["message_id"]}}, d) for d in pending])
        sent += len(pending); batches += 1; failed += len(result.failures)
        first_failure = first_failure or result.first_failure
        pending.clear()

    for doc in read_emails(path, body_chars, limit):
        pending.append(doc)
        if len(pending) >= batch:
            flush()
    if pending:
        flush()
    client.refresh(index)
    return {"rows_read": sent, "batches": batches, "failed": failed, "first_failure": first_failure,
            "documents_in_index": client.count(index), "seconds": round(time.time() - t0, 1)}


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("csv", help="the emails.csv written by engine A")
    p.add_argument("--index", default="emails")
    p.add_argument("--limit", type=int, default=None, help="load only the first N rows")
    p.add_argument("--body-chars", type=int, default=2000)
    p.add_argument("--batch", type=int, default=1000)
    p.add_argument("--keep", action="store_true", help="do not delete the index first")
    a = p.parse_args()
    client = OpenSearch()
    try:
        r = load(client, a.csv, a.index, a.body_chars, a.limit, a.batch, recreate=not a.keep)
    except OpenSearchUnavailable as err:
        print(err)
        return 2
    print(f"read {r['rows_read']:,} rows in {r['batches']} bulk requests, {r['seconds']} s")
    print(f"documents in the index '{a.index}': {r['documents_in_index']:,}   "
          f"(the difference, {r['rows_read'] - r['documents_in_index']:,}, is duplicate deliveries replacing themselves: same message_id, same document id)")
    if r["failed"]:
        print(f"WARNING: {r['failed']:,} documents FAILED to index. The first failure: {r['first_failure']}")
        return 1
    print("no bulk failures")
    return 0


if __name__ == "__main__":
    sys.exit(main())
