#!/usr/bin/env python3
"""
Break phase helper scripts for Week 4 - Microservices.

Usage:
  export CLUSTER=info7375-week4
  export PUBLIC_ALB_DNS=<from cdk output>
  export INTERNAL_ALB_DNS=<from cdk output>

  python3 scripts/break_scenarios.py check_services
  python3 scripts/break_scenarios.py inject_payment_failure 0.5
  python3 scripts/break_scenarios.py inject_shipping_latency 3000
  python3 scripts/break_scenarios.py stop_payment_service
  python3 scripts/break_scenarios.py restore_payment_service
  python3 scripts/break_scenarios.py check_xray
"""
import boto3
import json
import os
import sys
import urllib.request

ecs_client = boto3.client("ecs")
CLUSTER    = os.environ.get("CLUSTER", "info7375-week4")
PUBLIC_ALB = os.environ.get("PUBLIC_ALB_DNS", "")
INTERNAL_ALB = os.environ.get("INTERNAL_ALB_DNS", "")


def check_services():
    """Check health of all three services via the public /health endpoint."""
    if not PUBLIC_ALB:
        print("Set PUBLIC_ALB_DNS env var")
        return

    try:
        with urllib.request.urlopen(
            f"http://{PUBLIC_ALB}/health", timeout=5
        ) as resp:
            health = json.loads(resp.read())
            print(json.dumps(health, indent=2))
    except Exception as e:
        print(f"Error: {e}")


def inject_payment_failure(rate: float = 0.2):
    """
    Inject payment failures by updating the PaymentService ECS task definition
    with PAYMENT_STUB_FAIL_RATE env var and forcing a new deployment.

    This is the Week 4 equivalent of Week 3 Scenario D — but now
    only PaymentService is affected, not the entire monolith.
    """
    print(f"Injecting {rate*100:.0f}% payment failure rate...")
    print("In the AWS console:")
    print(f"  ECS → Clusters → {CLUSTER} → PaymentService")
    print("  → Update service → Force new deployment")
    print(f"  → Environment variable: PAYMENT_STUB_FAIL_RATE = {rate}")
    print()
    print("Or update via CDK:")
    print(f"  Edit cdk/stack.py: PAYMENT_STUB_FAIL_RATE = '{rate}'")
    print("  Then: cdk deploy --hotswap")


def inject_shipping_latency(latency_ms: int = 3000):
    """
    Inject shipping latency — the Week 4-specific Break scenario.
    A slow ShippingService degrades POST /orders/ p99 but NOT GET /products/.

    In Week 3, Scenario C (slow query) degraded ALL endpoints via
    the shared connection pool. In Week 4, ShippingService slowness
    is isolated to the order placement path only.
    """
    print(f"Injecting {latency_ms}ms shipping latency...")
    print("Edit cdk/stack.py environment for ShippingService:")
    print(f"  SHIPPING_LATENCY_MS = '{latency_ms}'")
    print("Then: cdk deploy --hotswap")
    print()
    print("Watch in CloudWatch:")
    print("  Internal ALB shipping p99 → climbs to ~3s")
    print("  Public ALB POST /orders p99 → climbs (waiting for shipping quote)")
    print("  Public ALB GET /products p99 → stays flat (completely unaffected)")
    print()
    print("Compare to Week 3 Scenario C:")
    print("  Week 3: slow query degraded ALL endpoints via shared pool")
    print("  Week 4: slow ShippingService only affects /orders/ — isolation works")


def stop_payment_service():
    """
    Scale PaymentService to 0 tasks — simulates total service failure.
    OrderService should return 502 for orders, but /products/ stays healthy.
    """
    print("Scaling PaymentService to 0...")
    try:
        ecs_client.update_service(
            cluster=CLUSTER,
            service="paymentservice",
            desired_count=0,
        )
        print("Done. PaymentService is now offline.")
        print()
        print("Watch:")
        print("  GET /health → downstream.payment.status = 'error'")
        print("  POST /orders/ → 502 Bad Gateway (PaymentService unreachable)")
        print("  GET /products/ → still 200, unaffected")
        print()
        print("This is the Week 4 answer to Week 3's blast radius question.")
        print("In Week 3, a crashed payment process took down ALL endpoints.")
        print("In Week 4, PaymentService down = orders fail, products keep running.")
    except Exception as e:
        print(f"Error: {e}")


def restore_payment_service():
    """Scale PaymentService back to 1."""
    print("Restoring PaymentService to 1 task...")
    try:
        ecs_client.update_service(
            cluster=CLUSTER,
            service="paymentservice",
            desired_count=1,
        )
        print("Done. Wait ~60s for the container to start and pass health checks.")
    except Exception as e:
        print(f"Error: {e}")


def check_xray():
    """Print X-Ray console URL for service map."""
    print("Open X-Ray service map in your browser:")
    print("https://us-east-1.console.aws.amazon.com/xray/home#/service-map")
    print()
    print("You should see:")
    print("  Client → OrderService → PaymentService")
    print("                       → ShippingService")
    print("                       → RDS (via SQLAlchemy)")
    print()
    print("Each arrow shows latency percentiles and error rates.")
    print("This is the distributed tracing view that replaces a single log stream.")


COMMANDS = {
    "check_services":         lambda: check_services(),
    "inject_payment_failure": lambda: inject_payment_failure(
        float(sys.argv[2]) if len(sys.argv) > 2 else 0.2),
    "inject_shipping_latency":lambda: inject_shipping_latency(
        int(sys.argv[2]) if len(sys.argv) > 2 else 3000),
    "stop_payment_service":   lambda: stop_payment_service(),
    "restore_payment_service":lambda: restore_payment_service(),
    "check_xray":             lambda: check_xray(),
}

if __name__ == "__main__":
    if len(sys.argv) < 2 or sys.argv[1] not in COMMANDS:
        print("Usage: python3 break_scenarios.py <command> [args]")
        print(f"Commands: {', '.join(COMMANDS)}")
        sys.exit(1)
    COMMANDS[sys.argv[1]]()
