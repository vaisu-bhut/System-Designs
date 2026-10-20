# INFO 7375 Systems Design — Week 6 Lab Report
## Data Storage Patterns & Structural Proxy Architecture

**Author:** Rutuja  
**Course:** INFO 7375 Systems Design  
**Date:** October 20, 2026  
**Status:** Local Phase Complete | Ready for AWS Phase  

---

## 1. Executive Summary & Architectural Evolution

Week 6 resolves the central design dilemma left open in Week 4: **What happens when you stop sharing a single database across microservices?**

In Week 4, microservices were split at the process tier (running on independent ECS containers), but they all shared a single PostgreSQL database instance. While this achieved process isolation, it did not achieve **data tier isolation**—a slow downstream query or table lock would exhaust the database connection pool and cascade across all services.

Week 6 introduces **Polyglot Persistence**: each service owns and isolates its dedicated storage engine matching its data access characteristics, backed by a shared external cache:

```
                                     Internet
                                         │
                                   Public ALB
                                         │
                             OrderService (ECS :8000)
                             ├── Aurora PostgreSQL (Orders, Users, Order_Items)
                             ├── ElastiCache Redis (Catalog Cache, TTL=300s)
                             └── Inter-Service HTTP Calls:
                                 ├── InventoryService (ECS :8003) ──> DynamoDB (week6-inventory)
                                 ├── PaymentService (ECS :8001)   ──> POST /charge
                                 └── ShippingService (ECS :8002)  ──> POST /quote
```

### The Course Trajectory
* **Week 3 (Monolith):** 1 process, 1 database, shared everything. Slow queries degrade all endpoints via thread/connection pool contention.
* **Week 4 (Microservices, Shared DB):** Separate processes, shared database. Process isolation works, but pool isolation fails.
* **Week 6 (Polyglot Persistence & Shared Cache):** Separate processes, separate databases, shared external cache. True blast radius containment, but introduces a distributed consistency gap.
* **Week 11 (Distributed Transactions):** SAGA pattern using compensating transactions to resolve the distributed consistency gap.

---

## 2. Homework Questions & In-Depth Solutions

### Question 1: Source Code & AWS Patterns Analysis (from Notebook Cell 6)
> *"Find all patterns from the source code and AWS components used, list only the patterns and explain what they do."*

1. **Proxy Pattern (Structural / Caching & Virtual Proxy):**
   * *Where used:* `sd-proxy.ipynb` and `OrderService` `cache_get()` / Redis layer.
   * *What it does:* Acts as a surrogate/placeholder for an underlying resource. Intercepts requests to check if data is already cached in memory. If so, it returns it instantly; otherwise, it delegates to the downstream service/database and stores the result.
2. **Polyglot Persistence Pattern (Architectural):**
   * *Where used:* Aurora PostgreSQL (orders, users), DynamoDB (inventory, products), ElastiCache Redis (catalog cache).
   * *What it does:* Selects specialized database engines tailored to distinct domain requirements (relational ACID for orders, fast key-value sharding for products, microsecond RAM for caching) rather than forcing all domains into one database.
3. **Cache-Aside / Demand-Driven (Lazy) Caching Pattern:**
   * *Where used:* `OrderService` (`main.py: cache_get()`, `cache_set()`) and Redis.
   * *What it does:* The application code lazily populates the cache only on read misses. Redis never pulls from the database proactively.
4. **Write-Through Invalidation Pattern:**
   * *Where used:* `OrderService` stock decrement handling.
   * *What it does:* When an order decrements stock, `InventoryService` returns the new stock count, and `OrderService` immediately overwrites the corresponding Redis cache entry with the new value so subsequent reads stay fresh without waiting for the 300s TTL.
5. **Distributed Advisory Locking Pattern (`pg_advisory_xact_lock`):**
   * *Where used:* `order_service/main.py: lifespan()` (`SELECT pg_advisory_xact_lock(74375)`).
   * *What it does:* Uses PostgreSQL application-level advisory locks to serialize table creation DDL statements across concurrent Uvicorn workers on fresh volume startup.
6. **Atomic Conditional Update Pattern:**
   * *Where used:* `InventoryService` (`POST /decrement`) via DynamoDB `UpdateItem`.
   * *What it does:* Uses conditional expressions (`SET stock_count = stock_count - :qty WHERE stock_count >= :qty`) to ensure inventory decrements happen atomically in one round-trip without race conditions or overselling.
7. **Idempotent Resource Provisioning Pattern:**
   * *Where used:* `docker-compose.yml: dynamo-setup` (`init_dynamo.sh`).
   * *What it does:* Verifies whether a resource exists (`describe-table`) before attempting creation (`create-table`), preventing fatal errors on repeat runs.
8. **Graceful Degradation / Fallback Pattern:**
   * *Where used:* `OrderService` Redis exception wrappers (`try/except redis.RedisError`).
   * *What it does:* If Redis fails or is unreachable, the system catches the error, logs a warning, and falls back directly to `InventoryService` so user traffic continues uninterrupted.
9. **Exponential Backoff and Jitter Retry Pattern:**
   * *Where used:* `InventoryService` (`DYNAMODB_MAX_RETRIES`) via Boto3 DynamoDB client.
   * *What it does:* Automatically retries throttled requests (`ProvisionedThroughputExceededException`) with randomized increasing delays to prevent retry storms.
10. **CQRS / Read-Write Replica Separation Pattern:**
    * *Where used:* Aurora PostgreSQL cluster (1 Writer instance, 1 Reader replica).
    * *What it does:* Routes write operations (INSERT, UPDATE) strictly to the writer instance, while routing high-volume read queries (SELECT) to read replicas.
11. **Dual-Write Consistency Gap Pattern (Motivating SAGA):**
    * *Where used:* Distributed transaction across DynamoDB and Aurora in `OrderService`.
    * *What it does:* Demonstrates the partial-failure risk in distributed systems where stock is decremented in DynamoDB but order insertion fails in Aurora.

---

### Question 2: Concurrency & Startup Lock (from Notebook Cell 7)
> *"Does the `pg_advisory_xact_lock` fix in `order_service/main.py` catch the `CREATE TABLE` race on a fresh volume? Why did I have to do this?"*

* **Answer:** **Yes.** When `OrderService` boots with multiple Uvicorn worker processes (e.g., 2 workers) against a fresh database volume, all workers execute the startup lifespan hook concurrently. Even though statements use `CREATE TABLE IF NOT EXISTS`, PostgreSQL checks table existence and writes internal catalog entries inside a transaction. When both workers execute this simultaneously, both see that the table does not exist and both attempt to write catalog entries, resulting in a fatal catalog collision:
  `duplicate key value violates unique constraint "pg_type_typname_nsp_index"`.
* Executing `SELECT pg_advisory_xact_lock(74375)` acquires a transaction-scoped lock: Worker 1 acquires the lock, completes all three `CREATE TABLE` statements, and commits. Worker 2 blocks at that lock line until Worker 1 commits, at which point Worker 2 sees the tables already exist and proceeds cleanly.

---

### Question 3: DynamoDB Setup Idempotency (from Notebook Cell 7)
> *"Does the dynamo-setup idempotency fix catch the repeat `docker compose up` failure (`aws dynamodb describe-table` before `aws dynamodb create-table`) in `docker-compose.yml`? Why did I have to do this?"*

* **Answer:** **Yes.** On the first `docker compose up`, the DynamoDB table does not exist, so `describe-table` fails, falling back to execute `create-table`. On subsequent `docker compose up` runs (or container restarts), `describe-table` succeeds with exit code 0, executing `&& echo 'Table already exists, skipping'` and skipping creation. Without this check, running `create-table` on an existing table throws `ResourceInUseException: Cannot create table, table already exists` and exits with an error code, marking the setup container as failed.

---

### Question 4: DynamoDB Local Health Check (from Notebook Cell 7)
> *"Is the DynamoDB Local health check fix correct? How is that different from Week 4?"*

* **Answer:** **Yes.** 
  * In Week 4, the health check used `curl -f http://localhost:8000/ || exit 1`. The `-f` flag treats HTTP status codes $\ge 400$ as fatal errors. DynamoDB Local exposes an RPC API rather than a web page, so sending a raw GET request to `/` returns **HTTP 400 Bad Request (`MissingAction`)**. Consequently, `curl -f` always failed, mistakenly marking DynamoDB Local unhealthy.
  * In Week 6, replacing `-f` with `curl -s -o /dev/null http://localhost:8000/ || exit 1` checks that the server port is listening without failing on the expected HTTP 400 response code.

---

### Question 5: Lazy Caching Mechanics (from Notebook Cell 16)
> *"When does Redis read the database to cache it?"*

* **Answer:** **Redis never reads the database proactively.** Redis is purely passive storage. The caching pattern is **demand-driven (lazy / cache-aside)**:
  1. Request arrives for `GET /products/{id}`.
  2. `OrderService` checks Redis first (`cache_get`).
  3. **Cache Hit:** If found in Redis, returns immediately (~1ms).
  4. **Cache Miss:** If missing, `OrderService` calls `InventoryService` $\rightarrow$ reads DynamoDB $\rightarrow$ stores in Redis (`cache_set`) with TTL = 300s $\rightarrow$ returns to client.
  5. Subsequent requests for the same product hit Redis directly.
  * This is why cache hit rates start at 0% on startup and climb to 90%+ as traffic warms up.

---

### Question 6: Data Structures for LRU Caching (from Notebook Cell 3)
> *"Why is a heap not a better structure for a classic LRU (Least Recently Used) cache?"*

* **Answer:**
  * **Classic LRU:** Implemented with a **Doubly Linked List + Hash Map**. Moving an accessed item to the head of the list requires $\mathcal{O}(1)$ pointer updates. Hash map lookups require $\mathcal{O}(1)$. Both `get()` and `put()` run in strict $\mathcal{O}(1)$ time.
  * **Min-Heap (Priority Queue):** While a heap can track access timestamps, updating an existing key's timestamp requires finding the node ($\mathcal{O}(n)$ or $\mathcal{O}(1)$ with hash tracking) and re-sifting/re-bubbling ($\mathcal{O}(\log n)$). Every read operation in a heap incurs an $\mathcal{O}(\log n)$ penalty.
  * A heap is suited for **LFU (Least Frequently Used)** eviction policies where frequency counters are compared, not LRU recency.

---

## 3. Local Testing Execution & Verified Evidence

All local testing was executed in the [`Week-6/code`](file:///c:/Users/Rutuja/Desktop/System-Designs/Week-6/code) environment. Below is the step-by-step verification with screenshots captured in [`Week-6/SS/`](file:///c:/Users/Rutuja/Desktop/System-Designs/Week-6/SS):

---

### Step 1: Container Orchestration & Health Baseline
All 7 local microservices and data tiers were spun up via Docker Compose.

![Docker PS Output](SS/dockerps.png)

```
NAME              IMAGE                          STATUS
week6-dynamodb    amazon/dynamodb-local:latest   Up (healthy)
week6-inventory   code-inventoryservice          Up (healthy)
week6-order       code-orderservice              Up (healthy)
week6-payment     code-paymentservice            Up (healthy)
week6-postgres    postgres:15                    Up (healthy)
week6-redis       redis:7-alpine                 Up (healthy)
week6-shipping    code-shippingservice           Up (healthy)
```

The unified `/health` endpoint confirms that all internal connections (PostgreSQL/Aurora, Redis, DynamoDB Local, Payment, Shipping) are healthy:

![Health Check Output](SS/health_check.png)

---

### Step 2: Polyglot Storage Seeding

#### 2.1 Seed DynamoDB (1,000 Products)
`InventoryService` seeded 1,000 products into DynamoDB Local using batch writes:

![Seed DynamoDB Output](SS/SeedDDB.png)

#### 2.2 Seed PostgreSQL (500 Users)
`OrderService` seeded 500 users into local PostgreSQL:

![Seed PostgreSQL Output](SS/SeedADB.png)

---

### Step 3: Load Test Payload Generation
Generated `load-test/payload.csv` containing 501 lines with paired `user_id,product_id` for Artillery load testing:

![Verify Payload Output](SS/verifypayload.png)

---

### Step 4: Demand-Driven Caching Validation (Miss vs. Hit Timing)
To prove the performance impact of the Redis caching proxy:
* **First Call (Cache Miss):** `OrderService` misses Redis, calls `InventoryService`, queries DynamoDB Local, populates Redis $\rightarrow$ **`0.013690s`**.
* **Second Call (Cache Hit):** `OrderService` retrieves the object straight from Redis RAM $\rightarrow$ **`0.009927s`** (instant microsecond retrieval).

![Cache Miss vs Cache Hit Timing](SS/CacheMissHit.png)

---

### Step 5: Order Placement & Atomic Stock Decrement
Placed an order through `POST /orders/` with item quantity = 1.
* The order completed with status `"confirmed"`.
* The stock count for product `f27061af-a4aa-42da-9187-3f552d9f4405` decremented from `500` to **`499`** in DynamoDB.
* `OrderService` updated the Redis cache entry to reflect the new stock count `499`:

![Order Placement and Stock Decrement](SS/OrderStock.png)

---

### Step 6: Local Scenario A — Cache Survival on Restart
Simulated a container restart of `OrderService` (`docker compose restart orderservice`). Unlike Week 3's in-process LRU cache (which was wiped out on restart, triggering a cache stampede), Week 6's external Redis cache remained hot:
* Health check confirms `"hits": 16` survived the container restart without cache loss.

![Restart Resilience Scenario A](SS/RestartResilience.png)

---

### Step 7: Clean Environment Teardown
After all test verifications, the local environment was cleanly shut down:

![Docker Compose Down Output](SS/dockerrm.png)

---

## 4. Local Bug Fixes & Engineering Changes Summary

During local development, three critical engineering fixes were implemented:
1. **PostgreSQL Host Port Collision:** Windows host had local PostgreSQL listening on port 5432. Mapped container port to host port `5433:5432` in [`docker-compose.yml`](file:///c:/Users/Rutuja/Desktop/System-Designs/Week-6/code/docker-compose.yml#L33) to prevent startup failures.
2. **AWS CLI Entrypoint in `dynamo-setup`:** The official `amazon/aws-cli` container has `ENTRYPOINT ["aws"]`, causing `command: sh -c ...` to fail with `Found invalid choice 'sh'`. Solved by mounting [`init_dynamo.sh`](file:///c:/Users/Rutuja/Desktop/System-Designs/Week-6/code/scripts/init_dynamo.sh) and overriding entrypoint to `["/bin/sh", "/init_dynamo.sh"]`.
3. **SQLAlchemy 2 / psycopg2 Driver Resolution:** SQLAlchemy 2.0+ defaults `postgresql://` to `psycopg3`. Configured `postgresql+psycopg2://` in [`order_service/main.py`](file:///c:/Users/Rutuja/Desktop/System-Designs/Week-6/code/services/order_service/main.py#L98) and script files to properly use `psycopg2-binary`.

---

## 5. Roadmap for Thursday (AWS Phase)

With all local logic, data models, seeding, and caching mechanics fully verified, Thursday's session will execute the cloud-scale evaluation:

1. **AWS Infrastructure Deployment:** Run `cdk deploy` in `week6-data-storage/cdk/` to provision:
   * Multi-AZ Aurora PostgreSQL cluster (1 Writer, 1 Reader replica).
   * Amazon ElastiCache for Redis cluster.
   * Amazon DynamoDB table (`week6-inventory`).
   * 4 ECS Fargate services behind Public & Internal ALBs.
2. **AWS Storage Seeding:** Seed 1,000 products into AWS DynamoDB and 500 users into AWS Aurora.
3. **Artillery Baseline Load Testing:** Run `artillery run load-test.yml` against the AWS Public ALB and monitor the CloudWatch dashboard:
   * Verify **Redis Cache Hit Rate** climbs above **90%+**.
   * Verify **Aurora Replica Lag** stays low (4–28 ms baseline).
4. **Cloud Break Scenarios:**
   * **Scenario A:** Rolling ECS task restart to observe flat Aurora CPU and persistent Redis hit rates.
   * **Scenario B:** Observe the cross-service consistency gap between DynamoDB stock decrements and Aurora order insertions.
   * **Scenario C:** Trigger a write spike on the Aurora writer to measure reader replica lag in CloudWatch.
   * **Scenario D:** Switch DynamoDB to provisioned capacity (5 WCU) to induce `ProvisionedThroughputExceededException` and observe exponential backoff retries.
5. **Immediate Cloud Teardown:** Execute `cdk destroy` to eliminate running costs.
