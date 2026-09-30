# INFO 7375: Systems Design — Lab 3 Report
**Monolith Architecture, Deployment, Baseline Load Testing & Failure Mode Analysis**  
**Author:** Rutuja  
**Date:** September 2026  

---

## Executive Summary

In this lab, we built, diagnosed, deployed, benchmarked, and systematically stressed a multi-tiered e-commerce monolith application on AWS. The application comprises a FastAPI backend, an in-process LRU cache, SQLAlchemy ORM with connection pooling, and an RDS PostgreSQL relational database, fronted by an AWS Application Load Balancer (ALB).

We evaluated the architectural characteristics of a monolith under normal conditions (Baseline) and through four targeted fault injection scenarios:
1. **Scenario A (Connection Pool Exhaustion):** Proving that monolith performance collapses due to connection queuing rather than compute bottlenecks.
2. **Scenario B (Cache Stampede):** Demonstrating the limitations of in-process caching across app lifecycles and horizontal scaling.
3. **Scenario C (Missing Index / Head-of-Line Blocking):** Demonstrating cross-module blast radius where an unindexed order query degrades the unrelated product catalog.
4. **Scenario D (User Brain Damage / Strategy Pattern Fault Isolation):** Verifying code-level failure containment via Strategy Seams.

---

## 1. System Architecture & Infrastructure

### 1.1 AWS Infrastructure Components (CDK)
- **Networking:** Custom Amazon VPC across 2 Availability Zones, containing 2 Public Subnets (ALB & EC2) and 2 Isolated Private Subnets (RDS).
- **Compute:** EC2 `t3.medium` instance running FastAPI via `uvicorn` (2 worker processes) managed by `systemd`.
- **Database:** Amazon RDS PostgreSQL `t3.micro` instance with credentials stored securely in AWS Secrets Manager.
- **Traffic Ingress:** AWS Application Load Balancer (ALB) performing health checks against `/health` and distributing traffic.
- **Observability:** CloudWatch Dashboard (`Info7375-Week3-Monolith`) tracking EC2 CPU, ALB Request Count, ALB p50/p99 Latencies, 5xx HTTP Errors, RDS CPU, and RDS DB Connections.

### 1.2 Deployment & Seeding
1. **Infrastructure as Code:** Deployed full AWS stack via AWS Cloud Development Kit (CDK).
2. **Code Deployment:** Application packaged and deployed seamlessly via AWS CodeDeploy.
3. **Database Population:** Tunneled to RDS via AWS Systems Manager (SSM) port forwarding on port `5433` and populated the dataset with **1,000 products, 500 users, and 5,000 historical orders**.

| Infrastructure Provisioning | CodeDeploy & /health Verification | Database Seeding via SSM Tunnel |
|:---:|:---:|:---:|
| ![CDK Deploy](./SS/Screenshot%202026-09-24%20154109.png) | ![Health Check](./SS/Screenshot%202026-09-24%20154632.png) | ![Seed DB](./SS/Screenshot%202026-09-24%20160715.png) |

---

## 2. Baseline Performance Benchmarking

### 2.1 Load Profile
Using Artillery with real user and product IDs generated from the live database (`payload.csv`), we applied a multi-phase load test:
- **Phase 1 (Warm-up):** 10 RPS (60s)
- **Phase 2 (Ramp):** 10 ➔ 100 RPS (120s)
- **Phase 3 (Peak load):** 100 RPS (300s)
- **Phase 4 (Ramp down):** 100 ➔ 5 RPS (60s)

### 2.2 Baseline Results
- **Total Requests:** 40,350 completed
- **Failed Virtual Users:** 0 (`vusers.failed: 0`)
- **HTTP Status Breakdown:**
  - `HTTP 200 (OK)`: 33,039 (Product catalog & single product views)
  - `HTTP 201 (Created)`: 7,125 (Orders successfully placed)
  - `HTTP 409 (Conflict)`: 178 (Expected inventory stock limits)
  - `HTTP 404 (Not Found)`: 8 (Expected lookup misses)
  - `HTTP 5xx (Server Errors)`: 0
- **Latency Distribution:**
  - `Median (p50)`: **40.0 ms**
  - `p95 Latency`: **111.1 ms**
  - `p99 Latency`: **223.7 ms**
  - `Mean Response Time`: **57.0 ms**
- **CloudWatch Observations:**
  - EC2 CPU stayed low between **15% – 25%**.
  - RDS DB active connections plateaued at **21 connections** (2 workers × 10 pool + 1 health check).
  - ALB Request Count reached ~6.15K requests/min.

| Baseline Artillery Summary | Baseline CloudWatch Dashboard |
|:---:|:---:|
| ![Baseline Terminal](./SS/Screenshot%202026-09-29%20214258.png) | ![Baseline CloudWatch](./SS/Screenshot%202026-09-29%20220025.png) |

---

## 3. Failure Mode & Break Scenarios

---

### Scenario A: Database Connection Pool Exhaustion

#### Objective
Evaluate monolith behavior when database connection capacity is artificially restricted (`DB_POOL_SIZE=1` per worker = 2 total connections) under a heightened 200 RPS peak load.

#### Observed Metrics & Comparison
| Metric | Baseline (`pool=20`, 100 RPS) | Scenario A (`pool=1`, 200 RPS) | Impact |
|---|---|---|---|
| **Total Requests** | 40,350 | 70,350 | 1.75x traffic |
| **p50 Latency** | 40 ms | 115.6 ms | ~3x increase |
| **p99 Latency** | 223.7 ms | **1,436.8 ms** | **6.4x degradation** |
| **Max Latency** | 1,549 ms | **6,698 ms** | High tail wait times |
| **Connection Timeouts** | 0 | **18,121 failed VUs** | Massive connection exhaustion |
| **EC2 CPU Utilization** | ~20% | **< 35%** | **Compute was NOT the bottleneck** |

| Scenario A CloudWatch Dashboard | Scenario A Terminal Metrics |
|:---:|:---:|
| ![Scenario A CloudWatch](./SS/breakA.png) | ![Scenario A Terminal](./SS/BreakA2.png) |

#### Key Finding
When the connection pool is starved, requests queue behind SQLAlchemy's `pool_timeout=5s`. Once the queue exceeds the timeout, socket timeouts occur (`ERR_SOCKET_TIMEOUT`). Crucially, **EC2 CPU remained low (<35%)**, illustrating the counter-intuitive monolith failure signature: *the system fails not because the server is out of compute, but because database connection throughput is saturated*.

---

### Scenario B: Cache Stampede (Thundering Herd)

#### Objective
Demonstrate the operational vulnerability of in-process LRU caching during application restarts and sudden traffic bursts.

#### Execution & Observations
1. **Restart:** The monolith service was restarted (`systemctl restart monolith`), invalidating and resetting the in-process cache to `hits: 0, misses: 0, hit_rate: 0`.
2. **Stampede Burst:** Artillery fired 300 simultaneous requests (`artillery quick --count 300 --num 1 http://$ALB_DNS/products/`).
3. **Cache Warm-up:**
   - **Pre-Stampede:** `hit_rate: 0.0`
   - **Post-Stampede:** `hit_rate: 0.991 (99.1%)` with `hits: 107, misses: 1`.

| Cold Cache (Pre-Stampede) | 300 Concurrent Requests Burst | Warm Cache (Post-Stampede) |
|:---:|:---:|:---:|
| ![Cold Cache](./SS/BreakB.png) | ![Stampede Burst](./SS/BreakB3.png) | ![Warm Cache](./SS/BreakB4.png) |

#### Key Finding
In-process memory caching is ephemeral. Any redeployment, server crash, or process restart completely empties the cache. Under high concurrency, simultaneous cache misses hammer the relational database concurrently before the cache warms up. Furthermore, in-process caches cannot be shared across horizontally scaled EC2 instances, presenting a strong case for distributed shared caching (e.g., Redis / AWS ElastiCache).

---

### Scenario C: Slow Query Injection & Head-of-Line Blocking

#### Objective
Demonstrate cross-module blast radius in a monolith: prove that dropping an index on the `orders` module degrades the performance of the unrelated `products` module through shared connection pool contention.

#### Execution & Observations
1. While under active 100 RPS load, the composite index `ix_orders_user_status` on the `orders` table was dropped in PostgreSQL:
   ```sql
   DROP INDEX ix_orders_user_status;
   ```
2. Unindexed join queries were executed, forcing full sequential table scans.

| Metric | With Index (Baseline) | Without Index (Scenario C) | Impact |
|---|---|---|---|
| **Max Latency** | 1,549 ms | **1,067 ms / Spikes to 500ms+ on CW** | Elevated tail latency |
| **p99 Latency** | 223.7 ms | **175.9 ms – 450 ms in CloudWatch** | Persistent latency degradation |
| **RDS DB Connections** | ~21 | **Maxed out across workers** | Heavy connection holding time |

| Dropping Index in PostgreSQL (`psql`) | CloudWatch Head-of-Line Degradation |
|:---:|:---:|
| ![Drop Index](./SS/BreakC.png) | ![Scenario C CloudWatch](./SS/BreakC2.png) |

#### Key Finding
In a monolithic architecture sharing a single database engine and connection pool, **there is zero blast radius containment**. A missing index or unoptimized query in the orders domain holds database connections longer, starving product catalog queries from acquiring connections. This demonstrates the operational rationale for database segregation and microservice pool isolation.

---

### Scenario D: User Brain Damage (UBD) & Strategy Fault Isolation

#### Objective
Verify fault isolation at the code level using the **Strategy Pattern** by injecting an artificial 20% payment provider failure rate (`PAYMENT_STUB_FAIL_RATE=0.2`).

#### Execution & Observations
- Injected `PAYMENT_STUB_FAIL_RATE=0.2` via `/opt/app/.env` and restarted the service.
- Executed full Artillery load test.

| Endpoint / Action | Total Requests | Successful (`200` / `201`) | Failures (`402`) | Failure Rate |
|---|---|---|---|---|
| **Product Browsing (`/products/`)** | 28,233 | 28,233 (`HTTP 200`) | **0** | **0.0% (Unaffected)** |
| **Order Placement (`/orders/`)** | 4,788 (excl. 409 conflicts) | 3,782 (`HTTP 201`) | **1,006 (`HTTP 402`)** | **21.0%** |
| **Total Workload** | 40,350 | 32,015 | 1,006 | Clean Error Containment |

| Strategy Failure Injection & Terminal Results | CloudWatch Verification (Clean Errors) |
|:---:|:---:|
| ![Scenario D Terminal](./SS/BreakD2.png) | ![Scenario D CloudWatch](./SS/BreakD.png) |

#### Key Finding
The Strategy Pattern seam cleanly isolated the external payment provider failure:
1. Payment failures surfaced strictly as `HTTP 402 Payment Required` within the `/orders/` route.
2. Product catalog browsing experienced **100% availability with 0 errors**.
3. **Monolith Architectural Lesson:** While code-level seams isolate predictable logic errors cleanly, an unhandled crash or memory leak in the payment provider would have terminated the shared `uvicorn` process and brought down all modules simultaneously.

---

## 4. Teardown & Resource Cleanup

To prevent ongoing AWS infrastructure costs, all cloud resources were cleanly destroyed via CDK (`cdk destroy -f`), achieving complete deletion of all 49 stack resources:

```powershell
cd cdk
cdk destroy -f
```

| CDK Destroy Initiation | CDK Stack Complete Deletion (`49/49 DELETE_COMPLETE`) |
|:---:|:---:|
| ![CDK Destroy Initiated](./SS/Screenshot%202026-09-29%20225124.png) | ![CDK Destroy Complete](./SS/Screenshot%202026-09-29%20225157.png) |

---

## 5. Defense & Systems Design Interview Preparation

### Q1: Why did p99 latency spike in Scenario A while EC2 CPU remained low?
> **Answer:** The bottleneck was not compute or memory capacity on EC2, but database connection pool limits. With `pool_size=1`, worker processes quickly exhausted available database connections under high arrival rates. Incoming requests were forced into an internal connection queue waiting for `pool_timeout=5s`. The unlucky requests at the tail of the distribution waited the full timeout duration before failing, causing a massive p99 spike despite low CPU utilization.

### Q2: Why is looking at p99 latency more important than average latency?
> **Answer:** Average latency hides tail outliers. In an e-commerce platform, if 95% of requests take 20ms and 5% take 5,000ms, the average looks misleadingly healthy (~269ms), but 1 out of every 20 customers experiences unacceptable lag and abandons checkout. Percentile metrics (p50, p95, p99) accurately depict the user experience across the distribution.

### Q3: What is the main weakness of an in-process cache demonstrated in Scenario B?
> **Answer:** In-process caches are non-persistent and unshared:
> 1. **Restart Fragility:** Every software update, crash, or restart clears the cache, creating a cache stampede against the database.
> 2. **Scaling Inefficiency:** In horizontal multi-instance or multi-worker deployments, each process maintains an independent cache. A request hitting Instance A does not warm the cache for Instance B, resulting in duplicated database load. A distributed cache like Redis solves this.

### Q4: Explain Head-of-Line blocking in the context of Scenario C.
> **Answer:** In a monolith with a shared database and connection pool, queries from all application domains compete for the same connection pool slots. When order queries become slow due to missing indexes, they hold connections open for extended durations. Unrelated, fast queries (such as product browsing) are blocked from acquiring connections simply because they are queued behind slow order queries.

### Q5: How did the Strategy Pattern provide failure containment in Scenario D?
> **Answer:** The Strategy Pattern decoupled the order processing business logic from the specific payment implementation. By returning explicit error representations rather than crashing the thread, failure was constrained strictly to the payment seam and translated to an HTTP 402 client error without affecting the product catalog or health check routes.

---

## Conclusion
Week 3 demonstrated that monoliths provide high development velocity and fast local communication, but introduce severe blast-radius and operational coupling risks:
1. Connection pool exhaustion degrades the entire application while compute sits idle.
2. In-process caches fail to survive restarts or scale horizontally.
3. Unindexed queries in one module degrade all other unrelated modules.
4. Clean architectural seams (Strategy Pattern) are essential for failure isolation and pave the direct pathway toward microservice decomposition in Week 4.
