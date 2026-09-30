# INFO7375 - Week 4: Microservices Architecture Lab

## The core question this week answers

Week 3 Scenario C showed that a slow DB query degraded ALL endpoints
because all modules shared a connection pool. Week 3 Scenario D showed
that a payment crash would take down products too.

Week 4 answers: what changes when you split the monolith into services?

## Architecture

```
Internet
    |
Public ALB (HTTP :80)
    |
OrderService (ECS Fargate :8000)
    |-- owns: products table, orders table, users table (shared DB)
    |-- GET  /products/     -> in-process LRU cache -> RDS
    |-- GET  /products/:id  -> in-process LRU cache -> RDS
    `-- POST /orders/       -> ShippingService.POST /quote
                            -> PaymentService.POST /charge
                            -> RDS (persist order)

Internal ALB (private, not internet-facing)
    |-- :8001 -> PaymentService  (ECS Fargate, stateless)
    `-- :8002 -> ShippingService (ECS Fargate, stateless)

Shared RDS PostgreSQL (private subnet)
    `-- accessed ONLY by OrderService
        (PaymentService and ShippingService have no DB)
```

## Repo structure

```
week4-microservices/
|-- cdk/
|   |-- app.py
|   |-- stack.py          -- ECS Cluster, 3 Fargate services, 2 ALBs,
|   |                        RDS, X-Ray, CloudWatch, Service Discovery
|   |-- cdk.json
|   `-- requirements.txt
|-- services/
|   |-- order_service/
|   |   |-- main.py       -- FastAPI: products + orders, calls payment+shipping
|   |   |-- Dockerfile
|   |   `-- requirements.txt
|   |-- payment_service/
|   |   |-- main.py       -- FastAPI: POST /charge (stateless)
|   |   |-- Dockerfile
|   |   `-- requirements.txt
|   `-- shipping_service/
|       |-- main.py       -- FastAPI: POST /quote (stateless)
|       |-- Dockerfile
|       `-- requirements.txt
|-- scripts/
|   `-- break_scenarios.py
|-- load-test/
|   `-- load-test.yml     -- identical to Week 3 for direct comparison
`-- RUNBOOK.md
```

## What the Strategy pattern seams became

| Week 3 (monolith) | Week 4 (microservices) |
|---|---|
| `PaymentProcessor.charge()` | `httpx.post(PAYMENT_SERVICE_URL/charge)` |
| `ShippingCalculator.quote()` | `httpx.post(SHIPPING_SERVICE_URL/quote)` |
| `StubStrategy.process()` | `PaymentService POST /charge handler` |
| `FlatRateStrategy.calculate()` | `ShippingService POST /quote handler` |

The interface is identical. The transport changed from a function call
to an HTTP request. The `PAYMENT_SERVICE_URL` and `SHIPPING_SERVICE_URL`
environment variables in OrderService are the only references to where
the other services live - same principle as the strategy factory dict
in Week 3.

## New concepts introduced in Week 4

**Network timeouts** - `PAYMENT_TIMEOUT_S` and `SHIPPING_TIMEOUT_S`
in OrderService. Set too short → false failures. Set too long → slow
cascades. Scenario C explores this.

**Health aggregation** - OrderService `/health` polls downstream
services and reports their status. A degraded downstream service
changes the overall status to `degraded` without taking OrderService
down.

**Distributed tracing** - AWS X-Ray traces requests across all three
services. Each arrow in the service map shows latency percentiles and
error rates per inter-service call.

**ECS Exec** - the ECS equivalent of SSM Session Manager. Connect to
a running Fargate container for debugging without exposing SSH.

## Cost estimate

| Resource | Cost/hr | Cost/day |
|---|---|---|
| 3 * Fargate (0.25vCPU/0.5GB) | ~$0.30 | ~$7.20 |
| RDS t3.micro | ~$0.02 | ~$0.48 |
| 2 * ALB | ~$0.02 | ~$0.48 |
| NAT Gateway | ~$0.05 | ~$1.20 |
| **Total** | **~$0.59** | **~$14.16** |

No "stop" for Fargate - run `cdk destroy` after every session.
