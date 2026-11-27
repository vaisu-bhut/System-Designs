#!/usr/bin/env python3
"""load_emails: post the practice day's emails through the gate, then check that search finds what was loaded.

    python3 scripts/load_emails.py smoke5k/emails.csv                                  the deployed stack (needs the aws command)
    python3 scripts/load_emails.py smoke5k/emails.csv --local http://127.0.0.1:8099    the offline stand-in

What it does, and why (the lessons of the notebook):
  * ONE token (the writer's), fetched once and shared by every thread; when it expires a 401 makes ONE thread fetch a new one (lesson 4c).
  * A failed request that is worth repeating (429, 5xx, a broken connection) is retried with exponential backoff and FULL JITTER, and
    Retry-After is honored when the server sends it (lesson 3).
  * Every message carries its message_id, so posting it twice replaces it: re-running the load never makes copies (idempotent).
  * At the end it asks search about the busiest mailbox and compares the answers with what the CSV says they should be.
"""
import argparse
import concurrent.futures
import csv
import json
import os
import random
import re
import sys
import threading
import time
from collections import Counter

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import gate_demo as D

csv.field_size_limit(2**31 - 1)           # some email bodies are 600 KB
RETRY_STATUSES = {429, 500, 502, 503, 504}


def read_rows(path, limit=None):
    """The messages to send: the mailbox is the part of `to` before the @; bodies are cut at 2,000 characters here (the server does it too) to save the wire."""
    rows = []
    with open(path, newline="") as f:
        for r in csv.DictReader(f):
            rows.append({"message_id": r["message_id"], "mailbox": r["to"].split("@")[0], "subject": r["subject"], "body": r["body"][:2000]})
            if limit and len(rows) >= limit:
                break
    return rows


class Tokens:
    """One token for every thread. When a thread sees 401 it asks for a refresh and passes the generation it saw: if somebody has already refreshed
    since, nothing is fetched (twenty threads discovering the expiry together cost ONE token, not twenty)."""
    def __init__(self, token_endpoint, client, scope, fetch=None, initial=None):
        self.endpoint, self.client, self.scope, self.fetch = token_endpoint, client, scope, fetch or D.fetch_token
        self.lock, self.fetched, self.token, self.generation = threading.Lock(), 0, initial, 0
        if initial is None:
            self.refresh(0)
        else:
            self.generation = 1

    def current(self):
        return self.token, self.generation

    def refresh(self, seen_generation):
        with self.lock:
            if seen_generation == self.generation:
                self.token = self.fetch(self.endpoint, self.client, self.scope)["access_token"]
                self.generation += 1
                self.fetched += 1


def backoff(head, attempt, rng):
    """How long to wait before trying again: what the server asked for, else exponential backoff with full jitter (a random time between 0 and the cap)."""
    try:
        return max(0.0, float(head["retry-after"]))
    except (KeyError, ValueError):
        return rng.uniform(0, min(8.0, 0.25 * 2 ** attempt))


def post_one(api, tokens, row, http=D.http, sleep=time.sleep, rng=random, attempts=6):
    """Send one message. Returns (outcome, status, detail, retries, refreshes); outcome is ok, rejected (400: our data is wrong) or failed."""
    body, retries, refreshes, status, answer = json.dumps(row), 0, 0, None, None
    for attempt in range(attempts):
        token, generation = tokens.current()
        try:
            status, head, answer = http("POST", api + "/emails", {"Authorization": "Bearer " + token, "Content-Type": "application/json"}, body)
        except OSError as e:                                   # the connection itself failed
            status, head, answer = None, {}, str(e)
        if status == 201:
            return "ok", status, answer, retries, refreshes
        if status == 401 and refreshes < 2:                    # the token expired: get a new one (once for everybody) and try again
            tokens.refresh(generation)
            refreshes += 1
            continue
        if status is None or status in RETRY_STATUSES:
            retries += 1
            sleep(backoff(head, attempt, rng))
            continue
        return ("rejected" if status == 400 else "failed"), status, answer, retries, refreshes
    return "failed", status, answer, retries, refreshes


def load(cfg, rows, concurrency=8, http=D.http, sleep=time.sleep, out=print):
    api, stats, finals, samples, lock = cfg["api"].rstrip("/"), Counter(), Counter(), {}, threading.Lock()
    tokens, started, done = Tokens(cfg["token_endpoint"], cfg["writer"], "mail/write"), time.monotonic(), [0]

    def work(row):
        outcome, status, detail, retries, refreshes = post_one(api, tokens, row, http=http, sleep=sleep)
        with lock:
            stats[outcome] += 1
            stats["retries"] += retries
            if outcome == "ok" and isinstance(detail, dict) and "indexed" in detail:         # the server says whether OpenSearch took the message
                stats["indexed" if detail["indexed"] else "not_indexed"] += 1
            finals[status] += 1
            if outcome != "ok":
                samples.setdefault((outcome, status), (row["message_id"], detail))
            done[0] += 1
            if done[0] % 500 == 0:
                out(f"  {done[0]:>6,} of {len(rows):,} sent  ({time.monotonic() - started:.1f} s)")

    with concurrent.futures.ThreadPoolExecutor(concurrency) as pool:
        list(pool.map(work, rows))
    elapsed = time.monotonic() - started
    unique = len({(r["mailbox"], r["message_id"]) for r in rows})
    out(f"\nLOADED {len(rows):,} rows ({unique:,} different messages) in {elapsed:.1f} s = {len(rows) / max(elapsed, 1e-9):.0f} requests a second, {concurrency} threads")
    out(f"  accepted {stats['ok']:,}   rejected {stats['rejected']:,}   failed {stats['failed']:,}   retries {stats['retries']:,}   tokens fetched {tokens.fetched}")
    if stats["indexed"] or stats["not_indexed"]:
        out(f"  indexed in OpenSearch {stats['indexed']:,}   NOT indexed {stats['not_indexed']:,}")
        if stats["not_indexed"]:
            out("  !! the NOT indexed messages are safe in DynamoDB but NOT searchable: check the Lambda's permission on the domain (es:ESHttp*) and its logs")
    out(f"  final statuses: {dict(sorted(finals.items(), key=lambda kv: str(kv[0])))}")
    for (outcome, status), (mid, detail) in samples.items():
        out(f"  e.g. {outcome} {status} for {mid}: {D.short(detail, 90)}")
    return {"rows": len(rows), "unique": unique, "elapsed": elapsed, "ok": stats["ok"], "rejected": stats["rejected"], "failed": stats["failed"],
            "retries": stats["retries"], "tokens_fetched": tokens.fetched, "statuses": dict(finals), "indexed": stats["indexed"], "not_indexed": stats["not_indexed"]}


def choose_queries(rows, how_many=3):
    """The busiest mailbox, and its most common subject words: queries whose answers we can compute from the CSV."""
    unique = {(r["mailbox"], r["message_id"]): r for r in rows}
    mailboxes = Counter(m for m, _ in unique)
    mailbox = mailboxes.most_common(1)[0][0]
    counts = Counter(w for (m, _), r in unique.items() if m == mailbox for w in set(re.findall(r"[a-z0-9]+", r["subject"].lower())) if len(w) > 2)
    return [(mailbox, word) for word, _ in counts.most_common(how_many)]


def expected(rows, mailbox, word, engine):
    """How many different messages of the mailbox should match. DynamoDB matches a SUBSTRING of the subject, OpenSearch matches a WHOLE WORD."""
    subjects = [r["subject"].lower() for (m, _), r in {(r["mailbox"], r["message_id"]): r for r in rows}.items() if m == mailbox]
    if engine == "dynamodb":
        return sum(word in s for s in subjects)
    return sum(word in re.findall(r"[a-z0-9]+", s) for s in subjects)


def verify(cfg, rows, queries, wait=2.0, http=D.http, sleep=time.sleep, out=print):
    """Ask search, as the reader, and compare with the CSV. Returns one dict per query."""
    api, reader = cfg["api"].rstrip("/"), Tokens(cfg["token_endpoint"], cfg["reader"], "mail/read")
    out(f"\nVERIFYING (after {wait:g} s: OpenSearch makes new documents searchable about a second after they are indexed)")
    sleep(wait)
    results = []
    for mailbox, word in queries:
        for attempt in range(6):                               # the search route may be throttled: wait and ask again
            token, _ = reader.current()
            status, head, answer = http("GET", f"{api}/search?mailbox={mailbox}&q={word}", {"Authorization": "Bearer " + token})
            if status != 429:
                break
            sleep(backoff(head, attempt, random))
        if status != 200:
            out(f"  {mailbox} / {word}: the search answered {status}: {D.short(answer, 80)}")
            results.append({"mailbox": mailbox, "word": word, "ok": False, "status": status})
            continue
        engine, want = answer.get("engine"), None
        want = expected(rows, mailbox, word, engine)
        got = answer.get("total", answer.get("count"))
        comparable = "total" in answer or want < 20            # DynamoDB answers at most 20 hits and does not count the rest
        ok = (got == want) if comparable else None
        out(f"  {mailbox} / {word:12s} engine {engine:10s} search says {got:>4}  the CSV says {want:>4}  " + ("OK" if ok else ("DIFFERENT" if ok is False else "(not comparable: the list is capped at 20)")))
        results.append({"mailbox": mailbox, "word": word, "engine": engine, "got": got, "want": want, "ok": ok})
    return results


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("csv", help="the practice day, for example smoke5k/emails.csv")
    ap.add_argument("--stack", default="Week10GateStack")
    ap.add_argument("--region", default="us-east-1")
    ap.add_argument("--local", metavar="URL", help="use the offline stand-in at this URL instead of AWS")
    ap.add_argument("--limit", type=int, help="send only the first N rows")
    ap.add_argument("--concurrency", type=int, default=8, help="threads (default 8: a t3.small search domain is small)")
    ap.add_argument("--wait", type=float, default=2.0, help="seconds to wait before verifying (default 2)")
    ap.add_argument("--no-verify", action="store_true")
    args = ap.parse_args()
    cfg = D.load_config_local(args.local) if args.local else D.load_config_aws(args.stack, args.region)
    rows = read_rows(args.csv, args.limit)
    print(f"{len(rows):,} rows read from {args.csv}")
    summary = load(cfg, rows, args.concurrency)
    bad = summary["failed"] > 0 or summary["not_indexed"] > 0
    if not args.no_verify:
        results = verify(cfg, rows, choose_queries(rows), args.wait)
        bad = bad or any(r["ok"] is False for r in results)
    sys.exit(1 if bad else 0)


if __name__ == "__main__":
    main()
