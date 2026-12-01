#!/usr/bin/env python3
"""index_count: ask the search domain how many messages the index holds. The request is SIGNED with YOUR AWS credentials, like every request to the domain.

    python3 scripts/index_count.py                     the domain's address is read from the stack's SearchBackend output
    python3 scripts/index_count.py --expect 4950       also says whether the count is what you expect (exit code 1 if not)
    OPENSEARCH_URL=https://search-... python3 scripts/index_count.py      use this address instead

Exit code 0 when the count was read (and matches --expect, if given), 1 when it does not match or the index does not exist, 2 when the domain could not be reached.
"""
import argparse
import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(HERE, "..", "handler"))
import gate_demo as D
from search_client import SearchClient, SearchError


def find_domain(stack, region, endpoint=None, index=None):
    """(endpoint, index): from the arguments, else OPENSEARCH_URL, else the SearchBackend output of the stack ('opensearch ADDRESS index NAME')."""
    endpoint = endpoint or os.environ.get("OPENSEARCH_URL")
    if endpoint:
        return endpoint, index or "gate-emails"
    outputs = D.aws(["cloudformation", "describe-stacks", "--stack-name", stack, "--region", region, "--query", "Stacks[0].Outputs[?OutputKey=='SearchBackend'].OutputValue"])
    match = re.match(r"opensearch (\S+) index (\S+)", outputs[0] if outputs else "")
    if not match:
        sys.exit(f"the stack {stack} does not run with OpenSearch (its SearchBackend output says {outputs[0] if outputs else 'nothing'}): deploy with -c search=true, or pass --endpoint")
    return match.group(1), index or match.group(2)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--stack", default="Week10GateStack")
    ap.add_argument("--region", default="us-east-1")
    ap.add_argument("--endpoint", help="the domain's address (https://...); default: OPENSEARCH_URL, else the stack's output")
    ap.add_argument("--index", help="the index name (default: the one in the stack's output, gate-emails)")
    ap.add_argument("--expect", type=int, help="the count you expect")
    args = ap.parse_args(argv)
    endpoint, index = find_domain(args.stack, args.region, args.endpoint, args.index)
    client = SearchClient(endpoint, index, region=args.region)
    try:
        status, body = client.request("GET", f"/{index}/_count")
    except SearchError as e:
        print(f"could not reach {endpoint}: {e}")
        return 2
    if status == 404:
        print(f"the index {index} does not exist on {endpoint} (nothing has been indexed yet)")
        return 1
    if status != 200:
        print(f"the domain answered {status}: {body}")
        return 2 if status in (401, 403) else 1
    count = body["count"]
    print(f"index {index} on {endpoint}: {count:,} messages")
    if args.expect is not None:
        if count == args.expect:
            print(f"matches the {args.expect:,} expected")
        else:
            print(f"DIFFERENT from the {args.expect:,} expected (a difference of {count - args.expect:+,}; messages posted by hand, such as the curl walkthrough's, would explain a small positive one)")
            return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
