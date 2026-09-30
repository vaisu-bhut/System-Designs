# Info7375 - Week 3: Monolith Architecture Lab

## Repo structure

```
week3-monolith/
|-- cdk/                    # AWS CDK infrastructure (Python)
|   |-- app.py              # CDK entry point
|   |-- stack.py            # VPC, EC2, RDS, ALB, CloudWatch
|   |-- cdk.json
|   `-- requirements.txt
|
|-- app/                    # FastAPI application (Python)
|   |-- main.py             # App entry point, middleware, routers
|   |-- requirements.txt
|   |-- models/
|   |   `-- orm.py          # SQLAlchemy models (Product, User, Order, OrderItem)
|   |-- repository/
|   |   `-- database.py     # Engine, pool, session factory, health check
|   |-- services/
|   |   |-- cache.py        # In-process LRU cache (intentional weak point)
|   |   |-- payment/
|   |   |   `-- strategies.py   # PaymentStrategy + StripeStrategy + StubStrategy
|   |   `-- shipping/
|   |       `-- strategies.py   # ShippingStrategy + FlatRate + WeightBased + Express
|   `-- routes/
|       |-- health.py       # GET /health -- first signal in every failure scenario
|       |-- products.py     # GET /products/ -- cache-fronted, 80% of load
|       `-- orders.py       # POST /orders/ -- write path, exercises both strategies
|
|-- scripts/
|   |-- seed.py             # Insert 1k products, 500 users, 5k orders
|   `-- gen_payload.py      # Generate Artillery payload.csv from live DB
|
|-- load-test/
|   `-- load-test.yml       # Artillery config -- ramp + hold + scenarios
|
`-- RUNBOOK.md              # Every command from deploy to teardown
```

## Lab rhythm

```
Build      -  cdk deploy - seed - verify /health - baseline Artillery run
Break      -  4 failure scenarios in RUNBOOK.md - Break Phase
Defend     -  answer the 6 interview questions with references to what you observed
```

## Strategy seams - what to look for

Both `services/payment/strategies.py` and `services/shipping/strategies.py`
follow the same pattern:

1. Abstract base class defines the interface
2. Concrete classes implement it independently
3. Context class (`PaymentProcessor`, `ShippingCalculator`) only knows the interface
4. Factory resolves which implementation runs based on env config

**Adding a new provider = one new class + one dict entry. Zero changes elsewhere.**

In Week 4, these seams become service boundaries. The interface stays identical;
the implementation moves over a network call.

## Cost estimate

| Resource         | Type        | Cost/day (approx) |
|------------------|-------------|-------------------|
| EC2              | t3.medium   | $0.75             |
| RDS              | t3.micro    | $0.48             |
| ALB              | 1 LCU       | $0.30             |
| CloudWatch       | metrics/logs| $0.10             |
| **Lab session (4hr)** |        | **~$0.65**        |

Run `cdk destroy` after every session.
