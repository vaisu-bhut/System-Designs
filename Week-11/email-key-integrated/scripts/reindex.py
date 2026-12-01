#!/usr/bin/env python3
"""
reindex: rebuild the search index from the mail table. This is the BATCH path; the Indexer Lambda (fed by the table's stream) is the LIVE path.

    python3 scripts/reindex.py                                  scan the table, index every mail item into the stack's index (the stack's outputs say where)
    python3 scripts/reindex.py --dry-run                        scan and transform only; write nothing (needs no domain: it works BEFORE the search index is deployed,
                                                                and shows a sample document, so the transform can be checked on the real table first)
    python3 scripts/reindex.py --index week8-mail-rebuild --compare week8-mail
                                                                build a SECOND index from the table and compare it, document by document, with the live one

WHY IT EXISTS. The stream only carries changes made after it was switched on, so mail already in the table is not in the index until this runs.
And it is the proof of the Dataflow claim: the index the stream built and the index rebuilt from the table must be IDENTICAL. That holds because both
paths use the very same functions: this script imports the Indexer's own mail_doc.py (the transform) and search_client.py (the signed client).

Safe to run again and again: a document's id is the item's own key, so writing it twice changes nothing. It reads the table with a consistent scan
(a few MB at lab scale) and writes to the domain in bulk requests of --batch documents, retrying the ones the domain answers 429 or 5xx for.
The "#stats" items (counters, one per mailbox) are not mail and are skipped, exactly as the Indexer skips them.

Needs: boto3 (pip install boto3) and AWS credentials that may read the table and write to the domain.
Exit code: 0 when everything was indexed and every check passed; 1 otherwise.
"""
import argparse
import os
import random
import re
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "lambdas", "indexer"))        # the SAME transform and client as the Indexer Lambda
try:
    from mail_doc import BadItem, doc_id, is_mail_item, mail_to_doc      # noqa: E402
    from search_client import SearchClient, SearchError                  # noqa: E402
except ImportError:
    sys.exit("reindex.py shares code with the Indexer Lambda, so it must run inside the FULL email-key folder, with scripts/ next to lambdas/indexer/ "
             "(it looks for ../lambdas/indexer/mail_doc.py and search_client.py). Unzip email-key-with-search.zip and run it from there, as: python3 scripts/reindex.py")

WINDOW = 10_000                                                           # the most documents one search returns (OpenSearch's default window)


def stack_output(stack, region, key):
    """One output of a stack, or None when the stack (or the output) cannot be read. When it cannot, ONE line says why (no credentials, no network,
    a stack that does not exist, no permission), so that the message that follows ("no domain address") is not a mystery."""
    import boto3
    from botocore.exceptions import BotoCoreError, ClientError
    try:
        outputs = boto3.client("cloudformation", region_name=region).describe_stacks(StackName=stack)["Stacks"][0].get("Outputs", [])
    except (ClientError, BotoCoreError) as exc:
        print(f"  (could not read the outputs of the stack {stack}: {type(exc).__name__}: {str(exc)[:110]})", file=sys.stderr)
        return None
    return next((o["OutputValue"] for o in outputs if o["OutputKey"] == key), None)


def header(table_name, dynamodb_url, index, endpoint, dry_run):
    """The first line of the output: where it READS from and where it WRITES to, so nobody has to guess (an endpoint override in the shell could
    send the table reads somewhere other than AWS)."""
    return f"REINDEX  table {table_name} (DynamoDB at {dynamodb_url}) -> index {index} at {endpoint}" + ("   (DRY RUN: nothing is written)" if dry_run else "")


def scan_pages(table):
    """The table, a page at a time (a page is at most 1 MB read). A consistent scan: it sees every write that finished before it began."""
    kwargs = {"ConsistentRead": True}
    while True:
        page = table.scan(**kwargs)
        yield page["Items"]
        if "LastEvaluatedKey" not in page:
            return
        kwargs["ExclusiveStartKey"] = page["LastEvaluatedKey"]


def send(client, actions, sleep, attempts=5):
    """Send one bulk request and keep sending what the domain could not take yet. Returns (indexed, refused, still_failing, retries):
    refused are the documents the domain refused for good (a 4xx: retrying cannot fix it), still_failing those still refused with a 429 or 5xx after
    every attempt (or never sent because the whole request kept failing)."""
    pending, indexed, refused, retries = list(actions), 0, [], 0
    for attempt in range(attempts):
        try:
            results = client.bulk(pending)
        except SearchError:
            results = None                                                # the whole request failed: send the same batch again
        again = []
        if results is None:
            again = pending
        else:
            for action, (status, error) in zip(pending, results):
                if status in (200, 201):
                    indexed += 1
                elif status == 429 or status >= 500:
                    again.append(action)
                else:
                    refused.append((action[1], status, error))
        pending = again
        if not pending:
            break
        if attempt < attempts - 1:
            retries += 1
            sleep(min(30.0, 0.5 * 2 ** attempt) * random.uniform(0.5, 1.0))          # backoff with jitter
    return indexed, refused, pending, retries


def fetch_all(client):
    """Every document of an index, as {id: source}. Up to one search window (10,000 documents): plenty at lab scale, and it says so if not."""
    answer = client.search({"size": WINDOW, "track_total_hits": True, "query": {"match_all": {}}, "sort": [{"sk": "asc"}]})
    total = answer["hits"]["total"]["value"]
    if total > WINDOW:
        raise SystemExit(f"index {client.index} holds {total:,} documents: --compare reads at most {WINDOW:,}")
    return {hit["_id"]: hit["_source"] for hit in answer["hits"]["hits"]}


def compare(a, b):
    """(only in a, only in b, different) for two {id: document} maps."""
    return sorted(set(a) - set(b)), sorted(set(b) - set(a)), sorted(i for i in set(a) & set(b) if a[i] != b[i])


def main(argv=None, sleep=time.sleep):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--stack", default="Week8StreamStack", help="the stack whose outputs name the domain and the index (default Week8StreamStack)")
    ap.add_argument("--region", default=os.environ.get("AWS_REGION") or os.environ.get("AWS_DEFAULT_REGION") or "us-east-1", help="the AWS region of the table and the stack")
    ap.add_argument("--table", default=os.environ.get("MAIL_TABLE") or "week8-mail")
    ap.add_argument("--endpoint", help="the domain's address (default: OPENSEARCH_URL, else the stack's SearchEndpoint output)")
    ap.add_argument("--index", help="the index to write (default: OPENSEARCH_INDEX, else the stack's SearchIndex output, else week8-mail)")
    ap.add_argument("--compare", metavar="OTHER_INDEX", help="afterwards, compare the index written with OTHER_INDEX, document by document")
    ap.add_argument("--batch", type=int, default=100, help="documents per bulk request (default 100)")
    ap.add_argument("--dry-run", action="store_true", help="scan and transform, write nothing")
    args = ap.parse_args(argv)
    try:
        import boto3
    except ImportError:
        sys.exit("this script needs boto3: pip install boto3")

    endpoint = args.endpoint or os.environ.get("OPENSEARCH_URL") or stack_output(args.stack, args.region, "SearchEndpoint")
    if not endpoint and not args.dry_run:
        sys.exit(f"no domain address: pass --endpoint, set OPENSEARCH_URL, or deploy the stack with -c search_endpoint=... ({args.stack} has no SearchEndpoint output)")
    endpoint = endpoint or "(none: a dry run needs no domain)"
    index = args.index or os.environ.get("OPENSEARCH_INDEX") or stack_output(args.stack, args.region, "SearchIndex") or "week8-mail"
    found = re.search(r"\.([a-z0-9-]+)\.es\.amazonaws\.com", endpoint)
    client = SearchClient(endpoint, index, region=found.group(1) if found else args.region)
    table = boto3.resource("dynamodb", region_name=args.region).Table(args.table)

    print(header(args.table, table.meta.client.meta.endpoint_url, index, endpoint, args.dry_run))
    started = time.perf_counter()
    try:
        if not args.dry_run:
            client.ensure_index()
        scanned = stats = mail = bad = indexed = retries = 0
        refused, failing, bad_examples, batch, sample = [], [], [], [], None

        def flush():
            nonlocal batch, indexed, retries
            if batch and not args.dry_run:
                done, no, still, tries = send(client, batch, sleep)
                indexed, retries = indexed + done, retries + tries
                refused.extend(no); failing.extend(still)
            batch = []

        for items in scan_pages(table):
            for item in items:
                scanned += 1
                if not is_mail_item(item):
                    stats += 1
                    continue
                try:
                    document = mail_to_doc(item)
                except BadItem as exc:
                    bad += 1
                    bad_examples.append(f"{item.get('mailbox')}|{item.get('sk')}: {exc}")
                    continue
                mail += 1
                sample = sample or document
                batch.append(("index", doc_id(item), document))
                if len(batch) >= args.batch:
                    flush()
        flush()
        seconds = time.perf_counter() - started
        print(f"  scanned {scanned:,} items: {mail:,} mail, {stats:,} '#stats' skipped, {bad:,} cannot become a document")
        for example in bad_examples[:5]:
            print(f"    bad item: {example}")
        ok = bad == 0
        if args.dry_run:
            print(f"  dry run: {mail:,} documents would be indexed ({seconds:.1f} s)")
            if sample:
                print("  the first document (body left out): " + str({k: v for k, v in sample.items() if k != "body"}))
            return 0 if ok else 1
        client.refresh()
        count = client.count()
        print(f"  indexed {indexed:,} in {seconds:.1f} s ({indexed / max(seconds, 1e-9):,.0f} documents a second), {retries} retries")
        print(f"  refused for good {len(refused):,}   still failing after every retry {len(failing):,}")
        for doc_key, status, error in refused[:5]:
            print(f"    refused: {doc_key} -> {status} {error}")
        ok = ok and not refused and not failing
        verdict = "OK" if count == mail else "DIFFERENT"
        print(f"  the index now holds {count:,} documents; the table holds {mail:,} mail items: {verdict}"
              + ("" if count == mail else "   (an index that held other documents before keeps them: write to a fresh index, or compare)"))
        ok = ok and count == mail
        if args.compare:
            mine, other = fetch_all(client), fetch_all(SearchClient(endpoint, args.compare, region=client.region))
            only_mine, only_other, different = compare(mine, other)
            same = not (only_mine or only_other or different)
            print(f"  COMPARE {index} ({len(mine):,} documents) with {args.compare} ({len(other):,}): "
                  + ("IDENTICAL, document for document" if same else f"DIFFERENT: {len(only_mine)} only in {index}, {len(only_other)} only in {args.compare}, {len(different)} with different content"))
            for label, ids in ((f"only in {index}", only_mine), (f"only in {args.compare}", only_other), ("different content", different)):
                for example in ids[:3]:
                    print(f"    {label}: {example}")
            ok = ok and same
        return 0 if ok else 1
    except SearchError as exc:
        print(f"  STOPPED: {exc}")
        return 1


if __name__ == "__main__":
    sys.exit(main())
