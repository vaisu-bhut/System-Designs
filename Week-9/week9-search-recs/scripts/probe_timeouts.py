"""
probe_timeouts: does a search timeout actually STOP the work? And does the answer change with the size of the index?

    python3 scripts/probe_timeouts.py                                  sizes 3,000, 20,000 and 100,000 documents
    python3 scripts/probe_timeouts.py --sizes 3000,50000 --limit-ms 500 --target 3

WHY THIS EXISTS. On a real OpenSearch 3.9.0 with 3,000 documents, a request timeout of 300 ms did NOT shorten a 2.7-second query: it ran to the
end and then said timed_out=true, and cancel_after_time_interval=300ms also ran to the end and then failed with HTTP 500. On 495,000 documents
the same limits DID take effect (a 10.8-second query stopped after 1.4 s, and the cancel after 1.3 s). Something between those two sizes decides it.

THE EXPERIMENT. For each index size the heavy query is calibrated to the SAME unlimited duration (--target, 3 seconds by default), so that the
only thing that differs between the rows is the number of documents. Then it runs three ways: no limit, a request timeout, and a cancel.
Read the table: "shortened" means the limited request took under 80 percent of the unlimited one; "n/a" means the unlimited query finished
within the limit, so there was nothing to shorten.
"""
import argparse
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "scripts"))
from os_client import OpenSearch, OpenSearchUnavailable                    # noqa: E402
from break_scenarios import calibrate, error_cause, heavy_body, timed      # noqa: E402

ONE_SHARD = {"number_of_shards": 1, "number_of_replicas": 0}


def build(client, size):
    index = f"probe_{size}"
    client.recreate_index(index, {"settings": {"index": {**ONE_SHARD, "refresh_interval": "-1"}}, "mappings": {"properties": {"hour": {"type": "integer"}}}})
    for start in range(0, size, 5000):
        stop = min(size, start + 5000)
        client.bulk([({"index": {"_index": index, "_id": str(i)}}, {"hour": i % 24}) for i in range(start, stop)])
    client.refresh(index)
    segments = client.get(f"/_cat/segments/{index}", params={"format": "json"})[1]
    return index, len(segments)


def verdict(limited, unlimited, limit_s):
    if unlimited < 2 * limit_s:
        return "n/a (it finished within the limit)"
    return "shortened" if limited < 0.8 * unlimited else "NOT shortened"


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--sizes", default="3000,20000,100000", help="comma-separated numbers of documents")
    p.add_argument("--target", type=float, default=3.0, help="how many seconds the UNLIMITED query should take on every index (default 3)")
    p.add_argument("--n", type=int, default=None, help="use this fixed loop length instead of calibrating each index")
    p.add_argument("--limit-ms", type=int, default=500, help="the timeout and the cancel interval, in milliseconds")
    p.add_argument("--keep", action="store_true", help="keep the probe_* indexes afterwards")
    a = p.parse_args()
    client = OpenSearch()
    limit = f"{a.limit_ms}ms"
    limit_s = a.limit_ms / 1000.0
    print(f"the limit under test: {limit}; the unlimited query is calibrated to about {a.target:.0f} s on every index\n")
    created = []
    try:
        for size in [int(s) for s in a.sizes.split(",")]:
            index, segments = build(client, size)
            created.append(index)
            n = a.n if a.n else calibrate(client, index, a.target)[0]
            t0, s0, r0 = timed(client, index, heavy_body(n))
            t1, s1, r1 = timed(client, index, {**heavy_body(n), "timeout": limit})
            t2, s2, r2 = timed(client, index, heavy_body(n), cancel_after_time_interval=limit)
            timed_out = r1.get("timed_out") if isinstance(r1, dict) else "?"
            print(f"{size:>9,} documents, {segments} segment(s), n = {n:,} steps each")
            print(f"            no limit : {t0:5.1f} s")
            print(f"            timeout  : {t1:5.1f} s  {verdict(t1, t0, limit_s)}; timed_out={timed_out}")
            print(f"            cancel   : {t2:5.1f} s  {verdict(t2, t0, limit_s)}; HTTP {s2}" + (f"; {error_cause(r2)}" if error_cause(r2) else ""), flush=True)
    except OpenSearchUnavailable as err:
        print(err)
        return 2
    finally:
        if not a.keep:
            for index in created:
                client.delete(f"/{index}", check=False)
    print("\nIf 'NOT shortened' appears on small indexes and 'shortened' on large ones, the clock is checked between batches of documents, and a small index is a single batch.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
