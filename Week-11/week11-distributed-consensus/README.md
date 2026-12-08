# Info7375 Week 11 - Distributed Consensus (SAGA Pattern)

## Architecture

```
                        +-------------------+
   client ----------->  |  Public ALB        |
                        +-------------------+
                                |
                        +-------------------+
                        |  OrderService       |
                        |  (SAGA orchestrator)|
                        |  Aurora Postgres:   |
                        |    orders            |
                        |    saga_state         |
                        |    outbox_events       |
                        +-------------------+
                          |       |        |
                          v       v        v
                    +--------+ +--------+ +-----------+
                    |Inventory| |Payment | |Shipping    |
                    |Service  | |Service | |Service     |
                    |DynamoDB | |(stub)  | |(stub)      |
                    +--------+ +--------+ +-----------+
                          ^       ^        ^
                          +-------+--------+
                           Internal ALB (:8003/:8001/:8002)

  OrderService --publishes outbox events--> SNS Topic --> SQS (verification)
```

This is Week 6's topology with one addition: every call from
OrderService to a downstream service is now a SAGA step with a
compensating counterpart, coordinated by an orchestrator instead of
being a bare, unguarded sequence.

## What changed this week

Week 6 ended with a specific, observed incident: Scenario B injected a
60-second sleep between the DynamoDB stock decrement and the Aurora
order insert, and querying both stores during that window showed
DynamoDB at stock_count=499 while Aurora showed 0 orders. The
`services/order_service/main.py` file from that week had a comment -
`# NOTE: CONSISTENCY GAP HERE` - sitting exactly between those two
calls, with nothing to undo the DynamoDB side if the Aurora side never
happened.

Week 11 replaces that gap with `saga.py`: an orchestrator that treats
"reserve inventory, charge payment, create shipment, record the order"
as four steps, each with a real compensating action, run in reverse
order the moment any step fails. Every step call carries an
idempotency key derived from `(order_id, step_name)`, which is what
makes both client-side retries (Scenario B) and orchestrator crash
recovery (Scenario D) safe to just re-run rather than requiring
careful reasoning about exactly which step was in flight.

## Comparison table: Week 6 vs Week 11

| Property | Week 6 Data Storage | Week 11 Distributed Consensus |
| --- | --- | --- |
| Cross-service consistency | None - bare call sequence | Orchestrated SAGA with compensations |
| What undoes a partial failure | Nothing (this was the bug) | Compensating transactions, reverse order |
| Retry safety | Not addressed | Idempotency keys on every step, both directions |
| Client-side duplicate submission | Would create two orders/two charges | Caller-supplied order_id + PK conflict handling -> `resubmitted: true` |
| Process crash mid-operation | Undefined - whatever state DynamoDB/Aurora were in when it died | Saga state persisted before every step; recovery loop resumes from exactly there |
| Event delivery | N/A | Outbox pattern - order state change and event recorded in the same Aurora transaction |
| Local dev database | Aurora Postgres via docker-compose `postgres:15` | Same - and it matters more this week, see below |

## Why local dev uses Postgres, not SQLite

Every prior week's docker-compose ran a real `postgres:15` container,
never SQLite - this week is where that choice actually matters. SQLite
takes a whole-database write lock; under Scenario B's concurrent
duplicate submissions, that produces a hang, not a clean error. Aurora
Postgres in production does row-level locking with proper MVCC, and
the fix for the duplicate-submission race (catching the primary key
`IntegrityError` when two concurrent requests both pass the
"does this order exist" check before either commits) is the standard
Postgres pattern for exactly this problem. Local dev needs to run the
same database engine as production to validate that fix meaningfully -
this was confirmed directly: the identical concurrent-duplicate test
that hung against SQLite completed cleanly against Postgres, with
exactly one of ten concurrent requests running the saga and the other
nine correctly reporting `resubmitted: true`.

## Orchestration vs. choreography

This SAGA is orchestrated: OrderService is a single coordinator that
calls each downstream service and decides what happens next.
Choreography - where each service publishes an event and the next
service reacts to it, with no central coordinator - is the usual
alternative and is not implemented here. The tradeoff:

| | Orchestration (this implementation) | Choreography |
| --- | --- | --- |
| Where the saga's state lives | One place (`saga_state` table) | Emergent, spread across every service's view of events it has seen |
| Compensation ordering | Explicit, in one function | Implicit - each service must know what to undo when it sees a failure event |
| Single point of coordination | Yes - OrderService | No |
| What happens if the coordinator crashes | Scenario D: state is durable, a recovery loop resumes it | N/A - no coordinator to crash, but no single place to look either |

Given that Scenario D (orchestrator crash + recovery) is one of this
week's four Break scenarios, orchestration is the right choice for
making that failure mode observable at all - a choreographed system
has no analogous single point of failure to crash and recover.

## Repo layout

```
week11-distributed-consensus/
  cdk/
    app.py
    stack.py
    cdk.json
    requirements.txt
  services/
    order_service/
      main.py        - FastAPI app, SAGA state, outbox, recovery loop
      saga.py         - the orchestrator itself
      Dockerfile
      requirements.txt
    inventory_service/
      main.py         - DynamoDB, idempotent reserve/release
      ...
    payment_service/
      main.py         - stub, idempotent charge/refund
      ...
    shipping_service/
      main.py         - stub, idempotent create/cancel
      ...
  scripts/
    seed.py
    break_scenarios.py
  load-test/
    load-test.yml                 - 100 arrivals/second, 3 scenarios
    load-test-containment.yml     - 20 arrivals/second, 3 scenarios
  docker-compose.yml              - includes postgres:15
  RUNBOOK.md
  README.md
  ASSIGNMENT.md
```

## Key concepts

- Compensating transactions - the actual mechanism, not just the term.
- Idempotency keys as the property that makes retries AND crash
  recovery safe, not two separate concerns.
- The outbox pattern - why publishing an event needs to be atomic with
  the state change that caused it, and what "at least once" delivery
  means for anyone consuming those events downstream.
- Orchestration vs. choreography as a real architectural choice with
  a concrete consequence (Scenario D would not be observable the same
  way under choreography).
- Distributed transactions vs. SAGAs - two-phase commit is the
  textbook alternative and is not used here; ASSIGNMENT.md Part 1 asks
  students to reason about why.

## A known rough edge worth naming

When two requests race for the same `order_id`, the losing requests
return immediately with `resubmitted: true` and whatever `status` the
order had at that exact moment - which is usually `PENDING`, since the
winner's saga is still running. A client that wants the FINAL status
needs to poll `GET /orders/{order_id}` afterward. This is a reasonable
design (the alternative - blocking the loser's response until the
winner's saga finishes - couples two unrelated requests' latency
together) but it is a real design decision, not an accident, and is
worth defending as such.
