#!/usr/bin/env python3
"""
Week 7 Break phase CLI.

Run from your laptop (not inside a container - this script needs
boto3 for the CloudFront invalidation command and talks to both the
ALB directly and the CloudFront distribution over the public internet).

Scenario A - Cache poisoning:
    python3 break_scenarios.py poison-on  --alb-dns $ALB_DNS
    # ... then hit /products through CloudFront repeatedly, observe
    # every viewer gets the bad (or stale, or wrong) response for up
    # to max_ttl seconds, not just the one request that triggered it.
    python3 break_scenarios.py compare --alb-dns $ALB_DNS --cf-domain $CF_DOMAIN
    python3 break_scenarios.py poison-off --alb-dns $ALB_DNS
    python3 break_scenarios.py invalidate --distribution-id $DIST_ID --path "/products*"

Scenario B - Origin failover:
    python3 break_scenarios.py fail-on --alb-dns $ALB_DNS
    # ... run BOTH load-test.yml and load-test-containment.yml against
    # the CloudFront domain, then check whether CloudFront served the
    # S3 fallback origin (look for "source": "fallback-origin" in the
    # response body, or the X-Cache: Error from cloudfront header).
    python3 break_scenarios.py fail-off --alb-dns $ALB_DNS

Scenario C - TTL misconfiguration:
    python3 break_scenarios.py update-price --alb-dns $ALB_DNS \\
        --product-id p-1001 --price 59.99
    # ... immediately GET /products/p-1001 through CloudFront AND
    # directly against $ALB_DNS, compare. The direct-to-origin request
    # shows the new price instantly; CloudFront keeps serving the old
    # price until max-age expires or you invalidate.
    python3 break_scenarios.py invalidate --distribution-id $DIST_ID \\
        --path "/products/p-1001"

Scenario D - Lambda@Edge cold start:
    python3 break_scenarios.py publish-edge-note
    # This scenario requires an actual `cdk deploy` (publishing a new
    # Lambda version forces new edge execution environments). See
    # RUNBOOK.md Scenario D for the exact steps - this CLI only prints
    # the reminder so the deploy isn't skipped by accident.
"""

import argparse
import json
import sys
import time
import urllib.request


def http_post(host, path, use_https=False, timeout=10):
    scheme = "https" if use_https else "http"
    url = "{}://{}{}".format(scheme, host, path)
    req = urllib.request.Request(url, method="POST")
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.status, resp.read().decode()


def http_get(host, path, use_https=False, timeout=10):
    scheme = "https" if use_https else "http"
    url = "{}://{}{}".format(scheme, host, path)
    req = urllib.request.Request(url, method="GET")
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        #~dk
        #headers = dict(resp.getheaders())
        headers = {k.lower(): v for k, v in resp.getheaders()}
        return resp.status, resp.read().decode(), headers


def cmd_poison_on(args):
    status, body = http_post(args.alb_dns, "/admin/poison-mode?enabled=true")
    print("poison-mode ON -> {} {}".format(status, body))


def cmd_poison_off(args):
    status, body = http_post(args.alb_dns, "/admin/poison-mode?enabled=false")
    print("poison-mode OFF -> {} {}".format(status, body))


def cmd_fail_on(args):
    status, body = http_post(args.alb_dns, "/admin/fail-mode?enabled=true")
    print("fail-mode ON -> {} {}".format(status, body))


def cmd_fail_off(args):
    status, body = http_post(args.alb_dns, "/admin/fail-mode?enabled=false")
    print("fail-mode OFF -> {} {}".format(status, body))


def cmd_update_price(args):
    url = "http://{}/admin/price/{}".format(args.alb_dns, args.product_id)
    payload = json.dumps({"price": args.price}).encode()
    req = urllib.request.Request(
        url, data=payload, method="POST", headers={"Content-Type": "application/json"}
    )
    with urllib.request.urlopen(req, timeout=10) as resp:
        print("price update -> {} {}".format(resp.status, resp.read().decode()))

def summarize(body):
    try:
        data = json.loads(body)
        first = data["products"][0]
        return "source={} generated_at={} first product: {} {}".format(
            data.get("source"), data.get("generated_at"), first["name"], first["price"])
    except (ValueError, KeyError, IndexError, TypeError):
        return "body (not the product JSON): {}".format(body[:200])

def cmd_compare(args):
    print("Direct-to-origin (ALB):")
    status, body, headers = http_get(args.alb_dns, "/products")
    #~dk
    #print("  status={} cache-control={}".format(status, headers.get("Cache-Control")))
    print("  status={} cache-control={}".format(status, headers.get("cache-control")))
    #~dk
    #print("  body: {}".format(body[:300]))
    print("  {}".format(summarize(body)))

    print("Through CloudFront:")
    status, body, headers = http_get(args.cf_domain, "/products", use_https=True)
    print(
        "  status={} cache-control={} x-cache={} x-processed-at-edge={}".format(
            status,
            headers.get("cache-control"),
            headers.get("x-cache"),
            headers.get("x-processed-at-edge"),
        )
    )
    #print("  body: {}".format(body[:300]))
    print("  {}".format(summarize(body)))


def cmd_invalidate(args):
    import boto3

    client = boto3.client("cloudfront")
    resp = client.create_invalidation(
        DistributionId=args.distribution_id,
        InvalidationBatch={
            "Paths": {"Quantity": 1, "Items": [args.path]},
            "CallerReference": str(time.time()),
        },
    )
    print("Invalidation created: {}".format(resp["Invalidation"]["Id"]))
    print("Status: {}".format(resp["Invalidation"]["Status"]))
    print("Note: invalidations typically take 60-300 seconds to propagate")
    print("to all edge locations - this is not instantaneous, which is")
    print("itself worth raising in the Defend phase.")


def cmd_publish_edge_note(args):
    print("Scenario D requires publishing a new Lambda@Edge version, which")
    print("only happens on `cdk deploy` (a code or config change to")
    print("viewer_request/index.py or origin_response/index.py is enough")
    print("to force a new version). Editing the file and running:")
    print("    cd cdk && cdk deploy")
    print("will publish a new version and associate it with the")
    print("distribution, which invalidates warm execution environments")
    print("at edge locations. Measure latency immediately after deploy")
    print("completes (CloudFront propagation itself also takes several")
    print("minutes) vs. latency after the function has been warm for a")
    print("few minutes. See RUNBOOK.md Scenario D for the full sequence.")


def main():
    parser = argparse.ArgumentParser(description="Week 7 Break phase CLI")
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("poison-on")
    p.add_argument("--alb-dns", required=True)
    p.set_defaults(func=cmd_poison_on)

    p = sub.add_parser("poison-off")
    p.add_argument("--alb-dns", required=True)
    p.set_defaults(func=cmd_poison_off)

    p = sub.add_parser("fail-on")
    p.add_argument("--alb-dns", required=True)
    p.set_defaults(func=cmd_fail_on)

    p = sub.add_parser("fail-off")
    p.add_argument("--alb-dns", required=True)
    p.set_defaults(func=cmd_fail_off)

    p = sub.add_parser("update-price")
    p.add_argument("--alb-dns", required=True)
    p.add_argument("--product-id", required=True)
    p.add_argument("--price", required=True, type=float)
    p.set_defaults(func=cmd_update_price)

    p = sub.add_parser("compare")
    p.add_argument("--alb-dns", required=True)
    p.add_argument("--cf-domain", required=True)
    p.set_defaults(func=cmd_compare)

    p = sub.add_parser("invalidate")
    p.add_argument("--distribution-id", required=True)
    p.add_argument("--path", required=True)
    p.set_defaults(func=cmd_invalidate)

    p = sub.add_parser("publish-edge-note")
    p.set_defaults(func=cmd_publish_edge_note)

    args = parser.parse_args()
    try:
        args.func(args)
    except Exception as e:
        print("Command failed: {}".format(e), file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()
