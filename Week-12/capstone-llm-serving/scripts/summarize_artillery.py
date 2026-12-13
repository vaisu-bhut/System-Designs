"""Summarize Artillery reports for the TAs: one table row per run.

  artillery run --target http://$ALB_DNS --output load-test/results/aws-containment.json load-test/load-test-containment.yml
  artillery run --target http://$ALB_DNS --output load-test/results/aws-collapse.json load-test/load-test.yml
  python scripts/summarize_artillery.py "load-test/results/aws-*.json" --append load-test/results/numbers-aws.md

Prints a Markdown table: requests sent; answered (2xx), turned away (429),
server errors (5xx) and client-side failures (timeouts, resets: no HTTP
status at all); response times of the answers and of the refusals.
--append SHEET also adds it, under a dated "Results" heading, to the
numbers sheet that calibrate_load_tests.py wrote for these files.
Exit status 1 if any run had a 5xx or a client-side failure.
"""
import argparse
import datetime
import glob
import json
import os
import sys


def summarize(path: str) -> dict:
    with open(path, encoding="utf-8") as f:
        agg = json.load(f)["aggregate"]
    counters = agg.get("counters", {})
    summaries = agg.get("summaries", {})
    codes = {k.rsplit(".", 1)[-1]: v for k, v in counters.items() if k.startswith("http.codes.")}
    errors = {k[len("errors."):]: v for k, v in counters.items() if k.startswith("errors.")}

    def seconds(name):
        s = summaries.get(name)
        return None if not s else {q: s.get(q, 0) / 1000.0 for q in ("median", "p95", "max")}

    return {
        "run": os.path.splitext(os.path.basename(path))[0],
        "requests": counters.get("http.requests", 0),
        "ok": sum(v for k, v in codes.items() if k.startswith("2")),
        "shed": codes.get("429", 0),
        "other_4xx": sum(v for k, v in codes.items() if k.startswith("4") and k != "429"),
        "server_errors": sum(v for k, v in codes.items() if k.startswith("5")),
        "client_failures": sum(errors.values()),
        "errors": errors,
        "answered_s": seconds("http.response_time.2xx"),
        "refused_s": seconds("http.response_time.4xx"),
        "started_ms": agg.get("firstCounterAt"),
        "ended_ms": agg.get("lastCounterAt"),
    }


def fmt(t) -> str:
    return "-" if not t else "{:.1f} / {:.1f} / {:.1f} s".format(t["median"], t["p95"], t["max"])


def table(rows: list) -> str:
    out = ["| Run | Requests | Answered (2xx) | Turned away (429) | Other 4xx | 5xx | Client failures "
           "| Answers: median / p95 / max | Refusals: median / p95 / max |",
           "|---|---:|---:|---:|---:|---:|---:|---|---|"]
    for r in rows:
        failures = str(r["client_failures"]) + (" ({})".format(", ".join(
            "{} {}".format(v, k) for k, v in sorted(r["errors"].items()))) if r["errors"] else "")
        out.append("| {} | {} | {} | {} | {} | {} | {} | {} | {} |".format(
            r["run"], r["requests"], r["ok"], r["shed"], r["other_4xx"], r["server_errors"], failures,
            fmt(r["answered_s"]), fmt(r["refused_s"])))
    return "\n".join(out)


def when(rows: list) -> str:
    """When the runs happened, from the reports themselves."""
    starts = [r["started_ms"] for r in rows if r.get("started_ms")]
    ends = [r["ended_ms"] for r in rows if r.get("ended_ms")]
    if not (starts and ends):
        return "added " + datetime.datetime.now().strftime("%Y-%m-%d %H:%M")
    first, last = (datetime.datetime.fromtimestamp(t / 1000.0) for t in (min(starts), max(ends)))
    return "runs from {} to {}".format(first.strftime("%Y-%m-%d %H:%M"), last.strftime("%H:%M"))


def verdict(rows: list) -> str:
    bad = [r["run"] for r in rows if r["server_errors"] or r["client_failures"]]
    if bad:
        return "5xx or client-side failures in: " + ", ".join(bad)
    return "No 5xx and no client-side failures: every request was answered or turned away with a 429."


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("reports", nargs="+", help="Artillery --output JSON files (globs allowed)")
    ap.add_argument("--append", metavar="SHEET", help="also add the table to this numbers sheet")
    args = ap.parse_args()
    paths = [p for arg in args.reports for p in sorted(glob.glob(arg))]   # Windows shells don't expand *
    if not paths:
        sys.exit("no report matches " + " ".join(args.reports))
    rows = [summarize(p) for p in paths]
    print(table(rows))
    print("\n" + verdict(rows))
    if args.append:
        with open(args.append, "a", encoding="utf-8", newline="\n") as f:
            f.write("\n## Results: {}\n\n{}\n\n{}\n".format(when(rows), table(rows), verdict(rows)))
        print("added to " + args.append)
    if any(r["server_errors"] or r["client_failures"] for r in rows):
        sys.exit(1)


if __name__ == "__main__":
    main()
