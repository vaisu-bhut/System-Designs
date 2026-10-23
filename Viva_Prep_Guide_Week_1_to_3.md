# INFO 7375 System Design: Viva Prep Guide (Weeks 1–3)

---

# Week 1: Serverless Shipping Estimator

### 1. Architecture & Core Concepts
```
Client HTTP POST ---> [ API Gateway HTTP API ] ---> [ AWS Lambda (Python) ]
                                                               |
                                            +------------------+------------------+
                                            |                                     |
                                 [ Boundary Validation ]               [ ShippingStrategyFactory ]
                                 - Weight > 0, not bool                           |
                                 - Valid zone                                     v
                                                                       [ ShippingStrategy (ABC) ]
                                                                       - StandardShipping
                                                                       - ExpressShipping
                                                                       - OvernightShipping
```
- **Compute:** AWS Lambda (stateless, on-demand compute).
- **Front Door:** API Gateway HTTP API (AWS_PROXY v2.0 payload, low latency, cost-effective).
- **Strategy Pattern (Behavioral):** Encapsulates interchangeable rate-calculation algorithms behind a common interface (`ShippingStrategy` ABC).
- **Factory Pattern (Creational — Simple Registry):** Centralizes instantiation. `ShippingStrategyFactory` maps tier strings (`standard`, `express`, `overnight`) to strategy classes via a lookup dictionary.
- **Open/Closed Principle (OCP):** Adding a new shipping tier requires writing a new strategy class and registering it in the factory dictionary; the Lambda handler code remains unchanged.

### 2. Break Cases & Failure Behavior
- **Negative or Non-Numeric Weight (`weight: -5` or `"abc"`):**  
  *Behavior:* **400 Bad Request**.  
  *Why:* Boundary validation checks catch invalid input immediately before invoking business logic.
- **Boolean Weight (`weight: true`):**  
  *Behavior:* **400 Bad Request**.  
  *Why:* In Python, `bool` subclasses `int` (`isinstance(True, int) == True`). Explicitly checking `not isinstance(weight, bool)` prevents `true` from being evaluated as `1 kg`.
- **Unsupported Speed Tier (`speed_tier: "drone"`):**  
  *Behavior:* **400 Bad Request**.  
  *Why:* The Factory cannot find the tier in its registry and raises `UnsupportedSpeedTierError`. The handler catches this capability error and returns a 400.
- **Client vs Server Vantage Point:**  
  *Behavior:* A client experiencing socket timeout sees a failure, but CloudWatch Lambda `Errors = 0`. Handled 400 Bad Request responses are successful Lambda invocations, not Lambda errors.

---

# Week 2: Persistence & Consistency (DynamoDB)

### 1. Architecture & Core Concepts
```
Client HTTP GET/POST ---> [ API Gateway ] ---> [ Lambda Handler ] (Mediator)
                                                      |
                                  +-------------------+--------------------+
                                  |                                        |
                      [ Strategy + Factory ]                     [ QuoteRepository ]
                      (Shipping calculation)                     (Module-level Singleton)
                                                                           |
                                                                           v
                                                                 [ DynamoDB: QuotesTable ]
```
- **Compute & Storage:** Lambda + Amazon DynamoDB (managed NoSQL, pay-per-request, no connection pool).
- **Repository Pattern:** Decouples domain logic from database access. `QuoteRepository` is the single point importing `boto3` and translating storage exceptions into domain errors.
- **Singleton Pattern (Module-Level):** The DynamoDB table client is initialized once at the module level during container cold start (INIT phase) and reused across all warm invocations, avoiding repeated TCP/TLS handshakes.
  - *Testing Gotcha:* `moto` mocks AWS *after* Python imports run. Tests must call `importlib.reload(repository)` so the singleton binds to the mocked DynamoDB table.
- **Mediator Pattern:** The `lambda_handler` coordinates API Gateway events, Strategy calculation, and Repository persistence without direct coupling between them.
- **CAP & PACELC Theorems:**
  - *CAP:* In a network **Partition (P)**, choose between **Consistency (C)** and **Availability (A)**.
  - *PACELC:* **If P** choose A or C; **Else (E)** choose **Latency (L)** or **Consistency (C)**.
  - DynamoDB exposes the "Else" branch per request:
    - *Eventual Read (default):* Reads from 1 replica. Lower latency, cheaper (**0.5 RCU** per 4 KB).
    - *Strongly Consistent Read (`ConsistentRead=True`):* Queries quorum/leader. Guaranteed latest data, higher latency, double cost (**1.0 RCU** per 4 KB).

### 2. Break Cases & Failure Behavior
- **Malformed Quote ID (`GET /quotes/not-a-uuid`):**  
  *Behavior:* **400 Bad Request**.  
  *Why:* Regex validation fails at the handler boundary before querying DynamoDB.
- **Non-Existent Valid UUID (`GET /quotes/00000000-0000-0000-0000-000000000000`):**  
  *Behavior:* **404 Not Found**.  
  *Why:* UUID format is valid so it queries DynamoDB, but no item exists. The repository raises `QuoteNotFoundError`, mapped to a 404 response.
- **Simulated Server Crash (`POST __trigger_500__`):**  
  *Behavior:* **500 Internal Server Error**.  
  *Why:* Deliberate unhandled exception in the repository. The handler returns a generic 500 to the client without leaking database internals. The stack trace is logged to CloudWatch Logs.

---

# Week 3: Monolith on AWS (EC2 + ALB + RDS)

### 1. Architecture & Core Concepts
```
Client HTTP Requests
         |
         v
[ Application Load Balancer (ALB) ] (L7 proxy, /health check)
         |
         v
[ EC2 Instance: FastAPI Monolith (2 Uvicorn Workers) ]
   ├── Routes: /health, /products/, /orders/
   ├── In-Process LRU Cache (Cache-Aside on /products/)
   ├── Strategy Seams: PaymentProcessor (Stripe vs Stub), ShippingCalculator (Flat vs Weight vs Express)
   └── SQLAlchemy QueuePool (20 pool_size + 5 max_overflow per worker = max 50 connections)
         |
         v (Private Isolated Subnet)
[ RDS PostgreSQL Database ] (Products, Orders, Users, OrderItems)
```
- **Monolith Characteristics:** All modules (Catalog, Orders, Payment, Shipping) run in a single deployable OS process.
- **Core Problem — Shared Fate:** All endpoints share the same CPU, memory, event loop, and database connection pool. A bottleneck in one module impacts all other modules.
- **Strategy Seams:** Payment and Shipping logic are encapsulated behind Strategy interfaces inside the monolith, creating clean fault lines to extract them into microservices later.
- **Cache-Aside Pattern:** `/products/` checks in-process LRU cache first; on a miss, it queries PostgreSQL and populates the cache.

### 2. Break Scenarios (A–D)

#### Break Scenario A: Database Connection Pool Constriction
- **What was done:** Shrunk SQLAlchemy `pool_size` under load.
- **What happened:** Latency spiked dramatically (p99 rose to seconds), but EC2 CPU remained low/normal (~36%).
- **Why it happened (Mechanism):**
  - Requests queued up waiting for an available database connection from SQLAlchemy's `QueuePool`.
  - Worker threads were blocked on I/O waiting for connections, leaving CPU idle (**Head-of-Line Blocking**).
  - *Vantage Point Gotcha:* On Windows test machines, client failures were `EADDRINUSE` (client-side ephemeral port exhaustion), not server crashes.

#### Break Scenario B: Cold Cache Restart
- **What was done:** Restarted the monolith service / uvicorn workers.
- **What happened:** The in-process product cache was completely emptied.
- **Why it happened (Mechanism):**
  - In-process LRU cache lives in worker process RAM; restarting the process wipes the cache.
  - *Multi-Worker Flaw:* In a multi-worker setup, each worker maintains an isolated cache. An update or invalidation in worker 1 is invisible to worker 2 (cache incoherence).
  - *Fix:* Replace in-process cache with a shared distributed cache (Redis / AWS ElastiCache).

#### Break Scenario C: Dropping an Index (`ix_orders_user_status`)
- **What was done:** Dropped the composite database index on `orders(user_id, status)`.
- **What happened:** No measurable performance degradation occurred.
- **Why it happened (Mechanism):**
  - The application's test queries performed Primary Key lookups and inserts (`WHERE id = ?`).
  - The workload **never queried** `WHERE user_id = ? AND status = ?`.
  - *Lesson:* Dropping an index only impacts queries that actually use that index.

#### Break Scenario D: Payment Gateway Failure Injection (20% Failure Rate)
- **What was done:** Injected a 20% simulated failure rate into the payment strategy.
- **What happened:** ~20% of order attempts failed with **402 Payment Required**, while product browsing continued serving **200 OK** with zero errors. Target 5xx remained 0.
- **Why it happened (Mechanism):**
  - The Strategy seam isolated payment failure logic into a domain-level 402 business rejection instead of an uncaught application crash.
  - Demonstrates **Blast Radius Containment**: Order placement failed gracefully without taking down the rest of the application.
