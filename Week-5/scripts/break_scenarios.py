#!/usr/bin/env python3
"""
Break phase helper scripts for Week 5 lab.

Run individual scenarios:
  python3 scripts/break_scenarios.py poison_pill
  python3 scripts/break_scenarios.py check_dlqs
  python3 scripts/break_scenarios.py drain_dlq inventory
  python3 scripts/break_scenarios.py send_orders 100
  python3 scripts/break_scenarios.py ordering_test
"""
import boto3
import json
import os
import sys
import time
import uuid
from datetime import datetime, timezone
from concurrent.futures import ThreadPoolExecutor, as_completed

sns_client = boto3.client("sns")
sqs_client = boto3.client("sqs")
dynamodb   = boto3.resource("dynamodb")

TOPIC_ARN        = os.environ.get("ORDER_TOPIC_ARN", "")
INVENTORY_DLQ    = os.environ.get("INVENTORY_DLQ_URL", "")
NOTIFICATION_DLQ = os.environ.get("NOTIFICATION_DLQ_URL", "")
ANALYTICS_DLQ    = os.environ.get("ANALYTICS_DLQ_URL", "")
API_ENDPOINT     = os.environ.get("API_ENDPOINT", "")
INVENTORY_TABLE  = os.environ.get("INVENTORY_TABLE", "week5-inventory")


# -- Scenario A: Poison pill ------------------------------------------------
def poison_pill():
    """
    Publish a malformed message directly to SNS, bypassing the producer's
    validation. This message will fail all three consumers and end up in
    all three DLQs after maxReceiveCount retries.

    Watch: all three DLQ alarms fire. Valid messages still process normally
    (the poison pill does not block the queues).
    """
    print("Publishing poison pill to SNS...")
    malformed = {
        "event_type": "OrderPlaced",
        "order_id":   None,           # null order_id - will crash consumers
        "user_id":    12345,          # wrong type - string expected
        "items":      "not-a-list",   # wrong type - list expected
        "total":      "NaN",
    }
    response = sns_client.publish(
        TopicArn=TOPIC_ARN,
        Message=json.dumps(malformed),
        Subject="OrderPlaced",
        # Required after the SNS subscription filter fix - inventory_queue
        # and notification_queue now only receive messages whose
        # event_type message attribute is "OrderPlaced". Without this,
        # the poison pill would be silently excluded from both queues
        # (an allowlist filter drops messages missing the attribute
        # entirely, it doesn't pass them through) and this scenario
        # would appear to do nothing.
        MessageAttributes={
            "event_type": {
                "DataType": "String",
                "StringValue": "OrderPlaced",
            }
        },
    )
    print(f"Published. MessageId: {response['MessageId']}")
    print("\nWhat to watch:")
    print("  - All 3 DLQ depths will climb to 1 after ~9 min (3 retries x 180s visibility)")
    print("  - Send valid orders immediately - they should process normally (queue not blocked)")
    print("  - Run: python3 break_scenarios.py send_orders 5")
    print("  - Run: python3 break_scenarios.py check_dlqs  (after 10 min)")


# -- Scenario B: Send valid orders (for contrast) ---------------------------
def send_orders(count: int = 10):
    """
    Send N valid orders via the API endpoint.
    Use after injecting a failure to show the queue is not blocked.
    """
    if not API_ENDPOINT:
        print("ERROR: set API_ENDPOINT env var")
        sys.exit(1)

    import urllib.request
    import urllib.error

    product_ids = _get_product_ids(3)
    if not product_ids:
        print("ERROR: no products in inventory table. Run seed_inventory.py first.")
        sys.exit(1)

    print(f"Sending {count} valid orders to {API_ENDPOINT}...")
    success = fail = 0

    def post_order(i):
        import random
        payload = json.dumps({
            "user_id": f"user-{uuid.uuid4().hex[:8]}",
            "items": [{"product_id": random.choice(product_ids), "quantity": 1}],
            "total": round(random.uniform(10, 200), 2),
        }).encode()
        req = urllib.request.Request(
            f"{API_ENDPOINT}orders",
            data=payload,
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=10) as resp:
                return resp.status
        except urllib.error.HTTPError as e:
            return e.code
        except Exception as e:
            return str(e)

    with ThreadPoolExecutor(max_workers=10) as pool:
        futures = [pool.submit(post_order, i) for i in range(count)]
        for f in as_completed(futures):
            result = f.result()
            if result == 201:
                success += 1
            else:
                fail += 1
                print(f"  Non-201: {result}")

    print(f"Done. {success} succeeded, {fail} failed.")


# -- Scenario B: Check DLQ depths ------------------------------------------
def check_dlqs():
    """Print current depth of all three DLQs."""
    dlqs = {
        "inventory-dlq":    INVENTORY_DLQ,
        "notification-dlq": NOTIFICATION_DLQ,
        "analytics-dlq":    ANALYTICS_DLQ,
    }
    print("DLQ depths:")
    for name, url in dlqs.items():
        if not url:
            print(f"  {name}: URL not set (export env var)")
            continue
        attrs = sqs_client.get_queue_attributes(
            QueueUrl=url,
            AttributeNames=["ApproximateNumberOfMessages",
                            "ApproximateNumberOfMessagesNotVisible"]
        )["Attributes"]
        visible     = attrs["ApproximateNumberOfMessages"]
        in_flight   = attrs["ApproximateNumberOfMessagesNotVisible"]
        status = "- ACTION REQUIRED" if int(visible) > 0 else "- empty"
        print(f"  {name}: {visible} visible, {in_flight} in-flight  {status}")


# -- Scenario C: Inspect DLQ message ---------------------------------------
def inspect_dlq(queue_name: str = "inventory"):
    """Peek at a DLQ message without consuming it."""
    url_map = {
        "inventory":    INVENTORY_DLQ,
        "notification": NOTIFICATION_DLQ,
        "analytics":    ANALYTICS_DLQ,
    }
    url = url_map.get(queue_name)
    if not url:
        print(f"Unknown queue: {queue_name}. Choose: {list(url_map)}")
        return

    print(f"Peeking at {queue_name}-dlq (visibility timeout=0 - message stays in queue)...")
    response = sqs_client.receive_message(
        QueueUrl=url,
        MaxNumberOfMessages=1,
        VisibilityTimeout=0,    # peek without hiding
        AttributeNames=["All"],
        MessageAttributeNames=["All"],
    )
    messages = response.get("Messages", [])
    if not messages:
        print("DLQ is empty.")
        return

    msg = messages[0]
    attrs = msg.get("Attributes", {})
    body  = json.loads(msg["Body"])

    print(f"\n{'-'*60}")
    print(f"MessageId:          {msg['MessageId']}")
    print(f"ApproximateReceiveCount: {attrs.get('ApproximateReceiveCount', '?')}")
    sent_ts = int(attrs.get("SentTimestamp", 0)) / 1000
    first_ts = int(attrs.get("ApproximateFirstReceiveTimestamp", 0)) / 1000
    print(f"Sent:               {datetime.fromtimestamp(sent_ts).isoformat()}")
    print(f"First received:     {datetime.fromtimestamp(first_ts).isoformat()}")
    age_min = (time.time() - sent_ts) / 60
    print(f"Age:                {age_min:.1f} minutes")
    print(f"\nSNS envelope:")
    print(f"  Subject:  {body.get('Subject', '(none)')}")
    print(f"\nMessage payload:")
    try:
        payload = json.loads(body.get("Message", "{}"))
        print(json.dumps(payload, indent=2))
    except Exception:
        print(body.get("Message", "(unparseable)"))
    print(f"{'-'*60}")


# -- Scenario D: Drain DLQ (after fixing the bug) --------------------------
def drain_dlq(queue_name: str = "inventory"):
    """
    Move messages from DLQ back to the main queue for reprocessing.
    Use this after fixing a bug to replay the failed messages.
    In production you'd use SQS Dead Letter Queue Redrive (console or API).
    """
    url_map = {
        "inventory":    INVENTORY_DLQ,
        "notification": NOTIFICATION_DLQ,
        "analytics":    ANALYTICS_DLQ,
    }
    dlq_url = url_map.get(queue_name)
    if not dlq_url:
        print(f"Unknown queue: {queue_name}. Choose: {list(url_map)}")
        return

    print(f"Note: In the AWS Console, use 'Start DLQ Redrive' on {queue_name}-dlq")
    print("This initiates automatic reprocessing without custom code.")
    print(f"\nDLQ URL: {dlq_url}")
    print("Console: SQS -> select DLQ -> Dead-letter queue -> Start DLQ redrive")


# -- Scenario D: Ordering test ----------------------------------------------
def ordering_test():
    """
    Send 10 sequential status updates for the same order_id to SNS.
    With standard queues and concurrent Lambda, some may arrive out of order.
    Students inspect CloudWatch logs to see the processing sequence.
    """
    order_id = str(uuid.uuid4())
    statuses = ["created", "payment_confirmed", "warehouse_picked",
                "shipped", "out_for_delivery", "delivered"]

    print(f"Sending {len(statuses)} sequential events for order {order_id}...")
    for i, status in enumerate(statuses):
        sns_client.publish(
            TopicArn=TOPIC_ARN,
            Message=json.dumps({
                "event_type": "OrderStatusUpdate",
                "order_id":   order_id,
                "status":     status,
                "sequence":   i,
                "user_id":    "ordering-test-user",
                "items":      [{"product_id": "test-product", "quantity": 1}],
                "total":      99.99,
                "occurred_at": datetime.now(timezone.utc).isoformat(),
            }),
            Subject="OrderStatusUpdate",
            # Same reason as poison_pill() - required to actually reach
            # inventory_queue under the new SNS filter policy, which
            # this scenario depends on (it checks InventoryConsumer's
            # own CloudWatch logs for ordering behavior).
            MessageAttributes={
                "event_type": {
                    "DataType": "String",
                    "StringValue": "OrderStatusUpdate",
                }
            },
        )
        print(f"  Sent: [{i}] {status}")
        time.sleep(0.1)   # slight delay to make ordering issues more observable

    print(f"\nCheck CloudWatch Logs for week5-inventory-consumer.")
    print(f"Filter: {{ $.order_id = \"{order_id}\" }}")
    print("Look for: are 'sequence' values processed in 0,1,2,3,4,5 order?")
    print("With standard queues under load, you may see out-of-order delivery.")


# -- Helpers ----------------------------------------------------------------
def _get_product_ids(limit: int = 5) -> list[str]:
    table    = dynamodb.Table(INVENTORY_TABLE)
    response = table.scan(
        Limit=limit,
        FilterExpression="stock_count > :n",
        ExpressionAttributeValues={":n": 5},
    )
    return [item["product_id"] for item in response.get("Items", [])]


# -- CLI --------------------------------------------------------------------
COMMANDS = {
    "poison_pill":   lambda: poison_pill(),
    "check_dlqs":    lambda: check_dlqs(),
    "inspect_dlq":   lambda: inspect_dlq(sys.argv[2] if len(sys.argv) > 2 else "inventory"),
    "drain_dlq":     lambda: drain_dlq(sys.argv[2] if len(sys.argv) > 2 else "inventory"),
    "send_orders":   lambda: send_orders(int(sys.argv[2]) if len(sys.argv) > 2 else 10),
    "ordering_test": lambda: ordering_test(),
}

if __name__ == "__main__":
    if len(sys.argv) < 2 or sys.argv[1] not in COMMANDS:
        print("Usage: python3 break_scenarios.py <command> [args]")
        print(f"Commands: {', '.join(COMMANDS)}")
        sys.exit(1)
    COMMANDS[sys.argv[1]]()
