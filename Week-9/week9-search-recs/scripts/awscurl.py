"""
awscurl: curl for a cluster that needs SIGNED requests. It works on the local Docker cluster too, with the same command.

    python3 scripts/awscurl.py GET /emails/_count
    python3 scripts/awscurl.py POST /emails/_search '{"size": 3, "query": {"match": {"subject": "report"}}}'
    python3 scripts/awscurl.py POST /emails/_search @query.json              (the body from a file)
    echo '{"size": 1}' | python3 scripts/awscurl.py POST /emails/_search -   (the body from standard input)
    python3 scripts/awscurl.py GET '/_cat/indices?v'                         (a query string goes in the path)
    python3 scripts/awscurl.py POST /_bulk @actions.ndjson --ndjson          (a bulk body: one JSON object per line)

The address and the way of authenticating come from the same environment as every other script (OPENSEARCH_URL and so on, see scripts/os_client.py):
with OPENSEARCH_URL unset it talks to http://localhost:9200 with no authentication; for an address ending in .amazonaws.com it signs every request.

Output: the answer goes to standard output (JSON is pretty-printed, so it can be piped or saved); a first line naming what was sent and the HTTP status go to
standard error. Exit code 0 for an HTTP status under 400, 1 for an error status, 2 when the request could not be made at all.

TRANSLATING A CURL COMMAND FROM THE EARLIER EXAMPLES:
    curl -s -H 'Content-Type: application/json' 'http://localhost:9200/PATH' -d 'BODY'      ->      python3 scripts/awscurl.py POST /PATH 'BODY'
    curl -s 'http://localhost:9200/PATH?pretty'                                               ->      python3 scripts/awscurl.py GET /PATH
"""
import argparse
import json
import os
import sys
import urllib.parse

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from os_client import OpenSearch, OpenSearchAuthError, OpenSearchUnavailable   # noqa: E402


def read_body(argument):
    if argument is None:
        return None
    if argument == "-":
        return sys.stdin.read()
    if argument.startswith("@"):
        with open(argument[1:], encoding="utf-8") as f:
            return f.read()
    return argument


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("method", type=str.upper, choices=["GET", "POST", "PUT", "DELETE"])
    p.add_argument("path", help="for example /emails/_search, optionally with a query string")
    p.add_argument("body", nargs="?", help="JSON text, @file, or - for standard input")
    p.add_argument("--ndjson", action="store_true", help="the body is NDJSON (a bulk request): sent as is, with a final newline")
    args = p.parse_args(argv)

    text = read_body(args.body)
    path = args.path if args.path.startswith("/") else "/" + args.path
    path, _, query = path.partition("?")
    params = urllib.parse.parse_qsl(query, keep_blank_values=True)
    body = raw = None
    if text is not None and args.ndjson:
        raw = (text if text.endswith("\n") else text + "\n").encode("utf-8")
    elif text is not None:
        try:
            body = json.loads(text)
        except ValueError as err:
            print(f"the body is not valid JSON ({err}); nothing was sent", file=sys.stderr)
            return 2
    try:
        client = OpenSearch()
        print(f"{args.method} {client.url}{path}{'?' + query if query else ''}   [{client.describe_auth().split(':')[0]}]", file=sys.stderr)
        status, answer = client.request(args.method, path, body=body, raw=raw, params=params or None, check=False,
                                        content_type="application/x-ndjson" if raw is not None else "application/json")
    except (OpenSearchUnavailable, OpenSearchAuthError) as err:
        print(err, file=sys.stderr)
        return 2
    print(f"HTTP {status}", file=sys.stderr)
    print(json.dumps(answer, indent=2, ensure_ascii=False) if isinstance(answer, (dict, list)) else answer)
    return 0 if status < 400 else 1


if __name__ == "__main__":
    sys.exit(main())
