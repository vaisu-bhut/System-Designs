"""
break_scenarios: three ways search and recommendation break. Each has a "show it breaks" step and a "show the fix" step.

    python3 scripts/break_scenarios.py a                 A. mapping explosion
    python3 scripts/break_scenarios.py b                 B. a search that never stops (needs the emails loaded: scripts/load_emails.py)
    python3 scripts/break_scenarios.py c                 C. the cold start, on the local recommender
    python3 scripts/break_scenarios.py c --cluster       C. and the same ideas on OpenSearch (significant_terms, more_like_this)

Lines starting with "# >" are what the client sends, "# <" is what comes back, as in the lecture notebook.
STATUS: written from the OpenSearch documentation and tested only against a stand-in server. What a REAL cluster does is what
tests/it_opensearch.py is for; until it has been run, treat every "expected" below as an expectation.
"""
import argparse
import os
import sys
import threading
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "scripts"))
from lib.recs import Recommender, hit_rate_known, holdout, hit_rate, known_item_pairs, make_world   # noqa: E402
from os_client import OpenSearch, OpenSearchUnavailable                                              # noqa: E402

ONE_SHARD = {"index": {"number_of_shards": 1, "number_of_replicas": 0}}


def section(title):
    print("\n" + "=" * 100 + f"\n{title}\n" + "=" * 100)


# --------------------------------------------------------------------------------------------------------------------
# A. MAPPING EXPLOSION
# --------------------------------------------------------------------------------------------------------------------
def count_attr_fields(client, index):
    mapping = client.get(f"/{index}/_mapping")[1][index]["mappings"]["properties"].get("attrs", {})
    return len(mapping.get("properties", {}))


def scenario_a(client, total=1200, batch=200):
    section("A. MAPPING EXPLOSION: documents whose attribute NAMES come from users")
    print("Each document has its own attribute name (attr_0, attr_1, ...). With the default dynamic mapping, every new name becomes a new FIELD.")
    print("The documented default limit is 1000 fields per index (index.mapping.total_fields.limit).\n")
    docs = [{"owner": f"u{i:04d}", "attrs": {f"attr_{i}": i}} for i in range(total)]

    print("--- SHOW IT BREAKS: the default (dynamic) mapping")
    client.recreate_index("attrs_demo", {"settings": ONE_SHARD})
    statuses, failures = [], []
    for start in range(0, total, batch):
        chunk = docs[start:start + batch]
        result = client.bulk([({"index": {"_index": "attrs_demo", "_id": d["owner"]}}, d) for d in chunk])
        statuses.append(result.status); failures.extend(result.failures)
        print(f"# > bulk of {len(chunk)} documents with attribute names {start}..{start + len(chunk) - 1}")
        print(f"# < HTTP {result.status}, errors={result.errors}, {len(result.failures)} of {len(chunk)} documents failed")
    client.refresh("attrs_demo")
    accepted = client.count("attrs_demo")
    print(f"\ndocuments sent {total}, documents that are really in the index {accepted}, fields in the mapping {count_attr_fields(client, 'attrs_demo')}")
    if failures:
        f = failures[0]
        print(f"the first failure: status {f['status']}, type {f['type']}, reason: {f['reason']}")
    else:
        print("NOTE: no document failed. The limit was not reached: check the cluster's index.mapping.total_fields.limit.")
    if statuses and all(s == 200 for s in statuses):
        print(f"EVERY bulk call answered HTTP 200. A client that checks only the HTTP status would report {total} of {total} documents indexed. "
              f"The truth is {accepted}. The errors flag is the only warning.")

    print("\n--- SHOW THE FIX 1: flat_object keeps the unbounded part in ONE field (OpenSearch 2.7 and later)")
    client.recreate_index("attrs_flat", {"settings": ONE_SHARD, "mappings": {"properties": {"owner": {"type": "keyword"}, "attrs": {"type": "flat_object"}}}})
    results = client.index_docs("attrs_flat", docs, id_key="owner", batch=batch)
    failed = sum(len(r.failures) for r in results)
    print(f"# > the same {total} documents into an index where attrs is a flat_object")
    print(f"# < failed {failed}, documents in the index {client.count('attrs_flat')}, fields under attrs in the mapping {count_attr_fields(client, 'attrs_flat')}")
    status, resp = client.search("attrs_flat", {"query": {"match": {"attrs.attr_5": "5"}}}, check=False)
    hits = resp.get("hits", {}).get("total", {}).get("value") if isinstance(resp, dict) else None
    print(f"# > can we still search inside it? match on attrs.attr_5 = 5   # < HTTP {status}, hits {hits}   "
          f"(flat_object trade-off: sub-fields are not indexed for fast lookups, and there are no numeric operations)")

    print("\n--- SHOW THE FIX 2: dynamic strict REFUSES what nobody declared, loudly, at the door")
    client.recreate_index("attrs_strict", {"settings": ONE_SHARD, "mappings": {"dynamic": "strict", "properties": {"owner": {"type": "keyword"}}}})
    status, resp = client.put("/attrs_strict/_doc/1", {"owner": "u0001", "attrs": {"attr_1": 1}}, check=False)
    err = resp.get("error", {}) if isinstance(resp, dict) else {}
    print("# > index one document with an undeclared field into an index with dynamic strict")
    print(f"# < HTTP {status}, type {err.get('type')}, reason: {err.get('reason')}")
    print("\nThe cure for a mapping explosion is a decision about the schema, not a bigger limit. Raising the limit only moves the explosion.")


# --------------------------------------------------------------------------------------------------------------------
# B. A SEARCH THAT NEVER STOPS
# --------------------------------------------------------------------------------------------------------------------
HEAVY = "double s = 0; for (int i = 0; i < params.n; i++) { s += Math.sqrt(i + doc['hour'].value); } return s / 1000000.0;"


def heavy_body(n, size=3):
    return {"size": size, "_source": ["message_id"],
            "query": {"script_score": {"query": {"match_all": {}}, "script": {"source": HEAVY, "params": {"n": n}}}}}


def timed(client, index, body, **params):
    t0 = time.perf_counter()
    status, resp = client.search(index, body, check=False, **params)
    return time.perf_counter() - t0, status, resp


def calibrate(client, index, target=6.0, cap=100000):
    """Find the loop length n that makes the heavy query take about `target` seconds on THIS machine and THIS index.
    It starts tiny and grows by 4 until one run takes half a second, so a huge index is never made to wait for a long calibration.
    LESSON FROM THE AWS DOMAIN: the first heavy query on a fresh index took about 1.9 s for 100 loop steps (script compilation and other first-use costs), and a
    calibration that trusted it chose a query that then took 0.1 s. So (1) a warm-up run is made and thrown away, and (2) the chosen query is RUN and, if it
    finishes in under half the target, the length is scaled up and tried again (at most three times)."""
    timed(client, index, heavy_body(10))                      # warm-up: its time is not the speed of the query
    n, previous = 100, None
    while True:
        elapsed, status, resp = timed(client, index, heavy_body(n))
        if status >= 400:
            raise RuntimeError(f"the heavy query itself was refused: HTTP {status} {resp}")
        if elapsed >= 0.5 or n >= cap:
            break
        previous, n = (n, elapsed), min(cap, n * 4)
    if previous and elapsed > previous[1]:
        per_unit = (elapsed - previous[1]) / (n - previous[0])
        overhead = max(elapsed - per_unit * n, 0.0)
    else:
        per_unit, overhead = elapsed / n, 0.0
    chosen = int(min(cap, max(100, (target - overhead) / per_unit)))
    for _ in range(3):
        elapsed, status, resp = timed(client, index, heavy_body(chosen))
        if status >= 400 or elapsed >= target * 0.5 or chosen >= cap:
            break
        chosen = min(cap, int(chosen * target / max(elapsed, 0.01)))
    return chosen, per_unit


def error_cause(resp):
    """The real reason is often nested: 'all shards failed' hides it in root_cause, caused_by or failed_shards."""
    err = resp.get("error") if isinstance(resp, dict) else None
    if not isinstance(err, dict):
        return None
    nodes = list(err.get("root_cause") or [])[:1] + [err.get("caused_by")] + [s.get("reason") for s in list(err.get("failed_shards") or [])[:1] if isinstance(s, dict)]
    for node in nodes:
        if isinstance(node, dict) and node.get("type"):
            return f"{node['type']}: {(node.get('reason') or '')[:120]}"
    return None


def describe_search(label, elapsed, status, resp):
    if isinstance(resp, dict) and "error" in resp:
        err = resp["error"]
        kind = err.get("type") if isinstance(err, dict) else err
        reason = (err.get("reason") if isinstance(err, dict) else "") or ""
        print(f"# < {label}: HTTP {status} after {elapsed:.1f} s, ERROR type {kind}: {reason[:160]}")
        cause = error_cause(resp)
        if cause:
            print(f"#   the cause nested inside the error: {cause}")
    else:
        hits = len(resp.get("hits", {}).get("hits", []))
        shards = resp.get("_shards", {})
        print(f"# < {label}: HTTP {status} after {elapsed:.1f} s, server took {resp.get('took')} ms, timed_out={resp.get('timed_out')}, "
              f"hits returned {hits}, shards failed {shards.get('failed')}")


def scenario_b(client, index="emails", target=6.0, contend=0):
    section("B. A SEARCH THAT NEVER STOPS: one expensive query, and what a timeout really does")
    try:
        docs = client.count(index)
    except Exception as err:                      # the index is missing: tell the student what to do
        print(f"The index '{index}' is not there ({err}). Load the emails first:  python3 scripts/load_emails.py path/to/emails.csv")
        return 1
    print(f"The index '{index}' has {docs:,} documents. The query below is deliberately heavy: a script_score that loops n times for EVERY document.")
    n, per_unit = calibrate(client, index, target)
    print(f"calibrated for this machine: n = {n:,} (about {per_unit * 1e6:.2f} microseconds per loop step across the index)\n")

    print("--- SHOW IT BREAKS: no timeout at all (the documented cluster default for search.cancel_after_time_interval is -1)")
    print(f"# > heavy query, n = {n:,}, no timeout parameter")
    elapsed, status, resp = timed(client, index, heavy_body(n))
    describe_search("no timeout", elapsed, status, resp)
    print("Nothing stopped it. While it ran, it held a search thread, and the caller waited the whole time.\n")

    limit = max(0.5, min(1.0, elapsed / 4))
    print(f"--- SHOW THE FIRST FIX: a request timeout of {limit:.1f} s (best effort: it returns what it has, and says so)")
    print(f"# > the same query with \"timeout\": \"{int(limit * 1000)}ms\" in the request body")
    elapsed2, status, resp = timed(client, index, {**heavy_body(n), "timeout": f"{int(limit * 1000)}ms"})      # the timeout travels in the request BODY
    describe_search("timeout", elapsed2, status, resp)
    if elapsed2 < 0.8 * elapsed:
        print(f"The timeout SHORTENED the request ({elapsed2:.1f} s against {elapsed:.1f} s). Look at timed_out and at how many hits came back: partial results are the price of an answer on time.\n")
    else:
        print(f"The timeout did NOT shorten the request: {elapsed2:.1f} s against {elapsed:.1f} s. The cluster still did the work and only REPORTED timed_out afterwards. "
              f"A timeout changes what the caller is told, not necessarily what the cluster spends.\n")

    print(f"--- SHOW THE SECOND FIX: cancel_after_time_interval of {limit:.1f} s (the request is CANCELLED, not trimmed)")
    print(f"# > the same query with cancel_after_time_interval={int(limit * 1000)}ms")
    elapsed3, status, resp = timed(client, index, heavy_body(n), cancel_after_time_interval=f"{int(limit * 1000)}ms")
    describe_search("cancel", elapsed3, status, resp)
    if elapsed3 < 0.8 * elapsed:
        print("The cancel SHORTENED the request, and returned an error instead of partial hits: the caller must be ready to handle it.\n")
    else:
        print(f"The cancel did NOT shorten the request either ({elapsed3:.1f} s against {elapsed:.1f} s): it failed afterwards with HTTP {status}. "
              f"Note the status: a 5xx often makes a client RETRY, which would repeat the expensive work.\n")

    print("--- THE CONTROL: an ordinary query for comparison")
    elapsed4, status, resp = timed(client, index, {"size": 3, "query": {"match": {"subject": "invoice"}}})
    describe_search("ordinary match query", elapsed4, status, resp)

    if contend:
        print(f"\n--- OPTIONAL: {contend} heavy queries at once, and an ordinary query measured while they run")
        threads = [threading.Thread(target=lambda: timed(client, index, heavy_body(n), cancel_after_time_interval="20s")) for _ in range(contend)]
        for t in threads:
            t.start()
        time.sleep(0.5)
        samples = [timed(client, index, {"size": 1, "query": {"match": {"subject": "invoice"}}})[0] for _ in range(3)]
        print(f"# < the ordinary query while {contend} heavy ones run: " + ", ".join(f"{s * 1000:.0f} ms" for s in samples) + f"   (alone it took {elapsed4 * 1000:.0f} ms)")
        for t in threads:
            t.join()
    if elapsed < 2:
        print(f"\nNOTE: the heavy query finished in {elapsed:.1f} s even at the calibration cap. Use a bigger index (the 500,000-email day) to feel it.")
    return 0


# --------------------------------------------------------------------------------------------------------------------
# C. THE COLD START
# --------------------------------------------------------------------------------------------------------------------
def scenario_c(client=None):
    section("C. THE COLD START: a new user, and a new item")
    items, topic_of, users = make_world()
    rec = Recommender(users, items, topic_of)
    pairs = holdout(users)
    print(f"the local recommender: {len(users)} users, {sum(len(v) for v in users.values())} subscriptions")
    print(f"hit rate at 5 with a full history: popularity {hit_rate(rec.popularity, pairs):.1%}, item-to-item collaborative filtering {hit_rate(rec.cf, pairs):.1%}\n")

    print("--- SHOW IT BREAKS 1: a brand-new user, no subscriptions")
    print("# > recommend for a user with no history")
    print("# < collaborative filtering:", rec.cf(set()), "  <- it worked and returned nothing")
    print("# < popularity             :", rec.popularity(set()), "  <- the fallback: not personal, not empty")

    print("\n--- ...and how little it takes to stop being cold: the same users and hidden items for both methods")
    for n in (0, 1, 2, 3, 5):
        known = known_item_pairs(users, n)
        print(f"   {n} known item(s): collaborative filtering {hit_rate_known(rec.cf, known):5.1%}   popularity {hit_rate_known(rec.popularity, known):5.1%}   ({len(known)} users)")

    print("\n--- SHOW IT BREAKS 2: a brand-new newsletter nobody has subscribed to")
    rec.add_item("tech-digest-new", "tech")
    in_any = any("tech-digest-new" in rec.cf(p, 10) for p in users.values())
    print(f"# < is it in anybody's collaborative-filtering list? {in_any}")
    print("--- THE FIX: one slot of five goes to a new item that matches the reader's main topic")
    print("# < blended list for a tech reader:", rec.blend({"tech-digest-0", "tech-digest-3"}))
    print("(it lands in the last slot; where an exploration slot goes matters, and a real system would also LOG who saw it and who subscribed)")

    if client is None:
        print("\n(run with --cluster to see the same ideas on OpenSearch)")
        return 0
    print("\n--- THE SAME IDEAS ON OPENSEARCH")
    docs = [{"user": u, "items": sorted(p)} for u, p in users.items()]
    client.recreate_index("readers", {"settings": ONE_SHARD, "mappings": {"dynamic": "strict", "properties": {"user": {"type": "keyword"}, "items": {"type": "keyword"}}}})
    results = client.index_docs("readers", docs, id_key="user")
    print(f"# > bulk {len(docs)} readers, one document each, with their subscriptions as a keyword array   # < failures {sum(len(r.failures) for r in results)}")

    _, resp = client.search("readers", {"size": 0, "aggs": {"top": {"terms": {"field": "items", "size": 5}}}})
    popular = [b["key"] for b in resp["aggregations"]["top"]["buckets"]]
    print("# > a terms aggregation over all readers   # < the most popular (the cold-start fallback):", popular)

    picks = {"tech-digest-0", "tech-digest-3"}
    body = {"size": 0, "query": {"terms": {"items": sorted(picks)}},
            "aggs": {"also": {"significant_terms": {"field": "items", "size": 5 + len(picks), "min_doc_count": 1, "exclude": sorted(picks)}}}}
    _, resp = client.search("readers", body)
    also = [b["key"] for b in resp["aggregations"]["also"]["buckets"]][:5]
    print(f"# > significant_terms among readers who have {sorted(picks)}   # < {also}")
    print(f"  the local item-to-item answer for the same picks:                                  {rec.cf(picks)}")

    status, resp = client.search("emails", {"size": 1, "query": {"match_all": {}}}, check=False)
    hit_list = resp.get("hits", {}).get("hits", []) if isinstance(resp, dict) else []
    if status == 200 and hit_list:
        doc_id = hit_list[0]["_id"]
        body = {"size": 4, "_source": ["subject"], "query": {"more_like_this": {"fields": ["subject", "body"], "like": [{"_index": "emails", "_id": doc_id}],
                                                                                "min_term_freq": 1, "min_doc_freq": 1}}}
        _, resp = client.search("emails", body)
        print(f"\n# > more_like_this for the email {doc_id}: content-based, so an item with NO interactions can still be matched")
        for h in resp["hits"]["hits"]:
            print(f"# <   {h['_id']}  {h['_score']:.2f}  {h['_source'].get('subject')}")
    else:
        print("\n(the 'emails' index is not loaded, so the more_like_this demonstration is skipped: python3 scripts/load_emails.py path/to/emails.csv)")
    return 0


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("scenario", choices=["a", "b", "c", "all"])
    p.add_argument("--cluster", action="store_true", help="scenario c: also run the OpenSearch part")
    p.add_argument("--index", default="emails", help="scenario b: the index of emails")
    p.add_argument("--target", type=float, default=6.0, help="scenario b: how many seconds the heavy query should take")
    p.add_argument("--contend", type=int, default=0, help="scenario b: also run N heavy queries at once")
    a = p.parse_args()
    client = OpenSearch()
    code = 0
    try:
        if a.scenario in ("a", "all"):
            scenario_a(client)
        if a.scenario in ("b", "all"):
            code |= scenario_b(client, a.index, a.target, a.contend)
        if a.scenario in ("c", "all"):
            code |= scenario_c(client if (a.cluster or a.scenario == "all") else None)
    except OpenSearchUnavailable as err:
        print(err)
        return 2
    return code


if __name__ == "__main__":
    sys.exit(main())
