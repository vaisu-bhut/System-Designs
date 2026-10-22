"""
Break phase helper scripts for Week 6 - Data Storage.

Usage:
  export CLUSTER=info7375-week6
  export PUBLIC_ALB=<from cdk output>
  export INVENTORY_TABLE=week6-inventory

  python3 scripts/break_scenarios.py check_health
  python3 scripts/break_scenarios.py replenish_stock
  python3 scripts/break_scenarios.py scenario_a_restart
  python3 scripts/break_scenarios.py scenario_b_consistency_gap
  python3 scripts/break_scenarios.py scenario_c_replica_lag
  python3 scripts/break_scenarios.py scenario_d_throttle
"""
import boto3
import json
import os
import sys
import time
import urllib.request

ecs_client     = boto3.client("ecs")
dynamo_client  = boto3.client("dynamodb")
dynamodb       = boto3.resource("dynamodb")

CLUSTER          = os.environ.get("CLUSTER", "info7375-week6")
PUBLIC_ALB       = os.environ.get("PUBLIC_ALB", "")
INVENTORY_TABLE  = os.environ.get("INVENTORY_TABLE", "week6-inventory")


def check_health():
    """Check all four services via OrderService /health."""
    if not PUBLIC_ALB:
        print("Set PUBLIC_ALB env var")
        return
    try:
        with urllib.request.urlopen(
            "http://{}/health".format(PUBLIC_ALB), timeout=5
        ) as resp:
            health = json.loads(resp.read())
            print(json.dumps(health, indent=2))
    except Exception as e:
        print("Error: {}".format(e))


def replenish_stock():
    """Reset all DynamoDB product stock counts to 500."""
    print("Replenishing stock for all products in {}...".format(INVENTORY_TABLE))
    table = dynamodb.Table(INVENTORY_TABLE)
    response = table.scan(ProjectionExpression="product_id")
    items = response.get("Items", [])

    from decimal import Decimal
    updated = 0
    for item in items:
        table.update_item(
            Key={"product_id": item["product_id"]},
            UpdateExpression="SET stock_count = :qty",
            ExpressionAttributeValues={":qty": Decimal("500")},
        )
        updated += 1
    print("Replenished {} products to 500 units each".format(updated))


def scenario_a_restart():
    """
    Scenario A: Restart all OrderService tasks simultaneously.

    In Week 3, this caused a cache stampede - all in-process caches
    were cleared and RDS CPU spiked as all instances re-warmed.

    In Week 6, Redis survives the restart. New OrderService instances
    get immediate cache hits. RDS CPU stays flat.

    Watch:
      - ECS: OrderService tasks restart (briefly unhealthy)
      - Redis: cache hit rate stays high throughout
      - Aurora: CPU stays flat (no stampede)
      - Public ALB: brief unavailability during restart
    """
    print("Restarting all OrderService tasks...")
    print("Watch CloudWatch: Redis cache hit rate should stay high")
    print("Compare to Week 3 Scenario B where in-process cache was lost")
    print()

    try:
        ecs_client.update_service(
            cluster=CLUSTER,
            service="orderservice",
            forceNewDeployment=True,
        )
        print("Force new deployment triggered for OrderService")
        print("Tasks will restart over the next 60-90 seconds")
        print()
        print("Run immediately after:")
        print("  watch -n 1 'curl -s http://{}/products/ | wc -c'".format(PUBLIC_ALB))
        print("  - requests keep succeeding (Redis cache hits)")
        print("  - compare to Week 3 where products slowed during stampede")
    except Exception as e:
        print("Error: {}".format(e))


def scenario_b_consistency_gap():
    """
    Scenario B: Observe the cross-service consistency gap.

    In Week 3/4, creating an order and decrementing stock happened
    in the same database transaction. In Week 6 they are separate:
      1. InventoryService: DynamoDB atomic decrement
      2. OrderService: Aurora INSERT

    To observe the gap: add a sleep after step 1 and before step 2
    in OrderService main.py, then query both storage systems during
    the sleep window.

    This is documented here as a discussion scenario rather than
    an automated injection, because the gap window is milliseconds
    in normal operation and requires code modification to observe.
    """
    print("Scenario B: Cross-service consistency gap")
    print()
    print("This scenario requires a code modification to observe.")
    print("In services/order_service/main.py, find the comment:")
    print("  # NOTE: CONSISTENCY GAP HERE")
    print("Add a sleep after it:")
    print("  import time; time.sleep(5)")
    print()
    print("Then rebuild and redeploy OrderService:")
    print("  cdk deploy --hotswap")
    print()
    print("Place an order, then immediately query both systems:")
    print("  # DynamoDB: stock already decremented")
    print("  aws dynamodb get-item --table-name {} --key ...".format(INVENTORY_TABLE))
    print()
    print("  # Aurora: order not yet created (we are in the 5s window)")
    print("  # Connect via ECS exec and run:")
    print("  # SELECT COUNT(*) FROM orders WHERE id = 'ORDER_ID'")
    print()
    print("This demonstrates the consistency gap that SAGA pattern")
    print("(Week 11) is designed to address.")


def scenario_c_replica_lag():
    """
    Scenario C: Trigger Aurora replica lag.

    Run a bulk UPDATE on Aurora to generate write volume that
    the reader replica must catch up on. During the lag window,
    reads from the replica return stale data.

    Watch in CloudWatch: AuroraReplicaLag metric climbs above 1000ms
    then gradually returns to near-zero.
    """
    print("Scenario C: Aurora replica lag")
    print()
    print("Connect to OrderService via ECS exec and run:")
    print()
    print("  aws ecs execute-command --cluster {} \\".format(CLUSTER))
    print("    --task $(aws ecs list-tasks --cluster {} \\".format(CLUSTER))
    print("      --service-name orderservice --query 'taskArns[0]' --output text) \\")
    print("    --container OrderService --command '/bin/bash' --interactive")
    print()
    print("Inside the container, trigger a write spike:")
    print("""
  python3 -c "
import os, json
from sqlalchemy import create_engine, text
s = json.loads(os.environ['AURORA_SECRET'])
e = create_engine('postgresql+psycopg2://{}:{}@{}:{}/{}'.format(
    s['username'], s['password'], s['host'], s['port'], s['dbname']))
import time
start = time.time()
with e.begin() as c:
    # Simulate a bulk price update - large write to Aurora
    for i in range(1000):
        c.execute(text(
            'UPDATE orders SET updated_at = NOW() WHERE id IN '
            '(SELECT id FROM orders LIMIT 10)'
        ))
print('Write spike complete in {:.1f}s'.format(time.time() - start))
"
""")
    print()
    print("Watch CloudWatch: AuroraReplicaLag panel")
    print("The Week6-Aurora-ReplicaLag alarm fires when lag > 1000ms")
    print()
    print("Defend question: a customer sees a product listed as in-stock")
    print("but gets a 409 when ordering. What happened?")
    print("Answer: they read from the replica (stale), ordered from the writer (current)")


def scenario_d_throttle():
    """
    Scenario D: DynamoDB throttling via provisioned capacity.

    Step 1: Switch DynamoDB table to PROVISIONED billing with low WCU.
    Step 2: Run Artillery to generate write traffic.
    Step 3: Observe WriteThrottleEvents in CloudWatch.
    Step 4: Observe InventoryService retry behavior in logs.
    """
    print("Scenario D: DynamoDB throttling")
    print()
    print("Step 1: Switch inventory table to provisioned capacity")
    print("  AWS Console -> DynamoDB -> week6-inventory -> Additional settings")
    print("  -> Edit capacity -> Provisioned")
    print("  -> Write capacity units: 5  (very low - will throttle under load)")
    print("  -> Read capacity units: 10")
    print()
    print("Step 2: Run Artillery load test")
    print("  cd load-test/")
    print("  artillery run load-test.yml --output scenario-d.json")
    print()
    print("Step 3: Watch CloudWatch")
    print("  Panel: DynamoDB throttle events - Scenario D instrument")
    print("  Panel: ECS CPU - InventoryService will be high (retries)")
    print("  Panel: Public ALB 5xx - some orders will fail with 503")
    print()
    print("Step 4: Check InventoryService logs for retry behavior")
    print("  aws logs filter-log-events \\")
    print("    --log-group-name /info7375/week6/inventoryservice \\")
    print("    --filter-pattern dynamo_throttled")
    print()
    print("Step 5: Restore on-demand billing")
    print("  AWS Console -> DynamoDB -> week6-inventory -> Additional settings")
    print("  -> Edit capacity -> On-demand")
    print()
    print("Key lesson: capacity planning for each storage tier is independent.")
    print("You cannot fix DynamoDB throttling by adding more ECS tasks.")
    print("The bottleneck is in the storage tier, not the compute tier.")


COMMANDS = {
    "check_health":              check_health,
    "replenish_stock":           replenish_stock,
    "scenario_a_restart":        scenario_a_restart,
    "scenario_b_consistency_gap":scenario_b_consistency_gap,
    "scenario_c_replica_lag":    scenario_c_replica_lag,
    "scenario_d_throttle":       scenario_d_throttle,
}

if __name__ == "__main__":
    if len(sys.argv) < 2 or sys.argv[1] not in COMMANDS:
        print("Usage: python3 break_scenarios.py <command>")
        print("Commands: {}".format(", ".join(COMMANDS)))
        sys.exit(1)
    COMMANDS[sys.argv[1]]()
