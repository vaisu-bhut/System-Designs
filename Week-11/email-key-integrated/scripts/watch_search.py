#!/usr/bin/env python3
"""
watch_search: how far behind is the search index, and how long until a new email can be found by search?

    python3 scripts/watch_search.py                       every 5 s for 2 minutes: the mail count the API reports, the index's own count, how far the index is behind
    python3 scripts/watch_search.py --until-caught-up     the same, until the index has caught up with the table (and stops there)
    python3 scripts/watch_search.py --probe 8             send 8 emails, one at a time, and time each: when it is READABLE in the inbox (DynamoDB) and when it is SEARCHABLE (OpenSearch)

Run the first form in a second terminal while a replay runs, and watch the index trail the table and catch up.

THE PROBE sends one email to the mailbox "smoke" with a word nobody else has, then asks the API every half second whether the email is in the inbox
(that is DynamoDB: the delivery path) and whether a whole-word search for the word finds it (engine=opensearch: the delivery path PLUS the stream, the
Indexer and the index's own refresh). The difference between the two times is what the search index adds. The pause between probes is RANDOM (2 to 9 s):
evenly spaced probes would all meet the same point of a batching window and report a misleadingly steady number.
Each probe adds ONE message to the table and, a moment later, one document to the index.

Needs: the address of the API (--api, or EMAIL_API). The watching form also needs the domain's address (--endpoint, OPENSEARCH_URL, or the stack's output;
boto3 and AWS credentials for the signed request). The probe form needs neither: it only talks to the API.
"""
import argparse
import json
import os
import random
import re
import statistics
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "lambdas", "indexer"))        # the same signed client the Lambdas use
try:
    from search_client import SearchClient, SearchError                  # noqa: E402
except ImportError:
    sys.exit("watch_search.py shares code with the Indexer Lambda, so it must run inside the FULL email-key folder, with scripts/ next to lambdas/indexer/ "
             "(it looks for ../lambdas/indexer/search_client.py). Unzip email-key-with-search.zip and run it from there, as: python3 scripts/watch_search.py")

DAY, SENT, RECEIVED = "2026-11-10", "2026-11-10T23:59:40+00:00", "2026-11-10T23:59:50.000+00:00"      # the practice day: so a probe is delivered on time


class ApiError(Exception):
    pass


def call(url, data=None, headers=None, timeout=30):
    request = urllib.request.Request(url, data=json.dumps(data).encode() if data is not None else None, method="POST" if data is not None else "GET",
                                     headers={"Content-Type": "application/json", **(headers or {})})
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return response.status, json.loads(response.read() or b"{}")
    except urllib.error.HTTPError as exc:
        try:
            return exc.code, json.loads(exc.read() or b"{}")
        except ValueError:
            return exc.code, {}
    except (urllib.error.URLError, OSError) as exc:
        raise ApiError(f"cannot reach {url}: {exc}") from exc


def table_count(api):
    status, body = call(api + "stats")
    if status != 200:
        raise ApiError(f"/stats answered {status}: {body}")
    return body["totals"]["inbox"] + body["totals"]["late"]


def probe_once(api, now, sleep, timeout=120.0, poll=0.5):
    """Send one email and time it. Returns (readable seconds or None, searchable seconds or None)."""
    stamp = time.time_ns()
    word, message_id = f"probe{stamp}", f"smoke-{stamp}"
    mail = {"message_id": message_id, "to": "smoke@example.test", "from": "tester@example.test", "subject": f"freshness {word}", "body": "hello", "date": SENT}
    status, body = call(api + "emails", mail, {"X-Received-At": RECEIVED})
    if status != 202:
        raise ApiError(f"POST /emails answered {status}: {body}")
    started, readable, searchable = now(), None, None
    while now() - started < timeout and (readable is None or searchable is None):
        if readable is None:
            _, inbox = call(f"{api}mailboxes/smoke/inbox?day={DAY}")
            if any(m.get("message_id") == message_id for m in inbox.get("messages", [])):
                readable = now() - started
        if searchable is None:
            status, found = call(f"{api}search?mailbox=smoke&q={urllib.parse.quote(word)}&engine=opensearch")
            if status in (400, 503):
                raise ApiError(f"/search?engine=opensearch answered {status}: {found.get('error')}")
            if any(m.get("message_id") == message_id for m in found.get("messages", [])):
                searchable = now() - started
        if readable is None or searchable is None:
            sleep(poll)
    return readable, searchable


def describe(values):
    return f"min {min(values):.1f}  median {statistics.median(values):.1f}  mean {statistics.mean(values):.1f}  max {max(values):.1f}"


def run_probes(api, count, now, sleep, rng):
    print(f"PROBE  {count} email(s) to the mailbox 'smoke' through {api}   (each adds one message to the table and one document to the index)")
    readable_times, searchable_times, trails, failures = [], [], [], 0
    for run in range(1, count + 1):
        readable, searchable = probe_once(api, now, sleep)
        if readable is None or searchable is None:
            failures += 1
            print(f"  run {run}: readable {'%.1f s' % readable if readable is not None else 'NEVER'} | searchable {'%.1f s' % searchable if searchable is not None else 'NEVER'} (gave up)")
        else:
            readable_times.append(readable); searchable_times.append(searchable); trails.append(searchable - readable)
            print(f"  run {run}: readable in the inbox {readable:5.1f} s | searchable {searchable:5.1f} s | the index trails the table by {searchable - readable:+5.1f} s")
        if run < count:
            sleep(rng.uniform(2, 9))
    if readable_times:
        print(f"  READABLE (DynamoDB)    {describe(readable_times)}")
        print(f"  SEARCHABLE (OpenSearch) {describe(searchable_times)}")
        print(f"  THE INDEX TRAILS BY    {describe(trails)}   (the stream, the Indexer's batching window, the index refresh)")
    if failures:
        print(f"  {failures} probe(s) never became {'searchable' if readable_times else 'readable'} within 120 s")
    return 0 if not failures else 1


def watch(api, client, interval, duration, until_caught_up, now, sleep):
    print(f"WATCH  the API's mail count against the index {client.index} (every {interval:g} s for {duration:g} s{'; stops when the index has caught up' if until_caught_up else ''})")
    print(f"  {'time':8s} {'table':>9s} {'index':>9s} {'behind':>8s}   change in the last {interval:g} s")
    started, previous, caught_up_readings = now(), None, 0
    while True:
        table, index = table_count(api), client.count()
        behind = table - (index or 0)
        change = "" if previous is None else f"table {table - previous[0]:+,}   index {(index or 0) - previous[1]:+,}"
        print(f"  {time.strftime('%H:%M:%S'):8s} {table:9,} {'no index' if index is None else format(index, ','):>9s} {behind:8,}   {change}")
        previous = (table, index or 0)
        caught_up_readings = caught_up_readings + 1 if (behind <= 0 and table > 0) else 0
        if until_caught_up and caught_up_readings >= 2:
            print("  the index has caught up with the table")
            return 0
        if now() - started >= duration:
            print(f"  stopped after {duration:g} s; the index is {'caught up' if behind <= 0 else f'{behind:,} behind'}")
            return 0 if (behind <= 0 or not until_caught_up) else 1
        sleep(interval)


def main(argv=None, now=time.time, sleep=time.sleep, rng=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--api", default=os.environ.get("EMAIL_API"), help="the API's address (default: EMAIL_API)")
    ap.add_argument("--probe", type=int, metavar="N", help="send N emails and time how long each takes to be readable and searchable")
    ap.add_argument("--stack", default="Week8StreamStack")
    ap.add_argument("--region", default=os.environ.get("AWS_REGION") or os.environ.get("AWS_DEFAULT_REGION") or "us-east-1")
    ap.add_argument("--endpoint", help="the domain's address (default: OPENSEARCH_URL, else the stack's SearchEndpoint output)")
    ap.add_argument("--index", help="the index to count (default: OPENSEARCH_INDEX, else the stack's SearchIndex output, else week8-mail)")
    ap.add_argument("--interval", type=float, default=5.0, help="seconds between readings (default 5)")
    ap.add_argument("--duration", type=float, default=120.0, help="seconds to watch (default 120)")
    ap.add_argument("--until-caught-up", action="store_true", help="stop as soon as the index has caught up (two readings in a row)")
    ap.add_argument("--seed", type=int, help="seed the random pauses between probes (for repeatable runs)")
    args = ap.parse_args(argv)
    if not args.api:
        sys.exit("no API address: pass --api or set EMAIL_API (the stack's ApiEndpoint output)")
    api = args.api.rstrip("/") + "/"
    try:
        if args.probe:
            return run_probes(api, args.probe, now, sleep, rng or random.Random(args.seed))
        endpoint = args.endpoint or os.environ.get("OPENSEARCH_URL")
        index = args.index or os.environ.get("OPENSEARCH_INDEX")
        if not endpoint or not index:
            try:
                sys.path.insert(0, HERE)
                from reindex import stack_output
                endpoint = endpoint or stack_output(args.stack, args.region, "SearchEndpoint")
                index = index or stack_output(args.stack, args.region, "SearchIndex")
            except ImportError:
                pass
        if not endpoint:
            sys.exit("no domain address: pass --endpoint, set OPENSEARCH_URL, or deploy the stack with -c search_endpoint=...")
        found = re.search(r"\.([a-z0-9-]+)\.es\.amazonaws\.com", endpoint)
        client = SearchClient(endpoint, index or "week8-mail", region=found.group(1) if found else args.region)
        return watch(api, client, args.interval, args.duration, args.until_caught_up, now, sleep)
    except (ApiError, SearchError) as exc:
        print(f"  STOPPED: {exc}")
        return 1


if __name__ == "__main__":
    sys.exit(main())
