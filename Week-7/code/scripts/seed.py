#!/usr/bin/env python3
"""
Week 7 seed script.

There is no database to seed this week - CatalogService keeps its
product catalog in memory. This script is the equivalent of the
stock-replenishment step from prior weeks: it returns CatalogService to
its known-good starting state and clears any Break-phase injections
(fail-mode, poison-mode) that may still be toggled on.

Talk to the origin DIRECTLY (the ALB), not through CloudFront, since
/admin/* is on the CACHING_DISABLED default behavior anyway and going
straight to the ALB avoids any doubt about whether the request was
cached.

Usage:
    python3 seed.py --alb-dns <alb-dns-name>
"""

import argparse
import sys
import urllib.request
import json


def call(alb_dns, path, method="POST"):
    url = "http://{}{}".format(alb_dns, path)
    req = urllib.request.Request(url, method=method)
    with urllib.request.urlopen(req, timeout=10) as resp:
        return json.loads(resp.read().decode())


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--alb-dns", required=True, help="CatalogService ALB DNS name")
    args = parser.parse_args()

    print("Resetting CatalogService state on {} ...".format(args.alb_dns))
    result = call(args.alb_dns, "/admin/reset")
    print("Reset OK: {}".format(result))

    state = call(args.alb_dns, "/admin/state", method="GET")
    print("Current state: {}".format(state))


if __name__ == "__main__":
    try:
        main()
    except Exception as e:
        print("Seed failed: {}".format(e), file=sys.stderr)
        sys.exit(1)
