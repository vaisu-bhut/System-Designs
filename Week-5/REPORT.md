# INFO 7375: System Designs — Week 5 Lab Report
## Event-Driven Architecture: Fan-Out, Idempotency, and Failure Containment

**Author:** Rutuja  
**Course:** INFO 7375 — Advanced Systems Design  
**Date:** October 20, 2026  
**Stack Name:** `Week5EventDrivenStack`  
**AWS Region:** `us-east-1`  

---

## Executive Summary

This report documents the architectural design, local validation, cloud deployment, load testing, and failure injection analysis of a production-grade **Event-Driven Architecture (EDA)** built with AWS Serverless components. 

The architecture implements the **Fan-Out pattern** using **Amazon SNS** as a decoupled, asynchronous pub/sub topic feeding three dedicated **Amazon SQS** queues. Each queue connects to a specialized **AWS Lambda** consumer designed around distinct delivery guarantees, processing batch sizes, and data persistence sinks:
1. **`InventoryConsumer`**: Batch size 10, conditional DynamoDB atomic decrement, strict idempotency enforcement.
2. **`NotificationConsumer`**: Batch size 1, SES simulation, write-before-act idempotency pattern.
3. **`AnalyticsConsumer`**: Batch size 25, Kinesis Data Streams ingest, duplicate-tolerant best-effort processing.

We thoroughly validate this architecture through five distinct phases:
- **Phase 1: Local In-Memory Mocking (`moto`)**: Proving schema guards, Python float vs. DynamoDB `Decimal` type constraints, idempotency guards, and partial batch failures (`ReportBatchItemFailures=True`).
- **Phase 2: AWS Deployment & Verification**: Deploying infrastructure via AWS CDK, seeding inventory, validating end-to-end asynchronous order placement (**Workflow A**), and proving SNS subscription filter policies (**Workflow B**).
- **Phase 3: Artillery Load Testing**: Driving 20,250 requests at a sustained ~50 arrivals/sec (500 orders/min), demonstrating p99 latency < 180ms with 0 virtual user dropouts.
- **Phase 4: Break Scenarios**: Injecting poison pills (Scenario A), mid-processing consumer crashes (Scenario B), consumer processing lag (Scenario C), and non-FIFO out-of-order delivery (Scenario D).
- **Phase 5: Architectural Defenses**: Answering all core theoretical and interview questions posed by the syllabus.

---

## 1. System Architecture & Consumer Comparison

### 1.1 Architecture Topology

```
                  POST /orders
                       │
                       ▼
               ┌───────────────┐
               │  API Gateway  │
               └───────┬───────┘
                       │
                       ▼
          ┌─────────────────────────┐
          │   OrderProducer Lambda  │ ──► DynamoDB (week5-orders)
          └────────────┬────────────┘
                       │
                       ▼ SNS Topic: week5-order-events
          ┌─────────────────────────────────────────┐
          │  SNS Subscription Filter Policy:        │
          │  ["OrderPlaced", "OrderStatusUpdate"]   │
          └─────┬───────────────────┬───────────────┴───────────────┐
                │                   │                               │
                ▼                   ▼                               ▼
       ┌─────────────────┐ ┌─────────────────┐             ┌─────────────────┐
       │ inventory-queue │ │notification-que │             │ analytics-queue │ (Unfiltered)
       └────────┬────────┘ └────────┬────────┘             └────────┬────────┘
                │                   │                               │
                ▼                   ▼                               ▼
       ┌─────────────────┐ ┌─────────────────┐             ┌─────────────────┐
       │InventoryConsumer│ │NotificationCons.│             │AnalyticsConsumer│
       │   (Batch: 10)   │ │   (Batch: 1)    │             │   (Batch: 25)   │
       └────────┬────────┘ └────────┬────────┘             └────────┬────────┘
                │                   │                               │
                ▼                   ▼                               ▼
       DynamoDB (inventory) DynamoDB (notifications)       Amazon Kinesis Stream
        + processed table       + SES Stub                 (week5-analytics)
```

Each SQS queue is paired with an independent **Dead Letter Queue (DLQ)** configured with a maximum receive count of 3 (`max_receive_count=3`) and a visibility timeout of 180 seconds ($6 \times \text{Lambda timeout of 29s}$).

### 1.2 The Three Consumers: Architectural Trade-Off Matrix

| Dimension | InventoryConsumer | NotificationConsumer | AnalyticsConsumer |
| :--- | :--- | :--- | :--- |
| **Batch Size** | **10** (balances throughput & lock contention) | **1** (minimizes duplicate notification risk) | **25** (maximizes Kinesis `PutRecords` batching) |
| **Idempotency Strategy** | **Required** (check processed table $\rightarrow$ atomic decrement $\rightarrow$ write processed) | **Required** (write-before-act: write processed record *before* sending email) | **Not Required** (duplicates are statistically negligible rounding errors) |
| **Failure if Duplicated** | **Catastrophic**: Double decrement leading to overselling & negative stock | **User Annoyance**: Customer receives duplicate emails | **Benign**: Metric counter slightly inflated by 1 |
| **DLQ Alarm Threshold** | **`0` (Critical Severity)** | **`0` (Critical Severity)** | **`10` (Best Effort / Warn)** |
| **Downstream Sink** | DynamoDB (`week5-inventory`, `week5-inventory-processed`) | DynamoDB (`week5-sent-notifications`) + SES | Amazon Kinesis Data Stream (`week5-analytics`) |

---

## 2. Phase 1: Local Mock Walkthrough (`sd-week5-producer-demo.ipynb`)

Before cloud deployment, the application logic was validated locally using `moto` to intercept AWS API calls in memory. This eliminated cloud latency and isolated code-level defects.

### 2.1 Validation Schema Guard
The producer implements `validate_order()` prior to touching DynamoDB or SNS. Malformed requests (missing `user_id`, empty `items` array) are rejected immediately with HTTP 400.

![Validation Schema Guard](file:///c:/Users/Rutuja/Desktop/System-Designs/Week-5/SS/Screenshot%202026-10-20%20224831.png)
*Figure 2.1: `validate_order()` catching schema violations before AWS resource interaction.*

### 2.2 The DynamoDB Float Bug vs. Decimal Fix
In standard Python, JSON numbers parse as native `float` (e.g. `49.99`). DynamoDB's `boto3` resource layer strictly rejects raw floating-point numbers with `TypeError: Float types are not supported. Use Decimal types instead.` to prevent binary floating-point rounding inaccuracies in financial ledgers.

The fix parses monetary amounts through `_to_dynamodb_safe()`, ensuring numbers convert to Python `Decimal`.

![Happy Path & Decimal Fix](file:///c:/Users/Rutuja/Desktop/System-Designs/Week-5/SS/Screenshot%202026-10-20%20224932.png)
*Figure 2.2: The happy path converting `total` to `<class 'decimal.Decimal'>` and returning HTTP 201.*

### 2.3 Producer Idempotency Guard
To defend against network retries creating duplicate orders, `OrderProducer` writes to DynamoDB with a condition expression: `attribute_not_exists(order_id)`. When an identical `order_id` is submitted a second time, the conditional write fails, logging `duplicate_order_id` and returning `409 Conflict`.

![Producer Idempotency](file:///c:/Users/Rutuja/Desktop/System-Designs/Week-5/SS/Screenshot%202026-10-20%20225026.png)
*Figure 2.3: Second invocation with identical `order_id` returning HTTP 409 Conflict.*

### 2.4 Partial Batch Failure Handling (`ReportBatchItemFailures=True`)
When processing batches in Lambda, a single unhandled exception in a traditional setup forces SQS to retry the **entire** batch, causing successfully processed messages to be duplicated. 

By configuring `report_batch_item_failures=True`, our Lambda handler catches individual item exceptions in a try/except loop and returns `{"batchItemFailures": [{"itemIdentifier": message_id}]}`. SQS only retries the failed message ID (`bad-1`), while the valid order (`good-1`) commits its stock decrement and is deleted from the queue.

![Partial Batch Failure](file:///c:/Users/Rutuja/Desktop/System-Designs/Week-5/SS/Screenshot%202026-10-20%20225151.png)
*Figure 2.4: Mixed batch evaluation returning only `bad-1` in `batchItemFailures` while `good-1` succeeds.*

---

## 3. Phase 2: AWS Deployment & Baseline Verification

### 3.1 CDK Deployment
The infrastructure was synthesized and deployed using AWS CDK:
```powershell
cd Week-5/cdk
cdk deploy --require-approval never
```

![AWS CDK Deployment Output](file:///c:/Users/Rutuja/Desktop/System-Designs/Week-5/SS/AWSdeploy.png)
*Figure 3.1: Successful CloudFormation deployment of `Week5EventDrivenStack`.*

### 3.2 Inventory Seeding
The inventory table was seeded with 50 products using `seed_inventory.py`.

![DynamoDB Inventory Seeding Part A](file:///c:/Users/Rutuja/Desktop/System-Designs/Week-5/SS/seedAWSA.png)
*Figure 3.2a: Seeding 50 products into `week5-inventory`.*

![DynamoDB Inventory Seeding Part B](file:///c:/Users/Rutuja/Desktop/System-Designs/Week-5/SS/seedAWSB.png)
*Figure 3.2b: Seed completion confirmation with sample product UUIDs.*

### 3.3 Workflow A: End-to-End Order Placement (Happy Path)
A live order was dispatched to API Gateway:
```powershell
Invoke-RestMethod -Uri "https://v8rm1w2kil.execute-api.us-east-1.amazonaws.com/prod/orders" `
  -Method POST -Headers @{"Content-Type"="application/json"} `
  -Body '{"user_id":"user-rutuja-001","items":[{"product_id":"prod-widget-1","quantity":1}],"total":49.99}'
```

![Workflow A HTTP 201 Response](file:///c:/Users/Rutuja/Desktop/System-Designs/Week-5/SS/WFA.png)
*Figure 3.3: API Gateway returning HTTP 201 Created with status `pending` in 184ms.*

#### CloudWatch Logs Verification:
The order propagated through SNS fan-out into `inventory-queue` and `notification-queue`:

![Workflow A CloudWatch Logs](file:///c:/Users/Rutuja/Desktop/System-Designs/Week-5/SS/Screenshot%202026-10-20%20211929.png)
*Figure 3.4: CloudWatch logs confirming execution of `inventory_consumer` and `notification_consumer`.*

#### DLQ Verification:
Both critical Dead Letter Queues were verified to ensure zero messages failed:
```powershell
aws sqs get-queue-attributes --queue-url $INVENTORY_DLQ --attribute-names ApproximateNumberOfMessages
aws sqs get-queue-attributes --queue-url $NOTIFICATION_DLQ --attribute-names ApproximateNumberOfMessages
```

![Workflow A DLQ Count Zero](file:///c:/Users/Rutuja/Desktop/System-Designs/Week-5/SS/Screenshot%202026-10-20%20212007.png)
*Figure 3.5: Both Dead Letter Queues confirm `ApproximateNumberOfMessages: '0'`.*

> **Analysis & Evidence**: What does Workflow A prove about the end-to-end workflow?
> Workflow A demonstrates complete asynchronous decoupling. The client is released with an immediate `201 Created` confirmation as soon as `OrderProducer` writes to DynamoDB and publishes to SNS (~150ms). SNS asynchronously fans out the message to three independent SQS queues. Each consumer executes independently with its own concurrency and batch size, writes to its respective downstream sink, and leaves both Dead Letter Queues at zero (`0`), proving zero uncaught exceptions in the happy path.

---

### 3.4 Workflow B: Synthetic `StockOut` & Cross-Talk Filter Verification
In a naive fan-out architecture where multiple consumers publish back to the same topic, messages can loop back into consumers that cannot process them. When inventory runs out, `InventoryConsumer` publishes a `StockOut` event. 

Because `StockOut` events do not possess an `items` field, an unfiltered queue will cause `InventoryConsumer` to crash with a `KeyError: 'items'`, retry 3 times, and land in `inventory-dlq`.

To fix this, an **SNS Subscription Filter Policy** was configured in `cdk/stack.py`:
```python
synchronous_event_filter = sns.SubscriptionFilter.string_filter(
    allowlist=["OrderPlaced", "OrderStatusUpdate"]
)
order_topic.add_subscription(sns_subs.SqsSubscription(
    inventory_queue,
    filter_policy={"event_type": synchronous_event_filter},
))
order_topic.add_subscription(sns_subs.SqsSubscription(
    notification_queue,
    filter_policy={"event_type": synchronous_event_filter},
))
order_topic.add_subscription(sns_subs.SqsSubscription(analytics_queue)) # Unfiltered
```

To prove the filter policy live on AWS, a synthetic `StockOut` message was published directly to the SNS topic:
```powershell
aws sns publish --topic-arn $TOPIC_ARN --subject "StockOut" `
  --message '{"event_type":"StockOut","order_id":"workflow-b-test","product_ids":["prod-widget-1"],"occurred_at":"2026-01-01T00:00:00Z"}' `
  --message-attributes '{"event_type":{"DataType":"String","StringValue":"StockOut"}}'
```

![Workflow B Synthetic StockOut Publish](file:///c:/Users/Rutuja/Desktop/System-Designs/Week-5/SS/Screenshot%202026-10-20%20212120.png)
*Figure 3.6: Publishing synthetic StockOut directly to SNS with MessageAttributes.*

#### Downstream Verification:
1. **Analytics Consumer**: Received and processed the `StockOut` event because analytics requires complete domain visibility.

![Workflow B Analytics Consumer Log](file:///c:/Users/Rutuja/Desktop/System-Designs/Week-5/SS/Screenshot%202026-10-20%20212249.png)
*Figure 3.7: `analytics_consumer` log confirming `analytics_batch_written` for the StockOut event.*

2. **Inventory & Notification DLQs**: Both queues completely excluded the message, and their DLQs remained at **0**:

![Workflow B DLQs Stay Zero](file:///c:/Users/Rutuja/Desktop/System-Designs/Week-5/SS/Screenshot%202026-10-20%20212331.png)
*Figure 3.8: DLQ check confirming both queues remained at `0`, proving the filter policy successfully dropped the event.*

> **Analysis & Evidence**: What would have happened before the fix, and why was `analytics_queue` expected to receive this message while the other two weren't?
> Before the fix, publishing `StockOut` to the shared SNS topic caused cross-talk pollution: the event fanned out into `inventory-queue` where `InventoryConsumer` crashed with `KeyError: 'items'`, failed all 3 retries, and landed in `inventory-dlq`. In `NotificationConsumer`, it caused a race condition by writing an early idempotency record that caused real customer confirmation emails to be dropped. 
> `analytics_queue` was intentionally left unfiltered because data warehousing, stream analytics, and supply-chain dashboards must ingest all domain events (`StockOut`, `OrderPlaced`, `OrderStatusUpdate`) to compute cancellation rates and inventory replenishment signals.

---

## 4. Phase 3: Baseline Artillery Load Testing

A multi-phase load test was executed against the API Gateway `/orders` endpoint using Artillery (`load-test/load-test.yml`):
- **Phase 1 (Baseline)**: 60s @ 5 arrivals/sec
- **Phase 2 (Ramp)**: 120s ramping from 5 to 50 arrivals/sec
- **Phase 3 (Peak)**: 300s @ sustained 50 arrivals/sec (~500 orders/min)
- **Phase 4 (Cool Down)**: 60s ramping down to 5 arrivals/sec

```powershell
artillery run load-test.yml --output results.json
```

![Artillery Load Test Execution](file:///c:/Users/Rutuja/Desktop/System-Designs/Week-5/SS/LoadA.png)
*Figure 4.1: Artillery load test execution passing through Ramp and Peak phases.*

![Artillery Peak Phase Metrics](file:///c:/Users/Rutuja/Desktop/System-Designs/Week-5/SS/LoadB.png)
*Figure 4.2: Sustained 50 arrivals/second with consistent sub-100ms response times.*

### 4.1 Load Test Summary Report
The load test finished with 100% success against our target SLA:

![Artillery Summary Report](file:///c:/Users/Rutuja/Desktop/System-Designs/Week-5/SS/Screenshot%202026-10-20%20215122.png)
*Figure 4.3: Artillery final summary report confirming 20,250 requests and 0 failed virtual users.*

| Metric | Measured Value | SLA Target | Compliance |
| :--- | :--- | :--- | :--- |
| **Total Requests** | **20,250** | 20,000+ | ✅ Exceeded |
| **Orders Placed (201 Created)** | **17,449** | N/A | ✅ Healthy |
| **Health Checks (200 OK)** | **994** | N/A | ✅ 100% Available |
| **Virtual Users Failed** | **0 (0.00%)** | < 1.0% | ✅ 0% Dropped |
| **Mean Response Time** | **79.9 ms** | < 200 ms | ✅ Optimal |
| **Median Response Time** | **77.5 ms** | < 150 ms | ✅ Optimal |
| **p95 Latency** | **115.6 ms** | < 300 ms | ✅ Optimal |
| **p99 Latency** | **179.5 ms** | < 500 ms | ✅ Excellent (<200ms) |

---

## 5. Phase 4: Break Phase Failure Scenarios

### 5.1 Break Scenario A: Poison Pill Absorbed & Blast Radius Containment
**Objective**: Prove that an unparseable message injected directly into SNS exhausts retries into the DLQ without blocking subsequent valid traffic.

1. **Injection**: `break_scenarios.py poison_pill` published a payload with `order_id: null` and string types where integers were expected.
2. **Blast Radius Test**: Immediately sent 5 valid orders: `break_scenarios.py send_orders 5`. All 5 succeeded with HTTP 201 immediately.
3. **DLQ Alarms**: After 3 retries, the message landed in the DLQ.

![Break Scenario A Full Execution](file:///c:/Users/Rutuja/Desktop/System-Designs/Week-5/SS/breakA.png)
*Figure 5.1: Break Scenario A: Poison pill injection, 5/5 valid orders succeeding (blast radius contained), DLQ depth triggering ACTION REQUIRED, and `inspect_dlq` examining the poisoned payload.*

> **Key Architectural Takeaway**: Standard point-to-point synchronous architectures suffer head-of-line blocking when a poison pill crashes a server thread. In an event-driven SQS/Lambda architecture, `maxReceiveCount=3` ensures that bad messages automatically divert to the DLQ after retries, maintaining uninterrupted processing for concurrent transactions.

---

### 5.2 Break Scenario B: Mid-Processing Crash & SQS Redelivery
**Objective**: Test consumer behavior when interrupted mid-execution.

In `inventory_consumer/handler.py`, a simulated crash was added:
```python
if message.get("_simulate_crash"):
    logger.error("simulated_mid_processing_crash", extra={"order_id": order_id})
    raise RuntimeError("Simulated mid-processing crash")
```
Deployed via `cdk deploy --hotswap`, an order was dispatched with `_simulate_crash: true`.

![Break Scenario B Execution Log](file:///c:/Users/Rutuja/Desktop/System-Designs/Week-5/SS/BreakB.png)
*Figure 5.2: Terminal showing asynchronous order acceptance and CloudWatch log logging `record_processing_failed`.*

> **Critical Design Analysis**: Do we check/write the idempotency record *before* or *after* the stock decrement?
> - In `InventoryConsumer`, we check idempotency first, execute the conditional stock decrement, and write the idempotency record **after**. If we wrote the idempotency record *before* the decrement, a mid-processing crash between the two steps would cause SQS retries to see "already processed," skip the decrement, and silently fail to reserve stock. 
> - In `NotificationConsumer`, the opposite pattern (**write-before-act**) is deliberately chosen: it writes the idempotency record *before* invoking SES. This is because sending a duplicate email to a customer is considered far worse than dropping an email during a rare crash.

---

### 5.3 Break Scenario C: Consumer Lag & Dashboard Backlog
**Objective**: Deliberately degrade the consumer to observe queue backlog metrics.

An artificial delay was placed at the top of `_process_record()`:
```python
delay = int(message.get("_artificial_delay_seconds", 0))
if delay > 0:
    time.sleep(delay)
```
Deployed via `--hotswap`, a burst of 15 orders was dispatched with `_artificial_delay_seconds: 5`.

![Break Scenario C CloudWatch Dashboard](file:///c:/Users/Rutuja/Desktop/System-Designs/Week-5/SS/BreakC.png)
*Figure 5.3: CloudWatch Dashboard during Scenario C: Lambda invocations spiking to 14, while visible queue depth remains flat.*

> **Dashboard Analysis**: Why didn't Queue depths (visible messages) light up as expected?
> Standard CloudWatch metrics for SQS (`ApproximateNumberOfMessagesVisible`) aggregate on a 1-minute interval. Lambda event source mapping polls SQS using high-frequency long polling (`ReceiveMessage`). When messages enter the queue, Lambda workers pull them immediately, instantly converting them from *visible* to *not visible* (in-flight). 
> Therefore, visible queue depth remains near zero. The true leading indicator of consumer degradation under high concurrency is **`ApproximateAgeOfOldestMessage`** and **Lambda Duration p99**, rather than visible message count.

---

### 5.4 Break Scenario D: Message Ordering (Standard SQS Non-FIFO)
**Objective**: Prove that standard SQS queues make no FIFO ordering guarantees.

`break_scenarios.py ordering_test` dispatched 6 sequential status updates for a single `order_id`:
`[0] created` $\rightarrow$ `[1] payment_confirmed` $\rightarrow$ `[2] warehouse_picked` $\rightarrow$ `[3] shipped` $\rightarrow$ `[4] out_for_delivery` $\rightarrow$ `[5] delivered`.

![Break Scenario D Out of Order Processing](file:///c:/Users/Rutuja/Desktop/System-Designs/Week-5/SS/BreakD.png)
*Figure 5.4: CloudWatch logs showing `ordering_test_received` handled concurrently across separate Lambda execution environments.*

> **Key Takeaway**: Standard SQS offers high throughput and at-least-once delivery, but messages can be delivered out of order due to concurrent poller threads and distributed storage partitions. Systems requiring strict sequential ordering must adopt SQS FIFO queues with `MessageGroupId`, or embed sequence numbers within the payload and handle reordering in application state.

---

### 5.5 Break Scenario E: Silent DLQ Expiry (Architectural Analysis)

In SQS, messages residing in a Dead Letter Queue are subject to a retention period (default: 14 days; minimum: 60 seconds). Once that period expires, SQS **silently and permanently deletes** the message.

#### Why this is the most dangerous failure mode:
1. **Destruction of Evidence**: Scenarios A–D leave persistent evidence (logs, DB entries, visible DLQ depth). Scenario E destroys the evidence entirely with no errors, no exceptions, and no CloudWatch alarms.
2. **False Sense of Health**: Once the message elapses, the DLQ depth metric drops back down to `0`. A monitoring system watching only `ApproximateNumberOfMessages > 0` returns to "green", masking data loss.
3. **The Architectural Fix**: Production event-driven systems must configure CloudWatch alarms on **`ApproximateAgeOfOldestMessage`** on the DLQ itself, setting the alarm threshold safely below the retention window (e.g., alarm at 7 days on a 14-day retention).

---

## 6. Comprehensive Question & Defense Answers

### Q1: What is SNS for vs. What absorbs a spike?
- **What SNS is for**: Decoupling and Fan-Out. SNS is a stateless pub/sub message router. It delivers immediately to all subscribed endpoints and provides attribute filtering. SNS has no storage buffers and cannot absorb traffic spikes.
- **What absorbs a spike**:
  - **API Gateway**: Provides ingress rate limiting and throttling (returning HTTP 429).
  - **OrderProducer Lambda**: Horizontally scales concurrent executions to accept incoming POST requests.
  - **SQS Queues**: **The true architectural shock absorber.** SQS buffers spikes indefinitely (up to 14 days), allowing downstream consumers to pull messages at their own controlled speed without exhausting database connection pools.

### Q2: Why does the same OrderPlaced event get handled in three different ways?
Different consumers have fundamentally different business correctness requirements:
- **InventoryConsumer** handles atomic financial/physical assets: overselling cannot be tolerated, requiring conditional atomic DynamoDB updates and batching to 10 for throughput.
- **NotificationConsumer** communicates externally: duplicate emails annoy customers, so batch size is 1 and idempotency is written *before* external network transmission.
- **AnalyticsConsumer** feeds big-data warehousing: occasional duplicate counts are negligible rounding errors in aggregate trends, so it optimizes for maximal throughput with batch size 25 directly into Kinesis.

---

## 7. Cloud Teardown Verification

Following the completion of all tests and evidence capture, the cloud resources were destroyed to eliminate lingering billing:
```powershell
cd Week-5/cdk
cdk destroy --force
```

![AWS CDK Destroy Output](file:///c:/Users/Rutuja/Desktop/System-Designs/Week-5/SS/Screenshot%202026-10-20%20223901.png)
*Figure 7.1: Clean CloudFormation destruction confirmation of `Week5EventDrivenStack`.*

---

## Conclusion
Week 5 demonstrated the power and nuances of modern serverless Event-Driven Architectures. By pairing Amazon SNS for pub/sub fan-out with Amazon SQS for asynchronous buffering and AWS Lambda for auto-scaling consumers, the system achieved sub-180ms p99 ingress latency while isolating downstream failures. 

Through local in-memory mocking and rigorous AWS failure injection, we proved that robust real-world event architectures require careful attention to **idempotency ordering**, **subscription filter policies**, and **partial batch failure handling (`ReportBatchItemFailures`)** to ensure data integrity under extreme conditions.
