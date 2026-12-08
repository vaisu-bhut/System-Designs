#!/usr/bin/env python3
"""
Week 11 seed script.

Resets state across all four services: OrderService (Aurora tables),
InventoryService (DynamoDB stock back to 500 per product, matching
every prior week's replenishment convention), PaymentService, and
ShippingService (both stub state - charges, shipments, fail modes).

Run this before the first Break scenario and between every scenario.

Usage:
    python3 seed.py --public-alb-dns <dns> --internal-alb-dns <dns>
"""

import argparse
import sys
import urllib.request
import json


def post(host, path, port=None):
    url = "http://{}{}{}".format(host, ":{}".format(port) if port else "", path)
    req = urllib.request.Request(url, method="POST")
    with urllib.request.urlopen(req, timeout=10) as resp:
        return json.loads(resp.read().decode())


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--public-alb-dns", required=True, help="OrderService public ALB DNS")
    parser.add_argument("--internal-alb-dns", required=True, help="Internal ALB DNS (Payment/Shipping/Inventory)")
    args = parser.parse_args()

    print("Resetting OrderService (Aurora)...")
    print(post(args.public_alb_dns, "/admin/reset"))

    print("Resetting InventoryService (DynamoDB stock -> 500)...")
    print(post(args.internal_alb_dns, "/admin/reset", port=8003))

    print("Resetting PaymentService...")
    print(post(args.internal_alb_dns, "/admin/reset", port=8001))

    print("Resetting ShippingService...")
    print(post(args.internal_alb_dns, "/admin/reset", port=8002))

    # ~dk  option: one call
    #print("Resetting all services via OrderService's reset-all proxy...")
    #result = call(args.public_alb_dns, "/admin/reset-all")
    #print(result)

    print("All four services reset.")


if __name__ == "__main__":
    try:
        main()
    except Exception as e:
        print("Seed failed: {}".format(e), file=sys.stderr)
        sys.exit(1)
