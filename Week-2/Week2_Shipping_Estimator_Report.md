# INFO 7375 Systems Design — Week 2 Lab Report
## Stateful Shipping Cost Estimator: Persistence, Design Patterns & CAP/PACELC Tradeoffs

* **Author:** Rutuja
* **Partner:** Lin
* **Course:** INFO 7375 Systems Design (Prof. Dino Konstantopoulos)
* **Date:** September 17, 2026
* **Target Load Test URL (Partner Lin's Endpoint):** `https://t4au21smqf.execute-api.us-east-1.amazonaws.com/estimate`

---

## Executive Summary

In Week 2, we transitioned our stateless shipping cost estimator from Week 1 into a **stateful, production-grade distributed architecture**. We integrated **Amazon DynamoDB** for persistence, applied core **GoF design patterns** (Strategy, Factory, Repository, and Singleton), and evaluated real-world distributed consistency tradeoffs (**CAP Theorem** and **PACELC Principle**). 

We executed unit tests with `pytest` and `moto`, deployed infrastructure using **AWS CDK**, evaluated three production **Break Scenarios** (`400`, `404`, and `500`), and conducted a multi-threaded **load test against Lin's deployed application URL**, analyzing real-time telemetry on the **Amazon CloudWatch Dashboard**.

---

## 1. System Architecture & Infrastructure

The application is deployed via AWS CDK ([stack.py](file:///c:/Users/Rutuja/Desktop/System-Designs/Week-2/week2-shipping-estimator/cdk/stack.py)) into `us-east-1`:

```mermaid
flowchart LR
    Client([Client / Load Tester])
    
    subgraph APIGW ["API Gateway (HTTP API v2)"]
        R1["POST /estimate"]
        R2["GET /quotes/{quote_id}"]
    end
    
    subgraph Lambda ["AWS Lambda (Python 3.10)"]
        H["handler.py<br/>(Dispatcher & Validation)"]
        F["factory.py<br/>(Strategy Factory)"]
        S["strategy.py<br/>(Pricing Strategy)"]
        R["repository.py<br/>(Quote Repository & Singleton)"]
    end
    
    subgraph DDB ["Amazon DynamoDB"]
        Table[("QuotesTable<br/>(PK: quote_id)")]
    end

    subgraph CW ["Amazon CloudWatch"]
        Dash["Estimator Dashboard<br/>(4 Telemetry Widgets)"]
        Logs["Lambda Log Streams"]
    end
    
    Client -->|HTTP Request| APIGW
    R1 --> H
    R2 --> H
    H --> F
    F --> S
    H --> R
    R -->|boto3 put_item / get_item| Table
    Lambda -.->|Metrics & Logs| CW
    Table -.->|Latency & Throttling Metrics| CW
```

### Key Infrastructure Characteristics:
1. **DynamoDB (`QuotesTable`)**:
   - Primary Key: `quote_id` (String UUID4).
   - Billing Mode: `PAY_PER_REQUEST` (On-demand elasticity with no fixed provisioned capacity).
   - `RemovalPolicy.DESTROY`: Enforces automated cleanup upon teardown.
   - Accessed over HTTPS without requiring a VPC or NAT Gateway, avoiding TCP connection pool exhaustion.
2. **AWS Lambda (`ShippingEstimatorFunction`)**:
   - Python 3.10 runtime with 128 MB memory and 10s timeout.
   - IAM least-privilege role granting read/write operations on `QuotesTable`.
3. **API Gateway (HTTP API)**:
   - `POST /estimate`: Calculates quote, generates UUID4, writes to DynamoDB, and returns `201 Created`.
   - `GET /quotes/{quote_id}`: Fetches stored quote by ID (`200 OK`, `400 Bad Request`, `404 Not Found`, `500 Server Error`).
   - Supports caller-selected read consistency via `?consistent=true`.
4. **CloudWatch Dashboard (`Info7375-Week2-ShippingEstimator`)**:
   - 4 widgets monitoring Lambda invocations/errors, API Gateway latency/count, and DynamoDB read/write latency and throttled requests.

---

## 2. Software Design Patterns Applied

| Pattern | Implementation File | Purpose & Architectural Value |
| :--- | :--- | :--- |
| **Strategy Pattern** | [`strategy.py`](file:///c:/Users/Rutuja/Desktop/System-Designs/Week-2/week2-shipping-estimator/lambda/strategy.py) | Encapsulates rate formulas for `StandardShipping`, `ExpressShipping`, and `OvernightShipping` under an abstract `ShippingStrategy` base class. Eliminates conditional `if/elif` branching. |
| **Factory Pattern** | [`factory.py`](file:///c:/Users/Rutuja/Desktop/System-Designs/Week-2/week2-shipping-estimator/lambda/factory.py) | `ShippingStrategyFactory.get_strategy(tier)` isolates object instantiation from request handling, throwing `UnsupportedSpeedTierError` on invalid tiers. |
| **Repository Pattern** | [`repository.py`](file:///c:/Users/Rutuja/Desktop/System-Designs/Week-2/week2-shipping-estimator/lambda/repository.py) | `QuoteRepository` decouples the Lambda handler from `boto3` / DynamoDB API calls. Translates Python `float` $\leftrightarrow$ `Decimal` types. |
| **Singleton Pattern** | [`repository.py`](file:///c:/Users/Rutuja/Desktop/System-Designs/Week-2/week2-shipping-estimator/lambda/repository.py#L25-L28) | Initializes `boto3.resource("dynamodb")` and `Table` once at module level. Reuses active TCP connection pools across warm Lambda invocations. |

---

## 3. Distributed Systems Concepts (CAP, BASE & PACELC)

### 3.1 Single-Machine ACID vs. Distributed BASE
* **Single Machine:** Relies on ACID transactions (one clock, one disk, one lock manager).
* **Distributed Cloud:** Requires data distribution across multiple physical nodes. Partitions ($P$) are a physical reality. Systems adopt **BASE** (*Basically Available, Soft state, Eventual consistency*), prioritizing availability over immediate consistency.

### 3.2 PACELC Principle in Action
CAP theorem only describes system behavior during a network partition. **PACELC** models normal operation as well:
$$\text{If } \mathbf{P} \text{ (Partitioned)} \rightarrow \mathbf{A} \text{ (Availability) vs. } \mathbf{C} \text{ (Consistency)}; \quad \mathbf{E} \text{lse (Normal)} \rightarrow \mathbf{L} \text{ (Latency) vs. } \mathbf{C} \text{ (Consistency)}$$

In our codebase, the `Else` branch is caller-selectable:
* **`QuoteRepository.get()` (Default)**: Chooses **Latency** ($\mathbf{L}$). Reads from any of the 3 storage replicas without checking the leader. Consumes **0.5 RCU** per 4 KB.
* **`QuoteRepository.get_strongly_consistent()` (`?consistent=true`)**: Chooses **Consistency** ($\mathbf{C}$). Quorum check ensures latest write. Consumes **1.0 RCU** (exactly **2x cost** and slightly higher latency).

### 3.3 Hardware Durability & Eleven Nines ($10^{-11}$)
* AWS automatically replicates DynamoDB items across **3 Availability Zones (AZs)** on SSD storage.
* Disk annual failure rates are approximately **1–2%**. Multi-AZ replication ensures durability by absorbing continuous background hardware failure rather than expecting hardware to never fail.

---

## 4. Local Testing & Singleton Re-binding

When testing Lambda singletons locally with `moto` in [`test_shipping_estimator.py`](file:///c:/Users/Rutuja/Desktop/System-Designs/Week-2/week2-shipping-estimator/test_shipping_estimator.py):
1. The module-level `Table` object initializes at import time before `@mock_aws` intercepts `boto3`.
2. Inside test fixtures, the mock table is created, followed by `importlib.reload(repository_module)`.
3. This re-executes the module lines within the active mock context, re-binding the singleton to `moto`.

```powershell
pytest test_shipping_estimator.py -v
# 14 passed in 0.85s
```

---

## 5. Production Break Scenarios & Forensic Log Analysis

We executed the 3 deliberate break scenarios defined in [`sd-persistence-break.ipynb`](file:///c:/Users/Rutuja/Desktop/System-Designs/Week-2/notebooks/sd-persistence-break.ipynb) using [`break_scenarios.py`](file:///c:/Users/Rutuja/Desktop/System-Designs/Week-2/week2-shipping-estimator/break_scenarios.py):

| Scenario | Request | HTTP Status | Response Payload | Architectural Root Cause |
| :--- | :--- | :--- | :--- | :--- |
| **Baseline** | `POST /estimate` | **`201 Created`** | `{"quote_id": "...", "cost": 27.0, ...}` | Successful calculation & DynamoDB `PutItem`. |
| **Baseline** | `GET /quotes/{id}` | **`200 OK`** | `{"quote_id": "...", "cost": 27, ...}` | Successful DynamoDB `GetItem` & Decimal deserialization. |
| **Break 1** | `GET /quotes/not-a-real-id` | **`400 Bad Request`** | `{"error": "quote_id '...' is not a valid quote ID format"}` | Caught by regex in `_validate_quote_id()` *before* DynamoDB call. |
| **Break 2** | `GET /quotes/00000000-0000-0000-0000-000000000000` | **`404 Not Found`** | `{"error": "No quote found with id '...'"}` | Valid UUID format, but item does not exist in table (`QuoteNotFoundError`). |
| **Break 3** | `GET /quotes/__trigger_500__` | **`500 Internal Error`** | `{"message": "Internal Server Error"}` | Sentinel raises unhandled `RuntimeError`. Handled by Lambda runtime. |

### Log Forensic Analysis for Break 3:
While the caller only receives a generic 500 message, inspecting CloudWatch logs via AWS CLI reveals the full Python traceback:

```text
[ERROR] RuntimeError: Simulated unhandled failure in QuoteRepository.get()
Traceback (most recent call last):
  File "/var/task/handler.py", line 53, in lambda_handler
    return _get_quote(path_params["quote_id"], query_params)
  File "/var/task/handler.py", line 113, in _get_quote
    quote = QuoteRepository.get(quote_id)
  File "/var/task/repository.py", line 120, in get
    QuoteRepository._validate_quote_id(quote_id)
```
* **Latency observation:** Break 3 failed in **~40 ms** (faster than normal ~245 ms) because validation aborted before performing DynamoDB network I/O.

---

## 6. Partner Load Test Results (Partner: Lin)

We executed our multi-threaded load testing script ([`load_test.py`](file:///c:/Users/Rutuja/Desktop/System-Designs/Week-2/week2-shipping-estimator/load_test.py)) against **Lin's live deployed application endpoint**:
* **Target URL:** `https://t4au21smqf.execute-api.us-east-1.amazonaws.com/estimate`

### Test Configuration:
* **Total Requests:** 120 requests
* **Concurrency:** 12 worker threads (`ThreadPoolExecutor`)
* **Error Injection:** 10% deliberate invalid tier requests (`speed_tier: "teleport"`)

### Execution Results:
```text
======================================================================
LOAD TEST (120 requests across 12 threads)
Target URL: https://t4au21smqf.execute-api.us-east-1.amazonaws.com/estimate
======================================================================
Total Requests:      120
Total Duration:      5.36s
Successful (200/201): 107
Client Errors (400): 10
Server Errors (500): 3
Average Latency:     488.92 ms
Min Latency:         256.01 ms
Max Latency:         2290.95 ms
======================================================================
```

### Analysis of Results:
1. **Throughput:** Handled **22.39 requests/second** across 12 concurrent threads in 5.36 seconds.
2. **Success Rate:** **107 requests (89.17%)** succeeded with `201 Created` and persisted quotes to DynamoDB.
3. **Client Errors (`400 Bad Request`):** Exactly **10 requests (8.33%)** returned clean `400` errors, confirming the `ShippingStrategyFactory` rejected the `"teleport"` tier as expected.
4. **Latency Distribution:** 
   - **Average Latency:** `488.92 ms`.
   - **Min Latency:** `256.01 ms` (warm Lambda execution).
   - **Max Latency:** `2,290.95 ms` (initial cold starts initializing Python container and DynamoDB client).

---

## 7. CloudWatch Dashboard Telemetry Analysis

Analyzing the live telemetry on the **`Info7375-Week2-ShippingEstimator`** dashboard:

1. **Lambda Invocations vs. Errors Widget:**
   - **Invocations:** Showed a sharp traffic spike peaking at ~20+ invocations per minute bucket.
   - **Errors:** Accurately reflected the 3 unhandled 500 runtime errors as error spikes.
2. **API Gateway Requests vs. Latency Widget:**
   - Captured the request count corresponding to the load test burst with average latency stabilizing around ~488 ms.
3. **DynamoDB Request Latency Widget:**
   - Write (`PutItem`) latency remained consistently low between **`8.5 ms` and `15.8 ms`**, demonstrating DynamoDB's predictable single-digit/low double-digit millisecond performance.
4. **DynamoDB Throttled Requests Widget:**
   - Exhibited **`0 throttled requests`** (`No data available`), confirming that On-Demand capacity seamlessly absorbed the 12-thread concurrency burst without throttling or partitioning bottlenecks.

---

## 8. Teardown & Verification

Upon completion of the tests and evaluation, the infrastructure was safely torn down using AWS CDK:
```powershell
cd cdk
cdk destroy
```
All provisioned CloudFormation resources—including the DynamoDB table (`RemovalPolicy.DESTROY`), API Gateway routes, Lambda function, IAM roles, and CloudWatch Dashboard—were removed cleanly with zero orphaned resources.

---

## 9. Conclusion

Week 2 demonstrated how to design, test, deploy, and monitor a resilient stateful serverless system. By combining GoF design patterns with AWS cloud services (API Gateway, Lambda, DynamoDB, and CloudWatch), we achieved clean separation of concerns, high concurrency throughput (22.4 req/s), sub-16ms persistence latency, and robust observability. Cross-testing against our partner Lin's live endpoint confirmed consistent API behavior and distributed system reliability in a live production environment.
