# INFO 7375 Systems Design — Week 6 Lab Report
## Data Storage Patterns & Structural Proxy Architecture

**Author:** Rutuja  
**Course:** INFO 7375 Systems Design  
**Date:** October 22, 2026  
**Status:** Local Phase Complete | AWS Phase Complete  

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

## 5. AWS Cloud Deployment & Live Cloud Verification

The cloud infrastructure was deployed to AWS `us-east-1` using AWS CDK, establishing a fully managed multi-tier topology:
* **Aurora PostgreSQL Cluster:** Multi-AZ with 1 Writer (`db.t3.medium`) and 1 Reader Replica (`db.t3.medium`) dedicated to `OrderService`.
* **Amazon ElastiCache for Redis:** External memory cache (`cache.t3.micro`) shared across all ECS task instances.
* **Amazon DynamoDB:** NoSQL storage (`week6-inventory`) dedicated to `InventoryService` for atomic stock management.
* **4 ECS Fargate Microservices:** `OrderService` (:8000), `InventoryService` (:8003), `PaymentService` (:8001), and `ShippingService` (:8002).

---

### Step 1: AWS Infrastructure Provisioning (`cdk deploy`)
The CloudFormation deployment completed cleanly in 322 seconds, synthesizing the VPC, subnets, ALBs, ECS tasks, and managed databases:

![AWS Deployment Output](SS/AWSdeploy.png)

```
Outputs:
Week6DataStorageStack.PublicAlbDns = Week6D-Publi-gTEz6HOJsV89-513809138.us-east-1.elb.amazonaws.com
Week6DataStorageStack.InternalAlbDns = internal-Week6D-Inter-x2JNwnVOrb4A-508907516.us-east-1.elb.amazonaws.com
Week6DataStorageStack.AuroraWriterEndpoint = week6datastoragestack-auroracluster23d869c0-6efrpiwsbeml.cluster-c014iksk2vx8.us-east-1.rds.amazonaws.com
Week6DataStorageStack.AuroraReaderEndpoint = week6datastoragestack-auroracluster23d869c0-6efrpiwsbeml.cluster-ro-c014iksk2vx8.us-east-1.rds.amazonaws.com
Week6DataStorageStack.RedisEndpoint = week6-redis.fhct2b.0001.use1.cache.amazonaws.com
Week6DataStorageStack.InventoryTableName = week6-inventory
Week6DataStorageStack.ClusterName = info7375-week6
```

---

### Step 2: Cloud Polyglot Storage Seeding

#### 2.1 Seed DynamoDB (1,000 Products)
Executed `scripts/seed_dynamo.py` against the active AWS DynamoDB table `week6-inventory`, populating 1,000 items with initial `stock_count = 500`:

![AWS DynamoDB Seed Output](SS/AWSsed.png)

#### 2.2 Seed Aurora PostgreSQL (500 Users)
Because Aurora PostgreSQL resides in private VPC subnets with no public internet ingress, user seeding was executed directly inside the running `OrderService` ECS container using AWS ECS Exec:

![AWS Aurora Seed Output](SS/AWSsed2.png)

---

### Step 3: Demand-Driven Caching Validation on AWS

To verify that the ElastiCache Redis layer functions as an active caching proxy in AWS, an uncached product was queried sequentially through the Public ALB, and internal metrics were checked via `/health`:

1. **Initial Baseline:** Health check confirms initial state: `"hits": 3, "misses": 5`.
2. **First Query (Cache Miss):** Requesting product `eb8532a1-2ab1-4b3b-b6b8-f88ad5d4e0cc` resulted in a cache miss. `OrderService` queried `InventoryService` over the internal ALB, retrieved the product from DynamoDB, returned it to the client, and cached it in Redis.
   * `/health` verified: **`"misses"` incremented from 5 to 6** (`hits` remained 3).
3. **Second Query (Cache Hit):** Requesting the identical product immediately returned straight out of ElastiCache Redis RAM without touching DynamoDB.
   * `/health` verified: **`"hits"` incremented from 3 to 4** (`misses` remained 6).

![AWS Cache Miss vs Hit Timing](SS/CacheAWS.png)

![Redis Healthy Health Check](SS/healthyredis.png)

---

### Step 4: 9-Minute Artillery Baseline Containment Run (20 arrivals/sec)

With the product catalog seeded and cache warming confirmed, Artillery executed the full 9-minute containment load test (`load-test-containment.yml`) at 20 arrivals/second against `Week6D-Publi-gTEz6HOJsV89-513809138.us-east-1.elb.amazonaws.com`:

![AWS Baseline CloudWatch Dashboard](SS/AWSbaseline.png)

#### Baseline Performance Summary Table:
| Metric | Value | Architectural Significance |
|---|---|---|
| **Total Requests** | **20,554** | Sustained multi-scenario workload (Browse 70%, Single Product 10%, Orders 18%, Health 2%) |
| **Failed Virtual Users** | **0 (0.00%)** | 100% reliability; zero dropped connections under baseline load |
| **Orders Placed (HTTP 201)** | **1,585** | Complete cross-service order pipeline (DynamoDB decrement + Payment + Aurora insert) |
| **Median Response Time (p50)** | **25.8 ms** | Fast microsecond response driven by ElastiCache proxy |
| **p95 / p99 Latency** | **165.7 ms / 314.2 ms** | Well within operational SLA requirements |
| **Redis Cache Hit Rate** | **~95%+** | Climbed from cold start to >95%, shielding downstream InventoryService |
| **Aurora Replica Lag** | **9 ms – 25 ms** | Reader replica remained tightly synchronized with the writer instance |
| **Public ALB 5xx Errors** | **0** | No target or ALB 5xx errors generated |

---

## 6. AWS Cloud Break Scenarios & In-Class Atomicity Proofs

### Scenario A: Rolling ECS Task Restart & Decoupled Redis Cache Survival

* **Problem from Week 3:** In Week 3, the product cache was stored in-process inside Uvicorn memory. Restarting container instances wiped the cache completely, triggering a catastrophic **cache stampede** that spiked RDS CPU to 100%.
* **Week 6 Solution:** ElastiCache Redis is provisioned as an independent, shared cluster outside the container lifecycle.
* **Execution:** A rolling restart of `OrderService` was forced via `scripts/break_scenarios.py scenario_a_restart` (`forceNewDeployment=True`):

![Scenario A Terminal Trigger](SS/AWSA1.png)

* **CloudWatch Observation:** As old containers were drained and new containers launched, the newly booted `OrderService` containers immediately connected to the hot ElastiCache cluster.
  * **Redis Cache Hit Rate remained pinned at 99.97%** throughout the deployment.
  * **Aurora Writer CPU remained flat** with zero stampede spikes:

![Scenario A CloudWatch Cache Survival](SS/AWSA2.png)

---

### Scenario B: Cross-Service Consistency Gap (Dual-Write Problem)

* **Problem:** In Week 4, placing an order and decrementing inventory occurred inside one atomic SQL transaction (`BEGIN ... COMMIT`). In Week 6, polyglot persistence splits data across two distinct systems:
  1. `InventoryService`: DynamoDB atomic conditional decrement (`UpdateItem`).
  2. `OrderService`: Aurora PostgreSQL order persistence (`INSERT INTO orders`).
* **Observation:** To verify the dual-write flow, an order was placed via the Public ALB:
  * DynamoDB stock count before order: **`499`**.
  * Order placed via `POST /orders/`: Order ID `469f3a0e-e9ab-4117-b62f-25fe5fd4c345` confirmed (`status: confirmed`).
  * DynamoDB stock count after order: **`498`** (atomically decremented by 1).

![Scenario B Terminal Evidence](SS/AWSB.png)

* **Architectural Lesson:** If a network failure, container crash, or database timeout occurs after the DynamoDB decrement succeeds but before Aurora commits, stock has been decremented without an order being created. This motivates the **SAGA Pattern (Week 11)**, which uses compensating transactions to rollback distributed state without needing a two-phase commit coordinator.

---

### Scenario C: Aurora Writer Write Spike & Reader Replica Lag

* **Problem:** High write throughput on the Aurora writer instance creates replication stream backlogs for reader replicas. During periods of replica lag, reads routed to read replicas may return stale or outdated data.
* **Execution:** An interactive session was opened on `OrderService` via AWS ECS Exec, and a 1,000-iteration bulk write spike was executed against the Aurora writer:

![Scenario C Write Spike Terminal](SS/AWSC2.png)

* **CloudWatch Observation:** The write spike completed in 1.2 seconds, causing the CloudWatch metric **`AuroraReplicaLag` to rise above baseline (reaching up to 25 ms+ and spiking)** before the asynchronous Aurora storage engine caught up:

![Scenario C CloudWatch Replica Lag](SS/AWSC1.png)

---

### Scenario D: Storage Tier Bottleneck via DynamoDB Provisioning

* **Problem:** Proving that storage tier capacity limits cannot be overcome by scaling compute (ECS containers).
* **Execution:** The DynamoDB table `week6-inventory` and its Global Secondary Index (`category-index`) were updated from On-Demand to **Provisioned Capacity with only 5 Write Capacity Units (WCU)** and 10 Read Capacity Units (RCU). The 100/s Artillery stress test was then executed.
* **Observation:**
  * As write traffic exceeded 5 WCU, DynamoDB threw `ProvisionedThroughputExceededException`.
  * `InventoryService` entered exponential backoff retries.
  * The queue delay cascaded back to `OrderService`, causing response times to balloon from **25 ms to 2,060 ms mean** and **7,983 ms max**.
  * Artillery suffered **530 client socket timeouts (`ERR_SOCKET_TIMEOUT`)**, **530 failed virtual users**, and ALB HTTP 502 Bad Gateway responses:

![Scenario D CloudWatch Dashboard](SS/AWSD1.png)

![Scenario D Terminal Socket Timeouts](SS/AWSD2.png)

* **Key Takeaway:** Adding more ECS Fargate tasks under storage throttling only exacerbates the bottleneck by sending more concurrent requests against exhausted WCUs. The bottleneck must be solved at the storage tier (auto-scaling WCUs or caching).

---

### In-Class Live Concurrency Experiment: DynamoDB Atomic Conditional Decrement

During the live lecture demonstration, Professor Dino Konstantopoulos published a shared ALB endpoint (`Week6D-Publi-w6iriiUgBSdg-867439983.us-east-1.elb.amazonaws.com`) and a 10-product payload CSV where each product was seeded with only **100 units** in DynamoDB.

* **Class Execution:** Students ran Artillery concurrently against the shared deployment.
* **Mathematical Invariant Proven:**
  $$\text{Initial Stock (1,000)} = \text{Remaining Stock} + \text{Units Sold}$$
  * `ConditionExpression="stock_count >= :qty"` guaranteed that exactly 100 units could be sold per product.
  * Once inventory reached 0, DynamoDB rejected all subsequent order attempts across all students with `ConditionalCheckFailedException` $\rightarrow$ returning HTTP 409 (Insufficient stock).
  * **Not a single unit was oversold**, proving the mathematical atomicity of DynamoDB conditional writes under heavy multi-client concurrency.

---

## 7. Architectural Defend Questions & Viva Preparation

### Question A: The Stale Replica Dilemma (from Scenario C)
> *"A customer views a product page showing 'In Stock: 5', but when they click 'Place Order', they receive an HTTP 409 Conflict. What happened?"*
* **Answer:** This is caused by **Aurora Replica Lag**. The customer's browse request (`GET /products/{id}`) was routed to the **read replica**, which was lagging behind the writer by several milliseconds and served stale catalog data showing 5 units remaining. When the customer placed the order, the write operation was sent to the **authoritative writer / DynamoDB engine**, where the real-time stock was already 0. The atomic condition failed, returning HTTP 409.

### Question B: Compute vs. Storage Scaling (from Scenario D)
> *"Can you fix DynamoDB throttling during a flash sale by scaling up ECS Fargate tasks?"*
* **Answer:** **No.** ECS Fargate represents the stateless compute tier, while DynamoDB represents the stateful storage tier. If DynamoDB is provisioned at 5 WCU, adding 10 more Fargate containers will only increase the rate of incoming write attempts, deepening the retry queues, triggering retry storms, and worsening latency. The bottleneck must be resolved by switching DynamoDB to On-Demand capacity or provisioning higher WCUs.

### Question C: Redis `INCR` vs. DynamoDB Conditional Decrement
> *"Why use Redis `INCR` for page view counts instead of DynamoDB?"*
* **Answer:** **Cost and throughput efficiency.** In a 9-minute Artillery run generating 18,969 browse requests, incrementing a page counter in DynamoDB would consume **18,969 Write Capacity Units**, creating significant AWS billing charges. Redis `INCR` executes entirely in-memory at microsecond latency with zero disk write penalties, making it the ideal tool for high-throughput counters, rate limiters, and leaderboards. DynamoDB conditional writes are reserved for authoritative state transitions that require strong consistency guarantees.

---

## 8. Cloud Teardown & Cost Management

To eliminate ongoing cloud infrastructure costs (~$14.09/day, dominated by Aurora Multi-AZ db.t3.medium instances and NAT Gateways), `cdk destroy` was executed in the CDK workspace:

```bash
cd week6-data-storage/cdk/
cdk destroy
```

![AWS CDK Destroy Output](SS/AWS_CdkDestroy.png)

All AWS CloudFormation resources, ECS task definitions, ALBs, ElastiCache nodes, and Aurora clusters were cleanly terminated and removed from the AWS account.

---

## 9. Conclusion & The Course Arc

Week 6 successfully realized **Polyglot Persistence and External Shared Caching**:
1. **True blast radius containment:** A failure or lock contention in `InventoryService`'s DynamoDB storage does not exhaust `OrderService`'s Aurora connection pool.
2. **Resilience to restarts:** External ElastiCache Redis eliminates the Week 3 cache stampede failure mode.
3. **The next frontier:** Polyglot persistence introduces the distributed consistency gap (Scenario B), setting the architectural stage for **Week 11's SAGA Pattern** to orchestrate distributed transactions with compensating rollbacks.

