#!/usr/bin/env python3
"""
delete_index: delete one or more OpenSearch indexes of THIS project from the domain. The only destructive command in the repo, so it is cautious.

    python3 scripts/delete_index.py week8-mail-rebuild              shows what it WOULD delete (the index and its document count) and deletes nothing
    python3 scripts/delete_index.py week8-mail-rebuild --yes        deletes it, then checks that it is gone

WHY IT EXISTS. An index lives in the DOMAIN, not in the stack: `cdk destroy` deletes the tables, the queues, the Lambdas and the API of the Week 8 stack, but
the index (and the domain) stay. So (1) the side index that `scripts/reindex.py --index week8-mail-rebuild` makes has to be deleted by hand, and (2) after a
destroy and a fresh deploy, an index left over from the earlier deployment would still be there, holding mail the new table does not (health_check says so).

SAFETY. The Week 9 domain also holds other indexes (emails, gate-emails ...). This command only accepts names that start with "week8-", one concrete name
at a time: no wildcards, no commas, no _all, nothing else. It checks every name BEFORE touching any, deletes nothing without --yes, and reports a name that
does not exist as "nothing to delete" (not as an error).

The address of the domain: --endpoint, else OPENSEARCH_URL, else the stack's SearchEndpoint output (scripts/env.sh sets OPENSEARCH_URL).
Needs: boto3 and AWS credentials that may delete in the domain (your own administrator identity may).
Exit code: 0 when every named index is gone (or was never there) or, without --yes, when nothing was refused; 1 otherwise.
"""
import argparse
import os
import re
import sys
import urllib.parse

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "lambdas", "indexer"))
sys.path.insert(0, HERE)
try:
    from search_client import SearchClient, SearchError                  # noqa: E402
except ImportError:
    sys.exit("delete_index.py shares code with the Indexer Lambda, so it must run inside the FULL email-key folder, with scripts/ next to lambdas/indexer/. "
             "Unzip email-key-with-search.zip and run it from there, as: python3 scripts/delete_index.py")

ALLOWED = re.compile(r"^week8-[a-z0-9][a-z0-9._-]{0,200}$")


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("indexes", nargs="+", metavar="INDEX", help="the index names to delete; each must start with week8-")
    ap.add_argument("--yes", action="store_true", help="really delete (without it, only show what would be deleted)")
    ap.add_argument("--endpoint", help="the domain's address (default: OPENSEARCH_URL, else the stack's SearchEndpoint output)")
    ap.add_argument("--stack", default="Week8StreamStack")
    ap.add_argument("--region", default=os.environ.get("AWS_REGION") or os.environ.get("AWS_DEFAULT_REGION") or "us-east-1")
    args = ap.parse_args(argv)
    refused = [name for name in args.indexes if not ALLOWED.match(name)]
    if refused:
        print(f"REFUSED: {', '.join(repr(n) for n in refused)}. Only names that start with 'week8-' (one concrete name each, no wildcards) are accepted: "
              "the domain also holds indexes of other projects. Nothing was deleted.")
        return 1
    endpoint = args.endpoint or os.environ.get("OPENSEARCH_URL")
    if not endpoint:
        try:
            from reindex import stack_output
            endpoint = stack_output(args.stack, args.region, "SearchEndpoint")
        except ImportError:
            endpoint = None
    if not endpoint:
        sys.exit("no domain address: pass --endpoint, set OPENSEARCH_URL (source scripts/env.sh does), or use a stack deployed with -c search_endpoint=...")
    found = re.search(r"\.([a-z0-9-]+)\.es\.amazonaws\.com", endpoint)
    region = found.group(1) if found else args.region
    print(f"DELETE INDEX  on {endpoint}" + ("" if args.yes else "   (nothing is deleted without --yes)"))
    ok = True
    try:
        for name in args.indexes:
            client = SearchClient(endpoint, name, region=region)
            count = client.count()
            if count is None:
                print(f"  {name}: does not exist, nothing to delete")
                continue
            if not args.yes:
                print(f"  {name}: exists with {count:,} documents: WOULD DELETE (add --yes)")
                continue
            status, answer = client.request("DELETE", "/" + urllib.parse.quote(name, safe=""))
            gone = client.request("GET", "/" + urllib.parse.quote(name, safe=""))[0] == 404
            if status == 200 and gone:
                print(f"  {name}: deleted ({count:,} documents), and confirmed gone")
            else:
                ok = False
                print(f"  {name}: NOT deleted: the domain answered {status} {str(answer)[:120]}")
    except SearchError as exc:
        print(f"  STOPPED: {exc}")
        return 1
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
