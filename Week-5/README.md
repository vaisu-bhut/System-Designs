# Info7375 - Week 5: Event-Driven Architecture Lab

## Repo structure

```
week5-event-driven/
+-- cdk/                          # AWS CDK infrastructure (Python)
|   +-- app.py                    # CDK entry point
|   +-- stack.py                  # SNS, SQS, Lambda, DynamoDB, API Gateway, CloudWatch
|   +-- cdk.json
|   +-- requirements.txt
|
+-- lambdas/
|   +-- order_producer/
|   |   +-- handler.py            # POST /orders -> validate -> DynamoDB -> SNS publish
|   |   +-- requirements.txt
|   +-- inventory_consumer/
|   |   +-- handler.py            # SQS -> idempotent stock decrement (batch=10)
|   |   +-- requirements.txt
|   +-- notification_consumer/
|   |   +-- handler.py            # SQS -> idempotent email send (batch=1)
|   |   +-- requirements.txt
|   +-- analytics_consumer/
|       +-- handler.py            # SQS -> Kinesis batch write (batch=25, tolerates dupes)
|       +-- requirements.txt
|
+-- scripts/
|   +-- seed_inventory.py         # Populate DynamoDB inventory table (50 products)
|   +-- break_scenarios.py        # CLI for all Break-phase failure injections
|
+-- load-test/
|   +-- load-test.yml             # Artillery config - producer-only, async contract
|
+-- RUNBOOK.md                    # Every command: deploy -> verify -> break -> teardown
```

## Architecture

```
POST /orders
     |
     v
API Gateway --> OrderProducer Lambda --> DynamoDB (orders table)
                        |
                        v
                  SNS: order-events
                        |
        ---------------------------------
        v                v                v
   SQS: inventory   SQS: notification  SQS: analytics
        |                v                v
        v          NotificationConsumer  AnalyticsConsumer
  InventoryConsumer   (batch=1)            (batch=25)
   (batch=10)            |                  |
        |                v                  v
        v          sent_notifications   Kinesis stream
  inventory table   table + SES

Each queue has its own DLQ, alarmed independently.
```

## Lab rhythm

```
Architect  ->  review stack.py - note the three different batch sizes
               and why each consumer has a different delivery guarantee
Build      ->  cdk deploy -> seed inventory -> end-to-end verify -> baseline load test
Break      ->  5 failure scenarios in RUNBOOK.md S Break Phase
Defend     ->  answer the 7 interview questions, referencing what you observed
```

## The three consumers, side by side

| | InventoryConsumer | NotificationConsumer | AnalyticsConsumer |
|---|---|---|---|
| Batch size | 10 | 1 | 25 |
| Idempotency | Required - DynamoDB conditional write | Required - write-before-act pattern | Not required - duplicates tolerable |
| Failure if duplicated | Overselling (negative stock) | User gets 2+ emails | Inflated count by 1 - rounding error |
| DLQ alarm threshold | 0 (critical) | 0 (critical) | 10 (best-effort) |
| Sink | DynamoDB (atomic decrement) | SES (or stub log) | Kinesis (batch PutRecords) |

This table is the answer to "why does the same OrderPlaced event get
handled three different ways?" - different consumers have different
correctness requirements, and the architecture lets each one choose
its own delivery guarantee independently.

## Key files to read before the lab

1. **`lambdas/order_producer/handler.py`** - note the schema validation
   that prevents most poison pills, and what happens if SNS publish fails
   after the DynamoDB write succeeds (the `publish_failed` status).

2. **`lambdas/inventory_consumer/handler.py`** - the idempotency check
   happens BEFORE the stock decrement, and the idempotency record is
   written AFTER. This ordering is deliberate - read the comments.

3. **`lambdas/notification_consumer/handler.py`** - the OPPOSITE ordering
   from inventory: idempotency record is written BEFORE the email send.
   The comments explain why, and what trade-off this creates.

4. **`cdk/stack.py`** - search for `report_batch_item_failures=True`.
   This is what allows SQS to retry only the failed messages in a batch,
   not the entire batch.

## Cost estimate

| Resource | Type | Cost/day (idle) |
|---|---|---|
| Lambda x 4 | pay-per-invocation | $0 |
| SQS x 6 (3 queues + 3 DLQs) | pay-per-request | ~$0 |
| SNS | pay-per-publish | ~$0 |
| DynamoDB x 4 | on-demand | ~$0.01 |
| Kinesis | 1 shard | ~$0.36 |
| API Gateway | pay-per-request | $0 |
| **Total idle** | | **~$0.37/day** |

Still run `cdk destroy` after every session - Kinesis is the only
resource that bills while idle.
