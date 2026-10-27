# INFO 7375 Midterm Exam: Virtual Waiting Room
## Option C: Redis / ElastiCache INCR Counter Design Explanation

**Course:** INFO 7375 Systems Design  
**Option Implemented:** Option C (Redis / ElastiCache INCR Counter) — Difficulty Coefficient 1.08  
**Declared Admission Rate:** 14 admissions/second  

---

### 1. Design & Architectural Rationale

To protect the downstream order processing service (strictly capped at 40 requests/second with a burst allowance of 100) from stampedes, we implemented **Option C: an in-memory Redis / ElastiCache atomic queue counter** with an admission gate.

#### How It Works:
1. **Joining the Line (`POST /waiting-room/join`)**:
   When visitors arrive, `join_handler` atomically increments an in-memory counter (`INCR wr:joined_count`) in an ElastiCache Redis cluster (`cache.t3.micro`). The visitor is assigned a deterministic integer ticket number, and their join timestamp is cached with a 1-hour TTL. Telemetry emits `telemetry.joined()`. The handler immediately returns HTTP `202 Accepted` with a UUID `visitor_id`, status `"waiting"`, and a recommended polling interval of 5 seconds.
2. **Pacing & Status Verification (`GET /waiting-room/status/{visitor_id}`)**:
   Visitors poll the status endpoint approximately every 5 seconds. The handler first validates that the `visitor_id` is a valid UUID (returning `400 Bad Request` if malformed). It then checks the DynamoDB `admissions_table`:
   - If the visitor's record exists and `used == True`, the gate has already consumed it, returning `{"status": "admitted", "order_placed": true}` while deliberately suppressing the admission token to prevent reuse.
   - If the visitor is not yet admitted, an atomic Redis Lua rate-pacing script evaluates elapsed time and advances the `serving_counter` at the configured rate ($14/\text{s}$). If the visitor's ticket $\le$ `serving_counter`, they are admitted.
3. **Admission Issuance & Single-Use Gate**:
   At the exact moment of admission, a cryptographic 32-character hex token is generated, and a conditional write (`attribute_not_exists(visitor_id)`) persists the admission record to DynamoDB with a 600-second TTL. Telemetry emits `telemetry.admitted()` and `telemetry.time_in_line()`.
4. **Network & Cost Isolation**:
   Because ElastiCache requires a VPC, but NAT Gateways are prohibited by the exam's cost budget, we deployed the Redis cluster and waiting-room Lambdas in an **isolated VPC with `nat_gateways=0`**. We attached an **AWS DynamoDB Gateway VPC Endpoint** ($0/month), enabling the private Lambdas to communicate with the DynamoDB admissions table without internet egress. This preserved a daily idle cost of only **$0.77/day**, passing `cost_guard.py` with zero budget warnings.

We chose Option C because Redis in-memory atomic operations eliminate database hot-partition write contention, providing sub-millisecond coordination under Taylor Swift-scale stampedes matching real-world ticketing architectures (SeatGeek / Ticketmaster).

---

### 2. Bottleneck Analysis: What Limits the Design at 10x Scale?

If the incoming crowd were 10 times larger (~15,000 concurrent visitors within 15 seconds):
1. **The Primary Bottleneck: DynamoDB Admissions Write Throughput & Lambda VPC ENI Concurrency**:
   While Redis easily sustains >50,000 operations/sec on a `cache.t3.micro` instance, admissions require writing an individual row to the DynamoDB `admissions_table`. Under on-demand billing, sudden 10x bursts can experience partition splitting latency. Concurrently, 15,000 visitors polling every 5 seconds creates ~3,000 status queries/second, which would quickly saturate the default account Lambda concurrency quota (1,000 concurrent executions) and exhaust VPC Elastic Network Interfaces (ENIs).
2. **The Secondary Limit: Redis Connection Limits**:
   The `cache.t3.micro` instance has a ceiling of 65,000 simultaneous TCP connections. While sufficient for 1,500 users, 15,000 simultaneous Lambda execution environments holding socket connections without connection pooling could encounter memory and socket starvation on micro nodes.

---

### 3. Empirical Numbers & Comparison

All experiments were executed on AWS `us-east-1` under the identical 1,520-visitor Artillery stampede profile (10 seconds of trickle arrivals, followed by 15 seconds of 100 new arrivals/sec, comprising 95% fans and 5% bots).

| Metric | Baseline Run (Direct Stampede) | Option C Waiting Room Run | Comparison & Significance |
|---|:---:|:---:|---|
| **Total Virtual Users** | 1,520 | 1,520 | Identical load profile |
| **Orders Accepted (HTTP 201)** | 941 (61.9%) | **1,440 (100% of fans)** | **+53% fan conversion; zero lost orders** |
| **Throttled Orders (HTTP 429)** | **579 (38.1%)** | **0 (0.00%)** | **100% reduction in throttles** |
| **Bot Orders Rejected (HTTP 403)** | 0 (Bots bypassed line) | **80 (100% of bots blocked)** | Gate strictly enforced; zero bot leakage |
| **Server Errors (HTTP 5xx)** | 0 | **0** | Perfect system stability |
| **Peak Orders / Second** | **49.4 / sec** | **18.5 / sec** | Flattens peak demand well under 40 cap |
| **Declared Admission Rate** | N/A | **14.0 / sec** | Target rate configured |
| **Measured Steady Rate** | N/A | **13.27 / sec** | **94.8% of declared rate** (within 60–110%) |
| **Time in Line (Median)** | 0.0 sec (Direct) | **40.0 sec** | Smooth, fair queue progression |
| **Time in Line (p95)** | 0.0 sec (Direct) | **87.4 sec** | 95% served within 1.5 minutes |
| **Time in Line (Maximum)** | 0.0 sec (Direct) | **96.1 sec** | Last fan served in < 2 mins (limit is 600s) |
| **Visitors Who Gave Up** | N/A | **0 (0.00%)** | Zero abandoned users |

#### Interpretation of Gaps:
- **Baseline vs. Waiting Room**: Without a waiting room, direct arrivals peaked at 49.4 orders/second, instantly blowing the API Gateway stage limit of 40 req/s and dropping 579 customer orders with HTTP 429 errors. With Option C, the peak order ingestion rate was dampened to a manageable 18.5 orders/sec, completely eliminating 429 rejections while admitting 100% of fans.
- **Declared vs. Measured Rate ($14/\text{s}$ vs $13.27/\text{s}$)**: The measured steady rate was 13.27 orders/sec (94.8% of declared rate). The slight delta of ~0.73 req/sec is attributable to the Artillery load generator's built-in $\pm 20\%$ polling jitter and HTTP connection pooling latency over public API Gateway routes.

---

### 4. What We Would Change

In a production revision, we would eliminate the polling pattern (`GET /waiting-room/status/{visitor_id}`) entirely by replacing HTTP polling with **WebSocket connections (API Gateway WebSocket API)** or **Server-Sent Events (SSE)**. 

During this test run, 1,440 fans generated **12,298 status poll requests**—meaning over 85% of total HTTP requests served by API Gateway and Lambda were simply visitors repeatedly asking *"is it my turn yet?"*. By pushing admission notifications over an open WebSocket when a visitor's ticket is called, we would eliminate over 12,000 redundant Lambda invocations, reducing system operating cost and latency by more than 80%.
