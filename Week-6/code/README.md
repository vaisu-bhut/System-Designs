# INFO7375 - Week 6: Data Storage Patterns Lab

## The question this week answers

Week 4 ended with a dirty secret: all three services shared one
PostgreSQL database. The services were split but the data was not.
Week 6 resolves that - and shows what new problems arise when you do.

## Architecture

```
Internet
    |
Public ALB
    |
OrderService (ECS Fargate :8000)
    |-- Aurora PostgreSQL (orders, users, order_items)
    |-- ElastiCache Redis (product catalog cache - shared)
    |-- calls InventoryService POST /decrement
    |-- calls PaymentService POST /charge (unchanged)
    |-- calls ShippingService POST /quote (unchanged)

InventoryService (ECS Fargate :8003) - NEW
    |-- DynamoDB week6-inventory
    |-- GET /products/ and GET /products/:id
    |-- POST /decrement (atomic conditional update)

PaymentService (ECS Fargate :8001) - unchanged from Week 4
ShippingService (ECS Fargate :8002) - unchanged from Week 4

ElastiCache Redis
    |-- Shared across all OrderService instances
    |-- Survives individual instance restarts
    |-- TTL: 300 seconds per product entry

Aurora PostgreSQL cluster
    |-- 1 writer (db.t3.medium) - all writes go here
    |-- 1 reader (db.t3.medium) - Scenario C replica lag
    |-- Orders and users only - no products table
```

## What changed from Week 4

| Component | Week 4 | Week 6 |
|---|---|---|
| Product data | Shared PostgreSQL | DynamoDB via InventoryService |
| Order data | Shared PostgreSQL | Aurora (OrderService only) |
| Product cache | In-process LRU | ElastiCache Redis |
| Stock decrement | SQL UPDATE in transaction | DynamoDB conditional UpdateItem |
| Services | 3 | 4 (+ InventoryService) |

## The new failure mode: cross-service consistency gap

In Week 4, creating an order and decrementing stock was one transaction:
  BEGIN; INSERT INTO orders ...; UPDATE products SET stock_count -= qty; COMMIT;

In Week 6, these are two separate operations in two storage systems:
  1. InventoryService: DynamoDB conditional UpdateItem (atomic per item)
  2. OrderService: Aurora INSERT orders + order_items

If step 1 succeeds and step 2 fails, stock was decremented but no
order was created. The customer may have a charge but no order confirmation.
This is the distributed transaction problem that SAGA pattern (Week 11) solves.

Scenario B makes this gap observable: a deliberate sleep between
step 1 and step 2 lets you query both systems and see the inconsistency.

## The new instrument: Aurora replica lag

The CloudWatch dashboard has a new panel: AuroraReplicaLag (milliseconds).
Near-zero is healthy. Growth means the reader replica is falling behind
the writer - reads from the replica may return stale data.

Scenario C triggers lag deliberately and makes the consistency tradeoff
visible: you can have low-latency reads (use replica) or consistent reads
(use writer), not both at full scale.

## Repo structure

```
week6-data-storage/
  cdk/
    app.py
    stack.py         - Aurora cluster, DynamoDB, ElastiCache Redis,
                       4 Fargate services, CloudWatch dashboard
    cdk.json
    requirements.txt
  services/
    order_service/   - Aurora + Redis + calls InventoryService
    inventory_service/ - DynamoDB owner (NEW this week)
    payment_service/ - unchanged from Week 4
    shipping_service/ - unchanged from Week 4
  scripts/
    seed.py          - DynamoDB products + Aurora users
    break_scenarios.py
  load-test/
    load-test.yml          - 100/s for stress testing
    load-test-containment.yml - 20/s for clean observation
```

## Cost estimate

| Resource | Cost/hr | Cost/day |
|---|---|---|
| Aurora (2x t3.medium) | ~$0.10 | ~$2.40 |
| ElastiCache (t3.micro) | ~$0.017 | ~$0.41 |
| 4x Fargate | ~$0.40 | ~$9.60 |
| NAT Gateway | ~$0.05 | ~$1.20 |
| 2x ALB | ~$0.02 | ~$0.48 |
| Total | ~$0.59 | ~$14.09 |

Aurora is the dominant cost. Run cdk destroy after every session.
