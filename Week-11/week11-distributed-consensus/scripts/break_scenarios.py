#!/usr/bin/env python3
"""
Week 11 Break phase CLI.

Scenario A - Partial failure mid-SAGA (primary):
    python3 break_scenarios.py ship-fail-on --internal-alb-dns $INTERNAL_ALB_DNS
    python3 break_scenarios.py submit-order --public-alb-dns $PUBLIC_ALB_DNS \\
        --product-id p-1001 --qty 2 --amount 40.0
    # Note the order_id printed, then:
    python3 break_scenarios.py saga-state --public-alb-dns $PUBLIC_ALB_DNS --order-id <id>
    python3 break_scenarios.py ship-fail-off --internal-alb-dns $INTERNAL_ALB_DNS
    # Confirm stock and payment were both rolled back - check
    # InventoryService directly and the saga's compensation_results.

Scenario B - Duplicate event processing (secondary / load-related):
    python3 break_scenarios.py submit-order --public-alb-dns $PUBLIC_ALB_DNS \\
        --product-id p-1002 --qty 1 --amount 20.0 --order-id my-fixed-id
    python3 break_scenarios.py submit-order --public-alb-dns $PUBLIC_ALB_DNS \\
        --product-id p-1002 --qty 1 --amount 20.0 --order-id my-fixed-id
    # Second call should report resubmitted:true and NOT double-charge
    # or double-decrement stock. Then run both load test files with
    # a shared pool of fixed order_ids (see load-test/*.yml) to see
    # whether idempotency holds under concurrent retries, not just
    # sequential ones.

Scenario C - Compensation failure (timeout/config):
    python3 break_scenarios.py ship-fail-on --internal-alb-dns $INTERNAL_ALB_DNS
    python3 break_scenarios.py refund-fail-on --internal-alb-dns $INTERNAL_ALB_DNS
    python3 break_scenarios.py submit-order --public-alb-dns $PUBLIC_ALB_DNS \\
        --product-id p-1003 --qty 1 --amount 15.0
    # Expect status COMPENSATION_FAILED. Check saga-state - inventory
    # compensation should have succeeded, payment compensation should
    # show ok:false. This order now needs manual reconciliation - that
    # is the point.
    python3 break_scenarios.py refund-fail-off --internal-alb-dns $INTERNAL_ALB_DNS
    python3 break_scenarios.py ship-fail-off --internal-alb-dns $INTERNAL_ALB_DNS

Scenario D - Orchestrator crash mid-SAGA (cleanest / isolated):
    python3 break_scenarios.py crash-after --public-alb-dns $PUBLIC_ALB_DNS --step payment
    python3 break_scenarios.py submit-order --public-alb-dns $PUBLIC_ALB_DNS \\
        --product-id p-1004 --qty 1 --amount 25.0 --order-id crash-demo-1
    # This request will hang or error - the task is exiting on purpose.
    # ECS replaces the task automatically (watch ECS console / `aws ecs
    # describe-services`). Once the new task is healthy:
    python3 break_scenarios.py saga-state --public-alb-dns $PUBLIC_ALB_DNS --order-id crash-demo-1
    # Should show the saga picked back up by the recovery loop and
    # reached a terminal state (COMPLETED or COMPENSATED) without
    # double-charging or double-reserving - check PaymentService and
    # InventoryService state directly to confirm.
"""

import argparse
import json
import sys
import urllib.request


def post(host, path, port=None, body=None):
    url = "http://{}{}{}".format(host, ":{}".format(port) if port else "", path)
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(url, data=data, method="POST",
                                  headers={"Content-Type": "application/json"} if data else {})
    with urllib.request.urlopen(req, timeout=15) as resp:
        return resp.status, resp.read().decode()


def get(host, path, port=None):
    url = "http://{}{}{}".format(host, ":{}".format(port) if port else "", path)
    req = urllib.request.Request(url, method="GET")
    with urllib.request.urlopen(req, timeout=15) as resp:
        return resp.status, resp.read().decode()


def cmd_submit_order(args):
    body = {"product_id": args.product_id, "qty": args.qty, "amount": args.amount}
    if args.order_id:
        body["order_id"] = args.order_id
    status, text = post(args.public_alb_dns, "/orders", body=body)
    print("status={} body={}".format(status, text))


def cmd_saga_state(args):
    status, text = get(args.public_alb_dns, "/orders/{}/saga".format(args.order_id))
    print("status={} body={}".format(status, json.dumps(json.loads(text), indent=2)))


def cmd_ship_fail_on(args):
    status, text = post(args.internal_alb_dns, "/admin/fail-mode?enabled=true", port=8002)
    print(status, text)


def cmd_ship_fail_off(args):
    status, text = post(args.internal_alb_dns, "/admin/fail-mode?enabled=false", port=8002)
    print(status, text)


def cmd_refund_fail_on(args):
    status, text = post(args.internal_alb_dns, "/admin/refund-fail-mode?enabled=true", port=8001)
    print(status, text)


def cmd_refund_fail_off(args):
    status, text = post(args.internal_alb_dns, "/admin/refund-fail-mode?enabled=false", port=8001)
    print(status, text)


def cmd_crash_after(args):
    status, text = post(args.public_alb_dns, "/admin/crash-after?step={}".format(args.step))
    print(status, text)


def main():
    parser = argparse.ArgumentParser(description="Week 11 Break phase CLI")
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("submit-order")
    p.add_argument("--public-alb-dns", required=True)
    p.add_argument("--product-id", required=True)
    p.add_argument("--qty", type=int, required=True)
    p.add_argument("--amount", type=float, required=True)
    p.add_argument("--order-id", default=None)
    p.set_defaults(func=cmd_submit_order)

    p = sub.add_parser("saga-state")
    p.add_argument("--public-alb-dns", required=True)
    p.add_argument("--order-id", required=True)
    p.set_defaults(func=cmd_saga_state)

    p = sub.add_parser("ship-fail-on")
    p.add_argument("--internal-alb-dns", required=True)
    p.set_defaults(func=cmd_ship_fail_on)

    p = sub.add_parser("ship-fail-off")
    p.add_argument("--internal-alb-dns", required=True)
    p.set_defaults(func=cmd_ship_fail_off)

    p = sub.add_parser("refund-fail-on")
    p.add_argument("--internal-alb-dns", required=True)
    p.set_defaults(func=cmd_refund_fail_on)

    p = sub.add_parser("refund-fail-off")
    p.add_argument("--internal-alb-dns", required=True)
    p.set_defaults(func=cmd_refund_fail_off)

    p = sub.add_parser("crash-after")
    p.add_argument("--public-alb-dns", required=True)
    p.add_argument("--step", required=True, choices=["none", "inventory", "payment", "shipping"])
    p.set_defaults(func=cmd_crash_after)

    args = parser.parse_args()
    try:
        args.func(args)
    except Exception as e:
        print("Command failed: {}".format(e), file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()
