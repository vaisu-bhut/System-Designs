"""
aws_check: the first thing to run once the AWS domain exists, and a quick sanity check at any time.

    export OPENSEARCH_URL=https://search-week9-search-xxxx.us-east-1.es.amazonaws.com        (the DomainUrl output of the stack)
    python3 scripts/aws_check.py

It prints, in this order, and why:
  1. how the client authenticates (for an AWS address: every request is signed with your AWS credentials)
  2. the cluster's own description: engine version and Lucene version (AWS offers 3.6 and 3.7; the Docker container in class is 3.9.0)
  3. health, nodes and indexes: the same information the AWS console and CloudWatch summarize
  4. THE SECURITY CHECK: the same request sent WITHOUT a signature. The domain must refuse it (HTTP 401 or 403). If it answers 200, the domain is open to anyone on the internet.

Exit code 0: the signed request worked and the unsigned one was refused. 1: something is wrong (the message says what). 2: could not even connect or sign.
"""
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "scripts"))
from os_client import OpenSearch, OpenSearchAuthError, OpenSearchError, OpenSearchUnavailable   # noqa: E402


def main():
    try:
        client = OpenSearch()
        print(f"endpoint      : {client.url}")
        print(f"authentication: {client.describe_auth()}")
        try:
            info = client.info()
        except OpenSearchError as err:
            if err.status in (401, 403):
                print(f"\nThe domain REFUSED the signed request (HTTP {err.status}): {err.body}")
                print("Usual causes: your AWS identity is not allowed es:ESHttp* (an administrator is), the credentials belong to another account,")
                print("they have expired (aws sso login), the region is wrong, or the computer's clock is more than 5 minutes off.")
                return 1
            raise
        version = info.get("version", {})
        print(f"engine        : {version.get('distribution')} {version.get('number')}, Lucene {version.get('lucene_version')}")
        health = client.get("/_cluster/health")[1]
        print(f"health        : {health.get('status')}, {health.get('number_of_nodes')} node(s), {health.get('active_shards')} active shard(s), {health.get('unassigned_shards')} unassigned")
        nodes = client.get("/_cat/nodes", params={"format": "json", "h": "name,node.role,heap.percent,ram.percent,cpu"})[1]
        for n in nodes if isinstance(nodes, list) else []:
            print(f"node          : {n.get('name')}  roles {n.get('node.role')}  heap {n.get('heap.percent')}%  ram {n.get('ram.percent')}%  cpu {n.get('cpu')}%")
        indexes = client.get("/_cat/indices", params={"format": "json", "h": "index,health,docs.count,store.size"})[1]
        shown = [i for i in indexes if isinstance(i, dict) and not str(i.get("index", "")).startswith(".")] if isinstance(indexes, list) else []
        print(f"indexes       : {len(shown)} of yours" + ("" if shown else " (none yet)"))
        for i in shown:
            print(f"                {i.get('index')}: {i.get('docs.count')} documents, {i.get('store.size')}, health {i.get('health')}")

        print("\nSECURITY CHECK: the same address, but UNSIGNED")
        status, body = OpenSearch(client.url, auth="none").request("GET", "/", check=False)
        if status in (401, 403):
            message = body.get("Message") or body.get("message") if isinstance(body, dict) else body
            print(f"  refused with HTTP {status}, as it should be: {str(message)[:200]}")
            return 0
        print(f"  WARNING: an UNSIGNED request was answered with HTTP {status}. The domain is open to anyone who knows its address. Destroy it or fix its access policy.")
        return 1
    except (OpenSearchUnavailable, OpenSearchAuthError) as err:
        print(err)
        return 2


if __name__ == "__main__":
    sys.exit(main())
