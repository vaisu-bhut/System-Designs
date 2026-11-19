"""
it_opensearch: the INTEGRATION script. Run it against a REAL OpenSearch (the Docker container from the README). It checks the claims the
lecture marks "to confirm on the cluster", and prints PASS, FAIL or OBSERVED for each.

    python3 tests/it_opensearch.py

  PASS      the cluster did what the lecture says it does
  FAIL      the cluster did something else: the lecture needs correcting (or the script has a bug: read the detail)
  OBSERVED  a measurement to read, not a yes or no (for example, how far real BM25 scores drift from the textbook formula)

It creates indexes whose names start with it_ and deletes them at the end. At the bottom it prints a block to paste back.
A PASS against the stand-in server in tests/fake_opensearch.py means NOTHING about OpenSearch: only a real cluster counts.
"""
import os
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "scripts"))
from lib.mini_search import MiniIndex, TINY                                     # noqa: E402
from os_client import OpenSearch, OpenSearchUnavailable                          # noqa: E402
from break_scenarios import calibrate, heavy_body, timed                         # noqa: E402

ONE_SHARD = {"number_of_shards": 1, "number_of_replicas": 0}
ROWS = []


def report(status, name, detail=""):
    ROWS.append((status, name, detail))
    print(f"[{status:8}] {name}" + (f"\n           {detail}" if detail else ""), flush=True)


def safe(fn, client):
    try:
        fn(client)
    except OpenSearchUnavailable:
        raise
    except Exception as err:                                     # a crash is a FAIL with the reason, never a silent stop
        report("FAIL", fn.__name__, f"{type(err).__name__}: {err}")


def total_hits(resp):
    total = resp.get("hits", {}).get("total", {})
    return total.get("value") if isinstance(total, dict) else total


# ------------------------------------------------------------------------------------------------------------------------
def check_version(c):
    info = c.info()
    v = info.get("version", {})
    report("OBSERVED", "the cluster and its version (pin this image version for class)",
           f"distribution {v.get('distribution')}, version {v.get('number')}, lucene {v.get('lucene_version')}, build {v.get('build_type')}")


def check_defaults(c):
    _, resp = c.get("/_cluster/settings", params={"include_defaults": "true", "flat_settings": "true"})
    merged = {**resp.get("defaults", {}), **resp.get("persistent", {}), **resp.get("transient", {})}
    keys = ["search.cancel_after_time_interval", "search.default_allow_partial_results", "search.low_level_cancellation", "search.allow_expensive_queries"]
    report("OBSERVED", "the search settings the lecture quotes (documented: cancel_after_time_interval -1 = no timeout; the 3.9 docs page is ambiguous about partial results)",
           "; ".join(f"{k} = {merged.get(k, 'not listed')}" for k in keys))


def check_bm25_ranking(c):
    c.recreate_index("it_bm25", {"settings": {"index": ONE_SHARD}, "mappings": {"properties": {"text": {"type": "text"}}}})
    c.index_docs("it_bm25", [{"id": k, "text": v} for k, v in TINY.items()], id_key="id")
    mini = MiniIndex()
    for k, v in TINY.items():
        mini.add(k, v)
    expected = mini.search("invoice payment", 8)
    _, resp = c.search("it_bm25", {"size": 8, "explain": True, "query": {"match": {"text": "invoice payment"}}})
    got = [(h["_id"], h["_score"]) for h in resp["hits"]["hits"]]
    same_order = [d for d, _ in got] == [d for d, _ in expected]
    pairs = ", ".join(f"{d}: cluster {s:.4f} vs mini {dict(expected).get(d, float('nan')):.4f}" for d, s in got)
    report("PASS" if same_order else "FAIL", "BM25: the real ranking of 'invoice payment' equals the teaching engine's ranking",
           f"cluster order {[d for d, _ in got]} / mini order {[d for d, _ in expected]}")
    report("OBSERVED", "BM25: real scores next to the exact arithmetic (Lucene stores document length in a compressed form, so small drift is expected)", pairs)
    expl = resp["hits"]["hits"][0].get("_explanation", {})
    report("OBSERVED", "explain=true: the top-level description of the best hit (the notebook's explain() imitates this)", f"{expl.get('description')!r}, value {expl.get('value')}")


def check_idempotent_id(c):
    c.recreate_index("it_idem", {"settings": {"index": ONE_SHARD}, "mappings": {"properties": {"text": {"type": "text"}}}})
    r1 = c.put("/it_idem/_doc/m1", {"text": "invoice 77 payment due"})[1].get("result")
    r2 = c.put("/it_idem/_doc/m1", {"text": "invoice 77 payment received"})[1].get("result")
    c.refresh("it_idem")
    n = c.count("it_idem")
    report("PASS" if (r1, r2, n) == ("created", "updated", 1) else "FAIL", "indexing under the same document id replaces instead of duplicating (the Week 8 idempotency, for free)",
           f"first write: {r1}, second write: {r2}, documents in the index: {n}")


def check_bulk_errors_flag(c):
    c.recreate_index("it_strict", {"settings": {"index": ONE_SHARD}, "mappings": {"dynamic": "strict", "properties": {"a": {"type": "keyword"}}}})
    result = c.bulk([({"index": {"_index": "it_strict", "_id": "1"}}, {"a": "ok"}), ({"index": {"_index": "it_strict", "_id": "2"}}, {"a": "ok", "zzz": 1})])
    f = result.first_failure or {}
    ok = result.status == 200 and result.errors and len(result.failures) == 1 and f.get("type") == "strict_dynamic_mapping_exception"
    report("PASS" if ok else "FAIL", "a bulk request with one bad document answers HTTP 200, with errors=true and the failure inside the items",
           f"HTTP {result.status}, errors={result.errors}, succeeded {result.succeeded}, failed {len(result.failures)}, first failure {f}")
    status, resp = c.put("/it_strict/_doc/3", {"a": "ok", "zzz": 1}, check=False)
    err = resp.get("error", {}) if isinstance(resp, dict) else {}
    report("PASS" if status == 400 and err.get("type") == "strict_dynamic_mapping_exception" else "FAIL",
           "a single document with an undeclared field is refused with HTTP 400 and strict_dynamic_mapping_exception", f"HTTP {status}, type {err.get('type')}")


def check_mapping_limit(c):
    c.recreate_index("it_limit", {"settings": {"index": {**ONE_SHARD, "mapping": {"total_fields": {"limit": 10}}}}})
    result = c.bulk([({"index": {"_index": "it_limit", "_id": str(i)}}, {"attrs": {f"k{i}": i}}) for i in range(30)])
    c.refresh("it_limit")
    f = result.first_failure or {}
    has_text = "total fields" in (f.get("reason") or "").lower()
    report("PASS" if (result.status == 200 and result.errors and has_text) else "FAIL",
           "exceeding index.mapping.total_fields.limit (set to 10 here to be quick; the default is 1000) fails documents INSIDE an HTTP 200 bulk response",
           f"HTTP {result.status}, errors={result.errors}, accepted {result.succeeded} of 30, first failure type {f.get('type')}, reason {f.get('reason')!r}")


def check_flat_object(c):
    c.recreate_index("it_flat", {"settings": {"index": ONE_SHARD}, "mappings": {"properties": {"attrs": {"type": "flat_object"}}}})
    c.put("/it_flat/_doc/1", {"attrs": {"color": "red", "size": "9"}}, params={"refresh": "true"})
    status, resp = c.search("it_flat", {"query": {"match": {"attrs.color": "red"}}}, check=False)
    hits = total_hits(resp) if isinstance(resp, dict) else None
    report("PASS" if status == 200 and hits == 1 else "FAIL", "flat_object: a document with arbitrary keys indexes, and a sub-field can be matched with dot notation",
           f"HTTP {status}, hits {hits}" + ("" if status == 200 else f", {resp}"))


def check_refresh(c):
    c.recreate_index("it_refresh", {"settings": {"index": {**ONE_SHARD, "refresh_interval": "-1"}}, "mappings": {"properties": {"text": {"type": "text"}}}})
    c.put("/it_refresh/_doc/1", {"text": "invoice"})
    before = total_hits(c.search("it_refresh", {"query": {"match": {"text": "invoice"}}})[1])
    c.refresh("it_refresh")
    after = total_hits(c.search("it_refresh", {"query": {"match": {"text": "invoice"}}})[1])
    report("PASS" if (before, after) == (0, 1) else "FAIL", "a written document is not searchable until a refresh (automatic refresh switched off here, to make it deterministic)",
           f"hits before the refresh: {before}, after: {after}")


def check_segments(c):
    c.recreate_index("it_seg", {"settings": {"index": {**ONE_SHARD, "refresh_interval": "-1"}}, "mappings": {"properties": {"text": {"type": "text"}}}})
    c.index_docs("it_seg", [{"id": i, "text": f"email number {i}"} for i in range(20)], id_key="id", refresh=True)
    c.index_docs("it_seg", [{"id": i, "text": f"email number {i} UPDATED"} for i in range(10)], id_key="id", refresh=True)
    _, segs = c.get("/_cat/segments/it_seg", params={"format": "json"})
    count = sum(int(s.get("docs.count", 0)) for s in segs)
    deleted = sum(int(s.get("docs.deleted", 0)) for s in segs)
    report("PASS" if deleted >= 1 else "OBSERVED", "updates leave deleted copies behind in immutable segments until a merge cleans them up",
           f"segments {len(segs)}, docs.count {count}, docs.deleted {deleted} (20 documents, 10 of them updated; {c.count('it_seg')} documents visible)")


def check_timeouts(c):
    c.recreate_index("it_heavy", {"settings": {"index": ONE_SHARD}, "mappings": {"properties": {"hour": {"type": "integer"}}}})
    c.index_docs("it_heavy", [{"id": i, "hour": i % 24} for i in range(3000)], id_key="id")
    n, per_unit = calibrate(c, "it_heavy", target=3.0)
    t_full, s_full, r_full = timed(c, "it_heavy", heavy_body(n))
    report("OBSERVED", "the heavy script_score query with no timeout (the documented default is no timeout)",
           f"n = {n:,}, HTTP {s_full}, {t_full:.1f} s, timed_out={r_full.get('timed_out') if isinstance(r_full, dict) else None}")
    t_to, s_to, r_to = timed(c, "it_heavy", {**heavy_body(n), "timeout": "300ms"})
    shorter = t_to < t_full * 0.8
    report("PASS" if shorter else "OBSERVED", "a request timeout of 300 ms makes the heavy query return sooner (best effort)",
           f"HTTP {s_to}, {t_to:.1f} s against {t_full:.1f} s, timed_out={r_to.get('timed_out') if isinstance(r_to, dict) else None}, "
           f"hits returned {len(r_to.get('hits', {}).get('hits', [])) if isinstance(r_to, dict) else None}")
    t_ca, s_ca, r_ca = timed(c, "it_heavy", heavy_body(n), cancel_after_time_interval="300ms")
    err = r_ca.get("error") if isinstance(r_ca, dict) else None
    report("PASS" if (t_ca < t_full * 0.8) else "OBSERVED", "cancel_after_time_interval=300ms stops the request (expected: an error, not partial hits)",
           f"HTTP {s_ca}, {t_ca:.1f} s, error type {err.get('type') if isinstance(err, dict) else err}")


def check_recommendation_aggs(c):
    c.recreate_index("it_readers", {"settings": {"index": ONE_SHARD}, "mappings": {"properties": {"user": {"type": "keyword"}, "items": {"type": "keyword"}}}})
    docs = [{"user": f"a{i}", "items": ["a", "b", "c"] + (["x"] if i % 5 == 0 else [])} for i in range(15)] + \
           [{"user": f"z{i}", "items": ["x", "y", "z"] + (["a"] if i % 5 == 0 else [])} for i in range(15)]
    c.index_docs("it_readers", docs, id_key="user")
    body = {"size": 0, "query": {"terms": {"items": ["a"]}}, "aggs": {"also": {"significant_terms": {"field": "items", "size": 5, "min_doc_count": 1, "exclude": ["a"]}}}}
    status, resp = c.search("it_readers", body, check=False)
    buckets = [b["key"] for b in resp.get("aggregations", {}).get("also", {}).get("buckets", [])] if isinstance(resp, dict) else []
    report("PASS" if status == 200 and buckets[:2] and set(buckets[:2]) <= {"b", "c"} else "FAIL",
           "significant_terms: among readers who have 'a', the items unusually common are 'b' and 'c' (not 'x', 'y', 'z')", f"HTTP {status}, buckets {buckets}")
    c.recreate_index("it_mlt", {"settings": {"index": ONE_SHARD}, "mappings": {"properties": {"text": {"type": "text"}}}})
    c.index_docs("it_mlt", [{"id": "1", "text": "invoice payment due friday budget"}, {"id": "2", "text": "invoice payment overdue notice budget"},
                            {"id": "3", "text": "weekly newsletter travel deals"}, {"id": "4", "text": "lunch on monday"}], id_key="id")
    body = {"query": {"more_like_this": {"fields": ["text"], "like": [{"_index": "it_mlt", "_id": "1"}], "min_term_freq": 1, "min_doc_freq": 1}}}
    status, resp = c.search("it_mlt", body, check=False)
    ids = [h["_id"] for h in resp.get("hits", {}).get("hits", [])] if isinstance(resp, dict) else []
    report("PASS" if status == 200 and ids[:1] == ["2"] else "FAIL", "more_like_this: the email most like #1 (invoice payment ... budget) is #2", f"HTTP {status}, ids {ids}")


CHECKS = [check_version, check_defaults, check_bm25_ranking, check_idempotent_id, check_bulk_errors_flag, check_mapping_limit, check_flat_object,
          check_refresh, check_segments, check_timeouts, check_recommendation_aggs]


def main():
    c = OpenSearch()
    print(f"integration checks against {c.url}\n")
    try:
        c.info()
    except OpenSearchUnavailable as err:
        print(err)
        return 2
    for fn in CHECKS:
        safe(fn, c)
    for name in ("it_bm25", "it_idem", "it_strict", "it_limit", "it_flat", "it_refresh", "it_seg", "it_heavy", "it_readers", "it_mlt"):
        c.delete(f"/{name}", check=False)
    counts = {s: sum(1 for r in ROWS if r[0] == s) for s in ("PASS", "FAIL", "OBSERVED")}
    print(f"\n{counts['PASS']} PASS, {counts['FAIL']} FAIL, {counts['OBSERVED']} OBSERVED")
    print("\n===== PASTE THIS BACK =====")
    for status, name, detail in ROWS:
        print(f"[{status}] {name}\n    {detail}")
    print("===== END =====")
    return 1 if counts["FAIL"] else 0


if __name__ == "__main__":
    sys.exit(main())
