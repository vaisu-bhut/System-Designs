# INFO 7375 System Design: Viva Prep Guide (Weeks 1–5)

Prepared from every notebook, code file, CDK stack, load-test output, break-scenario script and submitted PDF report in `System-Designs/Week-1` … `Week-5`, `W5L2`, `W5L3`.

**How to use this guide**
- **Part I (this part)** is the condensed version. Read it first; it is what you need in your head walking into the room.
- **Part II** has the deep dives, one chapter per week. Each covers the notebook concepts, architecture, a file-by-file code walkthrough with line numbers, the homework questions, every number in your report, and 50–60 model Q&As.
- Markers used in Part II: **[GOTCHA]** = something the TA may probe; **[INFERRED]** / **HYPOTHESIS** = analysis from the code, not something your report states. If you say an inferred point aloud, frame it as "my reading of the code is…".

---

## Contents

**Part I: Master summary**
1. Viva strategy (how to answer when you're probed)
2. The 5-week story on one page
3. 30-second pitch for each week
4. Design-pattern master map (pattern → where it is in your code)
5. Cross-cutting concepts you must be able to explain
6. AWS services cheat sheet
7. Numbers to memorize
8. Landmines: weak spots in each report, and how to answer honestly
9. Cross-week synthesis questions with model answers
10. Rapid-fire drill (one-line answers)

**Part II: Deep dives**
- Week 1: Strategy + Factory, serverless shipping estimator
- Week 2: Persistence, Singleton, Mediator, Repository, CAP/PACELC
- Week 3: Monolith on AWS (EC2 + ALB + RDS + CodeDeploy), break scenarios A–D
- Week 4: Microservices (ECS Fargate, internal ALB), break scenarios A–D
- Week 5: Event-driven architecture (SNS → SQS → Lambda), Observer + Command, break scenarios A–E

---

# PART I: MASTER SUMMARY

## 1. Viva strategy

The course runs **Build → Break → Defend**. The viva is the "Defend" step. The TA has your report open and is checking two things: do you **understand** what you built, and can you **defend the numbers**?

1. **Lead with the mechanism, then the evidence.** "X happened because Y. You can see it in Figure N, where …"
2. **Own the weak spots before the TA finds them.** Part I §8 lists them. Saying "I noticed afterwards that the raw JSON shows most failures were EADDRINUSE on my laptop, not pool timeouts" earns more credit than defending a wrong claim.
3. **When you don't know, say how you would find out.** "I didn't verify that. I'd check the `Throttles` metric and `aws lambda get-account-settings`." This is the course philosophy: "logs are where the truth lives."
4. **Quote the submitted PDF numbers**, not the draft `.md` files. In Weeks 2, 3 and 5 the draft markdown reports have different, and sometimes wrong, numbers (see §8).
5. **Use the course vocabulary:** seam, blast radius, vantage point, fail fast, act-before-write / write-before-act, at-least-once delivery, idempotency, PACELC, head-of-line blocking, fan-out, DLQ depth as the primary instrument.
6. **Every week starts with the same question:** "Which GoF patterns appear, and where?" Have each week's answer ready (§4).

---

## 2. The 5-week story on one page

The course takes one e-commerce/shipping domain and keeps changing the architecture, so you can see what each step buys and what it costs.

| | Week 1 | Week 2 | Week 3 | Week 4 | Week 5 |
|---|---|---|---|---|---|
| **Theme** | First cloud deploy; behavioural + creational patterns | State / persistence | Monolith | Microservices | Event-driven |
| **App** | `POST /estimate` shipping cost | + `GET /quotes/{id}` (save and recall quotes) | FastAPI shop: products, orders, users | Monolith split into Order / Payment / Shipping | `POST /orders` → event → 3 consumers |
| **Patterns** | Strategy, Factory (registry), OCP | + Repository, Singleton (module-level), Mediator (handler as controller) | Strategy (payment, shipping), registry Factory, Repository/session factory, cache-aside, DI (`Depends`) | Strategy seams become service boundaries; sidecar (X-Ray); health aggregation; `make_service()` factory helper | Observer (SNS), Command (SQS messages), EIP patterns, Idempotent Receiver |
| **Compute** | Lambda (py3.10, 128 MB) | Lambda | EC2 t3.medium, uvicorn 2 workers | ECS Fargate (Order 0.5 vCPU, others 0.25) | 4 Lambdas (py3.12) |
| **Front door** | API GW HTTP API | API GW HTTP API | ALB | Public ALB (no API GW, despite the docs) + internal ALB | API GW REST API (500 rps / 1000 burst) |
| **Data** | none | DynamoDB `QuotesTable` | RDS PostgreSQL 15 (t3.micro), private isolated subnets | Same RDS, **shared DB** (deliberate stepping stone) | 4 DynamoDB tables + Kinesis (1 shard) |
| **Resources** | 10 | 14 | 49 | 85 | 65 |
| **Key failure lesson** | 400 vs 500; client vs server vantage points | 400 / 404 / 500; logs hold the truth; strong reads cost 2× | Shared pool / cache / process = shared fate | Function call → network call: timeouts, cascading failure, blast radius | Failures become **silent** (201 returned, message lands in DLQ) |
| **Coupling** | n/a | n/a | In-process | Space-decoupled, time-coupled (sync HTTP) | Space- and time-decoupled |

**The narrative in one paragraph.** Week 1 put Strategy + Factory in a stateless Lambda and taught that patterns make change cheap (OCP). Week 2 added state, and with it distributed-data theory: CAP, PACELC, and DynamoDB strong vs eventual reads. Week 3 built a "realistic" monolith and broke it, showing that everything in one process shares fate: connection pool, in-process cache, threadpool. Week 4 cut the monolith along its Strategy seams into microservices. "We replaced function calls with network calls": that buys blast-radius isolation and costs latency, timeouts and partial failures. Week 5 replaced synchronous calls with events (SNS fan-out → SQS → Lambda). The client gets a fast 201, but processing is deferred, delivery is at-least-once (so you need idempotency), and failures are silent unless you watch DLQ depth.

---

## 3. 30-second pitch for each week

**Week 1.** "I built a serverless shipping estimator: API Gateway HTTP API → Lambda, deployed with CDK. Each speed tier is a Strategy class (`StandardShipping`, `ExpressShipping`, `OvernightShipping`) behind the `ShippingStrategy` ABC. `ShippingStrategyFactory.get_strategy()` maps the tier string to a class through a registry dict. Adding a tier means adding one class and one dict entry, with no handler changes: that's Open/Closed. The handler validates data at the boundary and returns 400. An unknown tier is a different kind of failure ('no blueprint for this'), so the Factory raises `UnsupportedSpeedTierError`. 6 pytest tests pass in 0.20 s without mocks. The load test sent 120 requests: 103 × 200, 13 × 400, and 4 client-side exceptions with Lambda Errors = 0. That taught me that the client and the server are different vantage points."

**Week 2.** "Week 2 added persistence: quotes saved to DynamoDB through a `QuoteRepository`, the only file that imports boto3. The boto3 table object is a module-level Singleton built at cold start and reused across warm invocations. That broke my moto tests, so I had to create the table and then `importlib.reload` the repository and the handler. I exposed PACELC's 'else' branch per request: the default GET is eventually consistent (latency), and `?consistent=true` is strongly consistent (consistency). It costs 2× the RCU, 0.5 vs 1.0, which I measured. The break scenarios show 400 (malformed ID), 404 (well-formed but missing) and 500 (sentinel), and the 500's traceback is visible only in CloudWatch Logs."

**Week 3.** "Week 3 was a FastAPI monolith on EC2 behind an ALB, with RDS Postgres in isolated subnets: 49 resources, deployed with CDK and CodeDeploy. Payment and shipping are Strategy seams. The baseline at 100 arrivals/s gave p99 223.7 ms and zero failures. Then I broke it. A: shrinking the pool raised p99 to 1,436.8 ms with CPU at only 36%, so connections were the limit, not CPU. B: a restart empties the per-process cache. C: dropping an index had no measurable effect at 5,000 orders. D: a 20% payment failure rate stayed contained to orders as 402s while browsing was unaffected. The lesson is that a monolith shares one pool, one cache and one process, so it shares fate."

**Week 4.** "Week 4 split the monolith along its Strategy seams into OrderService, PaymentService and ShippingService on ECS Fargate. OrderService calls the other two over an internal ALB. 'We replaced function calls with network calls.' Stopping Payment produced about 93 target 5xx while the catalog kept serving 200s: blast-radius containment. 3 s of shipping latency made orders take 3.4 s while products stayed around 366 ms. A 0.1 s timeout gave fast 504s, and 20% payment failures stayed as 402s. The baseline was slow (median 3.2 s) because OrderService was CPU-saturated at 99.9% on 0.5 vCPU. My zero-cost fixes: a shared async HTTP client with keep-alive, a conditional stock update, right-sized timeouts and a circuit breaker."

**Week 5.** "Week 5 made it event-driven. The producer Lambda validates the order, does a conditional put to DynamoDB, publishes one `OrderPlaced` to SNS and returns 201 'pending'. SNS fans out to three SQS queues, each with its own DLQ (maxReceiveCount 3) and consumer: inventory (batch 10, act-then-record), notification (batch 1, record-then-act) and analytics (batch 25 into Kinesis). SNS is the Observer Subject; each queued message is a Command. The load test sent 20,250 requests with p99 179.5 ms. Because work is deferred, failures are silent, so DLQ depth is the primary alarm. I'll also own the 1,807 HTTP 500s and the inventory-DLQ finding."

---

## 4. Design-pattern master map

| Pattern (type) | One-line definition | Where in your code | Week |
|---|---|---|---|
| **Strategy** (behavioural) | A family of interchangeable algorithms behind one interface; the context delegates to one of them | `ShippingStrategy` ABC (W1 `lambda/strategy.py:33`); `StandardShipping` :42, `ExpressShipping` :53, `OvernightShipping` :64. W3 `PaymentStrategy` (Stripe/Stub) + `PaymentProcessor` context; `ShippingStrategy` (FlatRate / WeightBased / Express) + `ShippingCalculator` context. W4 Shipping `STRATEGIES` dict of lambdas | 1, 2, 3, 4 |
| **Factory** (creational; really a *Simple / registry factory*) | Centralises "which class do I build?" | `ShippingStrategyFactory.get_strategy()` + `_STRATEGIES` dict (W1 `factory.py:32–49`); W3 `PAYMENT_STRATEGIES` + `get_payment_processor()`, `SHIPPING_STRATEGIES` + `get_shipping_calculator()`; W4 `make_service()` CDK helper; W5 `make_queue()`, `dlq_alarm()` | 1, 3, 4, 5 |
| Factory Method vs Abstract Factory | FM: subclass overrides a creation method (inheritance). AF: families of related products (composition / DI) | Taught in `sd-factory.ipynb` (RoadLogistics/Truck, furniture families). **Not** literally used: yours is a registry. Say so. | 1 |
| **Open/Closed Principle** | Open for extension, closed for modification | New tier = new class + 1 registry line; handler untouched. Caveat: `factory.py` still changes (fix: self-registration via decorator or `__init_subclass__`) | 1 |
| **Repository** | One class owns data access and hides the storage technology; translates storage outcomes into domain errors | W2 `QuoteRepository` (`repository.py:72`), `InvalidQuoteIdError`→400, `QuoteNotFoundError`→404. W3 `repository/database.py` (`SessionLocal`, `get_db`) | 2, 3 |
| **Singleton** (creational) | Exactly one instance plus a global access point | W2 `repository.py:27–28` module-level `_dynamodb` / `_table` (Python module cache = singleton, one per Lambda execution environment). Notebook: `__new__` + lock with double-checked locking; Borg/Monostate. W5 module-level boto3 clients | 2, 5 |
| **Mediator** (behavioural) | Components talk only through a mediator (control tower), which reduces N-to-N coupling | W2 `handler.lambda_handler` coordinates Factory → Strategy → Repository → HTTP; nobody else knows about the others. Infrastructure-scale: API GW / ALB / SNS broker | 2 (5) |
| **Dependency Injection** | Dependencies are passed in, not created inside | W3 FastAPI `Depends(get_db)`, `Depends(get_payment_processor)`; W2 tests inject moto by reload | 3 |
| **Cache-aside** | Check the cache, on a miss read the DB, then fill the cache | W3/W4 `/products/` with in-process LRU (500 entries, 300 s TTL), per worker | 3, 4 |
| **Sidecar** | A helper container next to the app container | W4 X-Ray daemon container in each task (non-essential, UDP 2000) | 4 |
| **Health aggregation** | `/health` probes its dependencies | W4 OrderService `/health` pings DB + Payment + Shipping; returns 200 "degraded" rather than 5xx, to avoid health-check cascades | 4 |
| **Observer** (behavioural) | Subject notifies subscribed observers; the publisher doesn't know them | W5 SNS topic `week5-order-events` = Subject; 3 SQS subscriptions = Observers; `sns.publish()` = `notify()`; filter policy = observer's declared interest | 5 |
| **Command** (behavioural) | A request turned into an object you can queue, retry, log or undo | W5 each SQS message = a serialized command waiting for its executor; the event source mapping = invoker; DLQ + redrive = parked and replayable commands | 5 |
| **EIP patterns** | Integration vocabulary | Publish-Subscribe Channel (SNS), Point-to-Point + Competing Consumers (SQS), Dead Letter Channel, Message Filter (filter policy), Envelope Wrapper (SNS envelope), Idempotent Receiver (processed / sent tables) | 5 |
| Template Method (contrast) | Algorithm skeleton in the base class; subclasses fill in the steps | **Deliberately avoided** in W1: the duplicated `estimate()` bodies keep Strategy "pure" | 1 |

**Strategy vs State vs Template Method vs Command vs Decorator (commonly asked):**
- **State:** states know each other and switch the context's state. Strategies are independent.
- **Template Method:** inheritance, class-level, static. Strategy: composition, object-level, swappable at runtime.
- **Command:** an operation as an object (queue, undo, log). Strategy: different ways of doing the same thing.
- **Decorator:** changes the "skin" (wraps and adds behaviour). Strategy changes the "guts".

---

## 5. Cross-cutting concepts you must be able to explain

**400 vs 404 vs 409 vs 402 vs 500 vs 502 vs 503 vs 504.**
- **4xx = the caller's fault**; don't retry the same input. **5xx = the server's fault**; a retry may help.
- 400: malformed input. 404: understood, but the resource doesn't exist. 409: conflict (W3/W4 insufficient stock; W5 duplicate `order_id`). 402: payment declined (business failure).
- 500: unhandled server error. 502: bad gateway (W4 downstream unreachable or errored). 503: unavailable (no healthy targets, or degraded). 504: gateway timeout (W4 downstream exceeded its timeout).
- A **handled** 400/404 is **not** a Lambda Error. Only uncaught exceptions count (W1, W2). In W5 the handlers catch everything and report failures per record, so Lambda Errors stay at 0 even while thousands of messages fail.

**Vantage points.** The client, API Gateway / ALB, and the Lambda / container each see different things.
- W1: 4 client-side exceptions with Lambda Errors = 0.
- W3: Artillery "failed VUs" never reached the server, so there was no target 5xx.
- W3/W4: ALB-generated 502/503/504 appear in `HTTPCode_ELB_5XX_Count`, not `HTTPCode_Target_5XX_Count`.

**Percentiles.** Averages hide the tail. p99 = 99% of requests were faster than this. Alarm on p99, not the mean (W4 homework Q2). Grafana / Prometheus histogram quantiles are **interpolated within buckets**, which is why exact values like 99 ms or 4.97 s appear (W4).

**CAP / PACELC.**
- CAP: during a **partition** you must choose consistency (linearizability) or availability. P isn't optional.
- PACELC: **if P, A or C; Else, L or C**.
- W2 maps the Else branch per request: default eventual read (L) vs `ConsistentRead=True` (C, 2× RCU).
- DynamoDB's "partition" (storage shard) ≠ CAP's "P" (network failure).
- CAP's C ≠ ACID's C.

**Connection pools.**
- SQLAlchemy QueuePool is per **process**: `pool_size` + `max_overflow`, `pool_timeout=5`, `pool_pre_ping`, `pool_recycle=300`.
- Max DB connections = workers × (pool_size + overflow). W3: 2 × (20 + 5) = 50; with "pool = 1", 2 × (1 + 5) = 12.
- Pool exhaustion shows up as **queueing latency with low CPU**.
- DynamoDB has **no connection limit** (HTTPS API), which is one reason W2/W5 use it.

**Shared fate in a monolith (W3).** One pool, one in-process cache per worker, one threadpool (about 40 AnyIO threads per worker), one event loop. A slow query or payment call holding a connection affects unrelated endpoints (head-of-line blocking).

**Blast radius (W4).** A failure in Payment should affect only checkout, not browsing. It's achieved by process isolation, separate pools, timeouts, and health checks that don't cascade. **Caveat:** W4's `async def create_order` makes blocking `httpx.post` calls, which freezes the event loop, so under real load the isolation leaks inside OrderService.

**Timeouts.**
- Too low gives false failures (fast 504s). Too high gives pile-ups (requests hold resources and cascade).
- httpx `timeout=3.0` is **per phase** (connect, read, write, pool), not a total deadline.
- Remedies: right-size to the downstream p99 plus a margin, a short connect timeout, a **circuit breaker**, a **bulkhead**, retries with backoff and jitter, and idempotency keys.

**At-least-once delivery and idempotency (W5).**
- SQS standard can redeliver and reorder messages.
- **Act-then-record** (inventory): may double-act on a crash, but never silently skips.
- **Record-then-act** (notification): may miss one email, but never sends two.
- Analytics: no dedup; duplicates are noise.
- The best fix is atomic: `TransactWriteItems` (claim + decrement together).

**DLQ mechanics (W5).**
- Visibility timeout 180 s × maxReceiveCount 3 means an always-failing message reaches the DLQ after about 9 minutes, on the 4th receive.
- DLQ depth > 0 is the primary alarm, because the API still says 201.
- DLQ retention must be longer than the source queue's (here 14 d vs 4 d).
- An alarm on DLQ `ApproximateAgeOfOldestMessage` prevents silent expiry.

**Dual-write problem (W5, also W4).**
- DB write + publish (W5), or charge + DB insert (W4), are not atomic.
- Fixes: Transactional Outbox, DynamoDB Streams / CDC → EventBridge Pipes, Saga with compensation (Week 11).

**Cold starts.** Module-level code runs once per execution environment (the INIT phase). W1/W2 show the first request slower (≈268 ms API GW latency in W1; 1,171 ms quote creation in W2; W5's first 10 s p99 was 982.6 ms).

**IaC / CDK.**
- App → Stacks → Constructs (L1 `Cfn*`, L2 defaults + helpers, L3 patterns), synthesized to CloudFormation.
- `cdk bootstrap` creates the CDKToolkit stack (S3 assets, ECR, roles).
- `--hotswap` updates only Lambda code or ECS task definitions and causes drift. It can't add resources.
- `RemovalPolicy.DESTROY` vs the default RETAIN for stateful resources.
- "IaC builds the house, CodeDeploy moves the furniture" (W3).
- The resource count includes the stack itself (W1: 9 template resources + stack = 10).

**IAM.**
- Execution role (what the function may do) vs resource-based policy (who may invoke it).
- CDK `grant_*` helpers generate the policies.
- Watch for over-broad grants: W1 managed logs policy on `*`; W2 `grant_read_write_data` when only Get/Put are needed; W3 `AmazonS3ReadOnlyAccess` account-wide and SSH 22 open to the world; W4 a shared task role, and every service allowed into RDS; W5 inventory **missing** `sns:Publish`.

---

## 6. AWS services cheat sheet (as used in your labs)

| Service | Where | Config to remember | Why it was chosen |
|---|---|---|---|
| Lambda | W1, W2, W5 | W1/W2: py3.10, 128 MB, 10 s. W5: py3.12, producer and inventory 256 MB, notification and analytics 128 MB, all 29 s | Pay per invocation, no servers, scales out. ~1000 default concurrency per account |
| API Gateway HTTP API (v2) | W1, W2 | `$default` stage auto-deploy, AWS_PROXY payload v2.0, no authorizer | Simpler and cheaper than REST; REST features not needed |
| API Gateway REST API | W5 | stage `prod`, throttle 500 rps / 1000 burst, `/health` = MockIntegration, 29 s integration timeout | Throttling, stages, mock integrations |
| DynamoDB | W2, W5 | PAY_PER_REQUEST, RemovalPolicy.DESTROY, conditional writes, TTL (W5, 7 d) | No connections to exhaust, no VPC, single-digit-ms. Needs `Decimal`, not float. 400 KB item limit |
| CloudWatch | all | Dashboards, alarms, Logs (`/aws/lambda/<fn>`), Logs Insights | Observability; "No data" = zero |
| EC2 | W3 | t3.medium, Amazon Linux 2023, public subnet, user data bootstrap, systemd `monolith` | Lift and shift of the monolith |
| ALB | W3, W4 | Target group health check `/health`, 30 s interval, 2 healthy / 3 unhealthy, deregistration 30 s (W4 internal: 10 s). IP targets for Fargate | L7 load balancing, health checks, per-target-group metrics |
| RDS PostgreSQL 15 | W3, W4 | db.t3.micro, 20 GB, single-AZ, encrypted, isolated subnets, 0-day backups, DESTROY | Relational data; connection-bound |
| Secrets Manager | W3, W4 | `DatabaseSecret` (appuser), read at deploy or start; W4 injected as `DB_SECRET` JSON | Never hard-code credentials |
| CodeDeploy | W3 | `appspec.yml` hooks: BeforeInstall → AfterInstall → ApplicationStart → ValidateService; ONE_AT_A_TIME, auto-rollback, deployment `d-UFUVFP0WL` | Deploys app code onto infrastructure CDK built |
| SSM Session Manager | W3 | Shell with no SSH keys; port-forward 5433 → RDS 5432 for seeding | Reach private RDS safely |
| VPC | W3, W4 | W3: 2 AZs, public + PRIVATE_ISOLATED, **no NAT**. W4: public + private-with-egress + isolated, **1 NAT** | Network isolation of the DB |
| ECS Fargate + ECR | W4 | cluster `info7375-week4`, Container Insights, ECS Exec; images built from Dockerfiles via `from_asset` | Containers without managing servers |
| Cloud Map | W4 | namespace `info7375.local`, **created but unused** (calls go through the internal ALB) | Service discovery (DNS) |
| X-Ray | W4 | daemon sidecar; SDK `patch_all()`, but **no segments**, so no traces | Distributed tracing (extra credit, not achieved) |
| SNS | W3/W4 (alerts), W5 | W5 topic `week5-order-events`, filter policy on `event_type` MessageAttribute | Pub/sub fan-out; no consumer-paced buffer |
| SQS | W5 | VT 180 s, retention 4 d, DLQ maxReceiveCount 3 (DLQ retention 14 d), RBIF | The shock absorber / buffer between SNS and consumers |
| Kinesis Data Streams | W5 | `week5-analytics`, 1 shard (1 MB/s or 1,000 records/s write), 24 h retention | Ordered stream for analytics; the only thing billing while idle (~$0.36/day) |
| SES | W5 | Stub mode (`FROM_EMAIL=stub@example.com`) | Email notifications |

---

## 7. Numbers to memorize

### Week 1 (Strategy + Factory)
- Formula `(base + kg × per_kg) × zone`. Standard 5 / 0.5 / 5 days; Express 15 / 1.0 / 2 days; Overnight 40 / 2.0 / 1 day. Zones: local 1.0, regional 1.5, international 3.0.
- Live results: 5 kg standard local **7.5**; 4 kg express regional **28.5**; 2 kg overnight international **132.0**; 5 break cases → 400.
- pytest **6 passed in 0.20 s** (Python 3.13.7; Lambda runs 3.10).
- Deploy **10/10** resources (9 + stack), **37.03 s** deploy / 187.67 s total; destroy ≈ 21 s.
- Load test: **120 requests**, 12 threads, **3.14 s** (≈38 req/s): **103 × 200, 13 × 400, 4 "500"** (client-side exceptions), avg **303.58 ms**, min 121.65, max 1,829.55.
- Lambda Monitor: invocations **130**, Errors **0**, max concurrency **10**, duration avg **1.822 ms**. API GW latency ≈ 29 ms steady, 268 ms on the first (cold) point.

### Week 2 (Persistence)
- **14 resources**; deploy **52.68 s**; **14 tests passed in 14.34 s** (PDF).
- Break: POST **201** (459.20 ms), GET **200** (154.98), malformed **400** (131.00), all-zeros UUID **404** (144.94), `__trigger_500__` **500** (142.49). Traceback: `repository.py` line **94**.
- Consistency (50 + 50 reads): eventual mean **51.268 ms** vs strong **35.006 ms** (inverted: network noise and ordering); **RCU 0.5 vs 1.0 (2×)**.
- Load test vs teammate's `t4au21smqf`: 120 requests in **3.07 s**: **94 ok / 13 × 400 / 13 × "500"**, avg **298.91 ms**. Dashboard: 117 invocations vs 120 API requests; throttles = No data.
- Notebook numbers: batching 25× faster (4 round trips vs 100); strong read = 2× RCU; per-partition ceiling 3,000 RCU / 1,000 WCU; HDD 1.64% / SSD 0.98% annual failure rate; 11 nines ⇒ 1 loss per 10,000 years for 10⁷ objects.

### Week 3 (Monolith)
- **49 resources**; deploy **475.34 s** (594.26 total); seed **1,000 products / 500 users / 5,000 orders**; pool 20 + 5 per worker, 2 workers.
- Load profile: warm-up 60 s @10 → ramp 120 s to 100 → peak 300 s @100 → ramp-down 60 s; **40,350 arrivals**; `ensure p99 < 300, maxErrorRate 1`.
- Baseline (`baseline.out`): **p50 40 / p95 111.1 / p99 223.7 / max 1,549 ms**, 0 failed, 72 req/s. CloudWatch: ~6K req/min, EC2 CPU 27.7%, RDS connections 21.
- **A** (pool = 1, peak 200): 70,350 requests, **18,121 failed VUs** (17,695 EADDRINUSE + 420 ETIMEDOUT + 6 socket timeouts), p99 **1,436.8**, max 6,698, CPU 36.2%, RDS connections ≈ 13, 4 × 502.
- **B** (cache cold restart): 300 requests, 163 req/s, p99 106.7; counters **107 hits / 1 miss** (= 108 of 300 on one worker).
- **C** (drop `ix_orders_user_status`): p50 40, **p99 175.9** (lower than baseline), no measurable effect.
- **D** (20% payment failure): **1,006 × 402 of 4,788 orders (21.0%)**, 28,233 product 200s, 0 target 5xx.
- 409s rising across runs: 178 → 1,280 → 1,932 → 2,515 (stock depletion, never re-seeded).

### Week 4 (Microservices)
- **85 resources**; deploy **604.69 s** (717.87 total). Order 0.5 vCPU / 1 GB with 2 workers; Payment and Shipping 0.25 vCPU / 512 MB with 1 worker each.
- Timeouts: `SHIPPING_TIMEOUT_S 3.0`, `PAYMENT_TIMEOUT_S` default 5.0. Payment latency 50 ms; shipping 10 ms.
- Local happy path: total **112.69 = 106.70 + 5.99** flat rate.
- AWS baseline: **54,523 requests**; 2xx = 20,802 + 2,005 = 22,807; 0 × 5xx; **median 3,197 / p95 5,826 / p99 6,976 ms**; OrderService CPU **99.9%**; internal ALB p99 ≈ 142 ms; RDS connections ≈ 36.
- **A** (Payment desired count 0): ≈ **93 target 5xx**, catalog 200. Local run returned 500 after ~3.2 s (before the 13 Oct `ConnectError` → 502 fix).
- **B** (shipping 3,000 ms): order **3,412 ms** vs products **366 ms**; internal shipping p99 ≈ 3.1 s; payment ≈ 2 ms.
- **C** (shipping 500 ms, timeout 0.1 s): **504** `ShippingService timeout - try again` from uvicorn; local 0.13–0.23 s.
- **D** (20% payment failure): 22 orders, 20 ok + 2 "Payment failed" (402).

### Week 5 (Event-driven)
- **65 resources**, deploy **104.45 s** (184.12 total); 50 products seeded.
- Batch sizes **10 / 1 / 25** (+30 s window); VT **180 s**; maxReceiveCount **3**; retention 4 d main / 14 d DLQ; idempotency TTL 7 d.
- Load profile: 60 s @5 → ramp 120 s to 50 → peak 300 s @50 → cool-down 60 s; **20,250 arrivals**.
- Results: **17,449 × 201, 994 × 200 (health), 1,807 × 500 (8.9%)**; mean 79.9, **median 77.5, p95 115.6, p99 179.5**, max 1,022 ms; 5xx are *faster* (median 48.9 ms).
- Dashboard: API GW ≈ 3.01K requests/min; **notification backlog ≈ 7.14K visible**; **inventory-dlq 17,450**; Lambda Errors 0.
- Time to DLQ ≈ 3 × 180 s ≈ **9 min**.
- Week 4 vs Week 5: median **3,197 → 77.5 ms**, p99 **6,976 → 179.5 ms**. Not apples to apples: Week 5 measures acceptance only.

---

## 8. Landmines: weak spots in each report, and how to answer honestly

These are the points most likely to cost marks if the TA finds them first. Each one has a suggested answer.

### Week 1
| Landmine | Honest answer |
|---|---|
| "8 + 120 ≈ 129" invocations. 8 + 120 = 128, and the Lambda Monitor shows **130**. | "That's an arithmetic slip. The dashboard shows one earlier request, probably my first manual curl (a cold start at ≈268 ms), and then a 5-minute bucket of 129. 1 + 129 = 130. I can't account for every extra invocation from the evidence." |
| The 4 "500"s | "They weren't server errors. My `load_test.py` records any non-HTTP exception as `(500, 0)`; real HTTP errors keep their status through the `HTTPError` branch. Lambda Errors = 0 confirms it. I didn't log the exception type, so 'connection reset' is my best guess. I'd fix the script to log `type(e).__name__`." |
| "No unhandled 500s" | "True for the 5 cases I tested. A body of `null` or `[1,2]`, or a list as the zone, would raise an `AttributeError` or `TypeError` and produce a 500; `NaN` returns cost NaN. Fix: `isinstance(body, dict)`, type checks, `math.isfinite`." |
| Is it really a GoF Factory? | "It's a Simple / registry factory, not Factory Method, because no subclass overrides a creation method. It shares the key property: the client depends only on the abstract product." |
| Zones defined twice (`VALID_ZONES` and `ZONE_MULTIPLIERS`) | "Two sources of truth. It should be `VALID_ZONES = set(ZONE_MULTIPLIERS)`." |
| "Least-privilege IAM" | "Minimal in actions (logs only), but the managed policy is on `*` resources. The invoke permission is tightly scoped by SourceArn." |

### Week 2
| Landmine | Honest answer |
|---|---|
| **Two reports with different numbers.** The PDF says 94/13/13 and 3.07 s; the `.md` says 107/10/3 and 5.36 s. | Quote the PDF; it has screenshots behind every number. The `.md` was a draft or parallel run. |
| The homework asked for 10 POSTs then 10 GETs; `load_test.py` sends 120 POSTs and no GETs | "The read path was exercised separately: break scenarios plus 50 + 50 API GETs in the consistency script. I didn't do the exact 10 + 10 recall flow." |
| The PDF blames the 13 "500s" on "quote lookups" | "That explanation is wrong; the script only POSTs. The dashboard shows only 1–2 Lambda errors and 117 invocations for 120 requests, so most were client-side exceptions (labelled 500 by the script) or throttling. Not verified." |
| Strong reads measured *faster* (35.0 vs 51.3 ms) | "Measured from my laptop: the internet RTT swamps a sub-millisecond difference, the eventual batch ran first, and there were only 50 samples. The reproducible signal is RCU 0.5 vs 1.0." |
| "Least privilege" with `grant_read_write_data` | "It grants Scan, Delete, Update and more; the code needs only GetItem and PutItem." |
| The regex comment says UUID4 | "The regex doesn't check the version nibble. That's why all-zeros gets a 404 instead of a 400." |

### Week 3
| Landmine | Honest answer |
|---|---|
| **Scenario A's 18,121 "failed VUs"** | "Looking at the raw `scenario-a.json`, 17,695 are `EADDRINUSE`: my Windows laptop ran out of ephemeral ports at 200 new connections/s with TIME_WAIT. The server-side evidence is the latency tail (p99 223.7 → 1,436.8) with zero target 5xx. I also changed pool size and load together, which confounds it; a clean test changes one variable." |
| "Pool = 1" | "`MAX_OVERFLOW=5` was unchanged, so it was 2 × (1 + 5) = 12 connections, which matches the ~13 on RDS." |
| Zero 500s in A | "No request waited the full 5 s `pool_timeout`, or the global handler would have returned 500. Pressure showed up as queueing below 5 s." |
| Scenario C had no effect | "The app never queries by `user_id + status`; it does only PK lookups and INSERTs. Dropping the index can't slow the load test. The draft REPORT.md's 'persistent degradation' isn't supported by the data. The PDF says 'no measurable slowdown'." |
| Rising 409s | "Stock depletion: never re-seeded between runs (24K+ decrements over 188 products)." |
| Code issues | Stock check and decrement aren't atomic (oversell); the DB connection is held across the payment call; cache invalidation reaches only one worker; `validate.sh` can run ~60 s against a 30 s hook timeout; port 22 is open to 0.0.0.0/0. |
| Docs vs code | The notebook says NAT, AL2 and AllAtOnce; the actual stack has no NAT, AL2023 and ONE_AT_A_TIME. The stack was redeployed between 24 and 29 Sept (different ALB and instance IDs). |

### Week 4
| Landmine | Honest answer |
|---|---|
| RDS "db.t4g.micro" in the report | The code says **db.t3.micro**; correct it. |
| "`httpx.AsyncClient(timeout=0.1)`" | The code uses **sync `httpx.post(..., timeout=...)`**; correct it. |
| W4 order p99 "~350–500 ms" and W3 "~80–150 ms" in the comparison table | "Those were light-load estimates. The measured AWS baseline was median 3,197 / p99 6,976 ms; Week 3 was p99 223.7. And it's confounded: 0.5 vCPU vs 2 vCPU, and ~2.4× more requests (Browse = 3 GETs)." |
| Only 22,807 of 54,523 baseline requests were 2xx, with 0 × 5xx | "The other ~31.7K were 4xx (409 stock, 404 from the CSV header row without `skipHeader`) and/or client-side Artillery errors, which never reach the ALB metrics. I should have reported the breakdown." |
| Local Scenario A returned 500, but the code returns 502 | "The local test ran on 6 Oct, before the 13 Oct commit that added `except httpx.ConnectError → 502`." |
| "An order holds its DB connection during downstream calls" | "The code actually releases it (the `with engine.connect()` block closes before the HTTP calls). The RDS connection rise is pooled idle connections across 2 workers × (20 + 5) as concurrency grew." |
| `async def` with blocking I/O | "`create_order` is `async def` but calls blocking `httpx.post`, which freezes the event loop. With 2 workers, slow orders can stall even `/products/` under load. Fix: `httpx.AsyncClient` + `await`, or a plain `def` route." |
| No API Gateway / unused Cloud Map / "Errors" alarms are CPU alarms / X-Ray no segments | Know each; see the Week 4 chapter. |
| Payment idempotency | "`order_id` is sent as an idempotency key, but PaymentService never stores or checks it. And payment is charged before the order is saved, so partial failure needs a saga." |

### Week 5
| Landmine | Honest answer |
|---|---|
| **`prod-widget-1` was never seeded** (seed uses UUIDs) | "Workflow A and the whole load test used an unseeded product ID, so every order took the `stock_out` branch." |
| **Inventory role lacks `sns:Publish`** (no `order_topic.grant_publish(inventory_fn)`) | "So the StockOut publish failed, the record failed, it was retried 3 times and dead-lettered. **inventory-dlq reached 17,450** (17,449 load-test orders + 1 Workflow A order). The fix is one grant line, plus not re-running the decrement when only the publish fails." |
| DLQ "0" checks | "They were taken 2–5 minutes after sending, but a failing message needs about 9 minutes (3 × 180 s) to reach the DLQ. My check was premature." |
| Lambda Errors = 0 | "The handlers catch everything and return `batchItemFailures`, so the function never 'errors'. Only DLQ depth sees it. That's exactly why DLQ depth is the primary instrument." |
| 1,807 × 500 (8.9%) | "Artillery counted 0 failed VUs because `expect` needs a plugin I hadn't enabled. My hypothesis: producer throttling from the shared account concurrency pool, since the 500s are fast (median 49 ms). I'd verify with the `Throttles` metric and `get-account-settings`, then fix with reserved concurrency for the producer." |
| "50/s ≈ 500 orders/min" | Wrong: 50/s ≈ **3,000/min**. The dashboard confirms ~3.01K/min. |
| Notification backlog ≈ 7.14K | Not in the report. Batch size 1 plus limited concurrency couldn't keep up with ~43 orders/s. |
| Scenario B didn't test the intended bug | "My crash was placed before the decrement, and I sent the order through the API, which strips unknown fields, so the flag never reached the consumer. The intended test: crash after the decrement on the first receive, published directly to SNS; proof = stock drops by 2 (90 → 88)." |
| Scenario C used a 5 s delay | The instructor said ≤ 2 s; 10 × 5 s > 29 s timeout risks failing the whole batch. |
| Scenario D sequence numbers | Not visible in the logs (`extra=` fields aren't rendered), so out-of-order wasn't actually shown. |
| Infrastructure-scale GoF question unanswered | Observer (SNS), Command (SQS messages), plus EIP patterns; see §4. |
| Mock screenshots (Figs 2.1–2.4) | They carry the instructor's saved outputs (same request IDs and dates). Re-run the mock before the viva if you can. |

---

## 9. Cross-week synthesis questions (with model answers)

**Q1. Walk me through how the architecture evolved from Week 1 to Week 5 and why.**
- W1: a stateless Lambda; patterns inside the code.
- W2: state added (DynamoDB), which brings consistency trade-offs.
- W3: a realistic monolith (EC2 + RDS + ALB). Simple to reason about, but everything shares fate (pool, cache, process).
- W4: split along the Strategy seams into services. Isolation improves, but function calls became network calls (latency, timeouts, partial failure).
- W5: synchronous calls replaced with events, decoupling producers and consumers in time. Fast acceptance and buffering, at the cost of eventual consistency, at-least-once delivery (idempotency) and silent failures (DLQ monitoring).

Each step fixes the previous step's dominant failure mode and introduces a new one.

**Q2. Where does the Strategy pattern show up across the weeks, and how does it change?**
- W1: shipping tiers as classes behind `ShippingStrategy`.
- W3: `PaymentStrategy` (Stripe / Stub) and `ShippingStrategy` (FlatRate / WeightBased / Express) with Context classes `PaymentProcessor` and `ShippingCalculator`.
- W4: those same seams became **service boundaries**. "The interface stays identical; the failure model does not." ShippingService keeps a `STRATEGIES` dispatch dict internally.
- W5: in effect each consumer applies a different delivery-guarantee *strategy* to the same event.

**Q3. Compare latency across W3, W4 and W5. Is the comparison fair?**
- W3 baseline: p50 40 / p99 223.7 ms.
- W4 AWS baseline: median 3,197 / p99 6,976 ms.
- W5: median 77.5 / p99 179.5 ms.

It's **not fair**. W4 ran OrderService on 0.5 vCPU vs W3's 2-vCPU t3.medium, and it sent ~2.4× more requests (Browse = 3 GETs). W5 measures only **acceptance** (write + publish); the inventory, notification and analytics work happens later and isn't in the latency. A fair comparison would hold compute and the load profile constant and measure end-to-end completion time.

**Q4. How did failure surfacing change from W3 to W5?**
- W3: failures are visible to the client as latency or a 402 / 409 / 5xx, and they're shared across endpoints.
- W4: the client sees 502 / 504 / 402 on orders only; the catalog is isolated.
- W5: the client always sees 201. Failure is a message in a DLQ, and Lambda Errors stays at 0.

So observability shifts from HTTP status codes to queue depth, message age and DLQ depth.

**Q5. How did you handle idempotency in each week?**
- W1: n/a (stateless, pure function).
- W2: UUIDs for quote IDs; no conditional put.
- W3: the Stripe strategy passes `idempotency_key=order_id`; the stub ignores it.
- W4: `order_id` is sent to PaymentService, but it **doesn't dedupe**.
- W5: real idempotent receivers: inventory's processed-orders table (check, act, record); notification's conditional put (claim, then send); the producer's conditional put on `order_id`.

The remaining gap: inventory's check-then-act isn't atomic. `TransactWriteItems` would fix it.

**Q6. Compare the data choices: DynamoDB (W2/W5) vs RDS Postgres (W3/W4).**
- DynamoDB: HTTPS API, no connections to exhaust, no VPC, scales with PAY_PER_REQUEST, single-digit-ms. But rigid access patterns (you must know the key; GSIs for new patterns), a 400 KB item limit, Decimal instead of float, and vendor lock-in.
- Postgres: relational, joins, transactions. But connection-bound (the pool is the Achilles' heel), needs a VPC and private subnets, and scales vertically.
- W3/W4's failure modes (pool exhaustion) exist *because* of Postgres. W5 avoids them with DynamoDB.

**Q7. What did you learn about observability across the weeks?**
- W1: separate client vs server vantage points.
- W2: logs hold the truth (tracebacks only in CloudWatch Logs); 4xx ≠ Lambda Errors.
- W3: percentiles; target vs ELB 5xx; RDS connections and CPU tell you *which* resource saturated.
- W4: per-target-group latency isolates the failing hop; X-Ray needs real instrumentation; Grafana quantiles are bucket-interpolated.
- W5: DLQ depth and oldest-message age are the leading indicators; Lambda Errors can be blind; structured JSON logs are needed for Logs Insights (`extra=` fields were dropped).

**Q8. What would you build next / how does this lead to later weeks?**
- Week 6: database-per-service (split the shared RDS) and ElastiCache to replace the per-process cache.
- Week 11: Saga for distributed transactions (payment + inventory + order status).
- Also: Transactional Outbox for the W5 dual write, a circuit breaker and bulkhead for W4, FIFO queues with MessageGroupId for ordering.

**Q9. What's the single most important trade-off in each week?**
- W1: flexibility (patterns) vs simplicity (a dict of constants would do for 3 tiers).
- W2: consistency vs latency/cost (PACELC; strong read = 2× RCU).
- W3: simplicity vs shared fate.
- W4: isolation vs latency and operational cost.
- W5: decoupling and throughput vs consistency and visibility.

**Q10. Why was the shared database kept in Week 4?**
It's a deliberate stepping stone: it isolates *one* variable (compute and network boundaries) before splitting data in Week 6. The downside is that services are still coupled through the schema and the connection limit, so it isn't true microservices yet. Note that Payment and Shipping were still allowed into RDS and given `DB_SECRET` even though they never use it.

**Q11. If the TA asks "which GoF patterns appear at infrastructure scale?" for any week:**
- W1: API Gateway acts as a Facade / Proxy in front of Lambda.
- W2: the Repository hides DynamoDB; Mediator = handler / API GW.
- W3: ALB = Proxy / load-balancer; CodeDeploy hooks = Template Method (a fixed lifecycle with steps you fill in).
- W4: sidecar; internal ALB as a Proxy / Mediator; health aggregation.
- W5: SNS = Observer subject; SQS = Command queue; DLQ = dead letter channel.

**Q12. How did you validate locally before spending money on AWS each week?**
- W1: pytest with no mocks (pure Python).
- W2: moto + `importlib.reload` for the Singleton.
- W3: uvicorn locally against local Postgres.
- W4: docker-compose with 4 containers, plus Prometheus and Grafana.
- W5: the moto producer demo notebook.

The motto: "cheap and local for structure, real and expensive for consequence."

---

## 10. Rapid-fire drill (one-line answers)

1. *Strategy in one line?* Interchangeable algorithms behind one interface; the context delegates.
2. *Factory in your code?* `ShippingStrategyFactory.get_strategy`, a registry dict mapping tier → class, returning a new instance.
3. *Factory Method vs Abstract Factory?* One product via subclass override vs a family of products via an injected factory object.
4. *Class method vs static method?* `@classmethod` receives `cls` (alternative constructors, works with inheritance). `@staticmethod` receives nothing (a namespaced function).
5. *Why `isinstance(w, bool)` check?* `bool` subclasses `int`, so `true` would otherwise be weight 1.
6. *Why a separate `UnsupportedSpeedTierError`?* A capability failure ("no strategy"), not malformed data; it keeps the failure modes distinguishable.
7. *HTTP API vs REST API?* HTTP API is cheaper, simpler and faster. REST adds usage plans, validators, WAF and caching.
8. *Execution role vs resource policy?* What Lambda can do vs who can invoke Lambda.
9. *Why 9 template resources but 10 deployed?* CloudFormation also counts the stack itself.
10. *What does `cdk bootstrap` create?* The CDKToolkit stack: S3 asset bucket, ECR repo, deploy roles.
11. *Can `--hotswap` add a dashboard?* No. Only code and config of existing Lambdas / ECS tasks; it causes drift.
12. *Singleton in W2?* Module-level `_table` in `repository.py:27–28`, one per Lambda execution environment.
13. *Why did moto tests need reload?* `_table` was built at import time, before `@mock_aws` patched botocore.
14. *Why reload the handler too?* It imported the exception classes by name; after the reload those are new class objects.
15. *Borg vs Singleton?* Shared state with many identities vs one identity.
16. *CAP precisely?* During a partition, choose linearizability or availability.
17. *PACELC?* If P: A or C; Else: L or C.
18. *Strong vs eventual RCU?* 1.0 vs 0.5 per 4 KB.
19. *Why does DynamoDB need Decimal?* boto3 rejects Python floats; convert with `Decimal(str(x))` to avoid binary artifacts.
20. *DynamoDB per-partition limits?* ~3,000 RCU / 1,000 WCU per second.
21. *Monolith definition?* One deployable unit, one process, one shared DB and pool.
22. *Max DB connections in W3?* 2 workers × (20 + 5) = 50.
23. *Pool exhaustion symptom?* High latency, low CPU, flat connections at the cap.
24. *Cache stampede?* Many concurrent misses on a cold key all hit the DB; fix with single-flight / request coalescing or TTL jitter.
25. *Why is the in-process cache a problem with 2+ workers?* Each has its own copy; invalidation reaches only one, so data is stale.
26. *What does `/health` sharing the pool give you?* An honest readiness signal. Risk: a DB outage marks the target unhealthy, so the whole site returns 503.
27. *CodeDeploy hook order?* BeforeInstall → (Install) → AfterInstall → ApplicationStart → ValidateService.
28. *Why SSM Session Manager?* A shell or port-forward with no SSH keys or inbound ports; RDS stays private.
29. *Target vs ELB 5xx?* From your app vs generated by the ALB (no targets, timeouts, bad gateway).
30. *W4 thesis?* "We replaced function calls with network calls."
31. *Why cut at Strategy seams?* The interface already exists and is narrow; the logic is stateless and easy to extract.
32. *502 vs 504 in W4?* Downstream unreachable or errored vs downstream exceeded its timeout.
33. *httpx timeout gotcha?* Per phase, not a total deadline; at a 3 s latency vs a 3 s timeout it races (201/504 flapping).
34. *Circuit breaker?* After N failures, stop calling for a cooldown and fail fast (503); a half-open probe then closes it.
35. *Bulkhead?* Separate resource pools per dependency so one can't starve the others.
36. *Why `TargetType.IP` for Fargate?* awsvpc networking gives each task its own ENI and IP.
37. *Why a NAT gateway in W4?* Private tasks need egress to ECR, Secrets Manager and Logs (or use VPC endpoints).
38. *Why `overflow: -18` in /health?* QueuePool overflow starts at −pool_size, so only 2 connections are open.
39. *EDA in one line?* Producers emit immutable events; the broker fans out; consumers react asynchronously.
40. *Why SNS → SQS instead of SNS → Lambda directly?* SQS buffers, retries with a visibility timeout, enables a DLQ and batching, and lets consumers run at their own pace.
41. *Visibility timeout rule?* ≥ 6 × the function timeout (+ batching window). Here 180 s (6 × 29 = 174).
42. *Time to DLQ?* ≈ maxReceiveCount × VT = 3 × 180 s ≈ 9 min.
43. *ReportBatchItemFailures?* Only the failed message IDs return to the queue; the rest of the batch is deleted.
44. *Why batch 1 for notifications?* It bounds the redo set to one email if an invocation fails.
45. *Act-then-record vs record-then-act?* May duplicate but never skip vs may skip but never duplicate.
46. *Filter policy reads what?* SNS **MessageAttributes**, not the body. That's why publishes must set `event_type`.
47. *Why does analytics have no filter?* It wants every domain event (including StockOut).
48. *Standard SQS ordering?* None guaranteed; use FIFO + MessageGroupId, or sequence numbers with consumer-side reordering.
49. *Dual-write fix?* Transactional Outbox, or DynamoDB Streams → Pipes → SNS.
50. *Kinesis shard limits?* 1 MB/s or 1,000 records/s write; 2 MB/s read.
51. *Why was the Kinesis RemovalPolicy set to DESTROY?* The default RETAIN orphans the stream and collides on redeploy.
52. *Why didn't visible queue depth rise in Scenario C?* The ESM long-polls and moves messages to in-flight immediately; Visible excludes in-flight; 1-minute sampling hides it. Watch oldest-message age and Duration p99.
53. *Why DLQ retention > source retention?* An expired source queue would otherwise delete messages that were waiting to be dead-lettered. A message's age carries over into the DLQ.

---

# PART II: DEEP DIVES BY WEEK

The chapters below are the full per-week analyses. Each has its own numbered sections 1–7 (overview, notebook concepts, architecture, code walkthrough, homework Q&A, report summary, 50–60 viva Q&As).



---

<a id="week-1"></a>

# INFO 7375 – Week 1 Viva Prep Notes: Serverless Shipping Cost Estimator (Strategy + Factory, first CDK deploy)

Source material analysed (all under `C:\Users\Rutuja\Desktop\System-Designs\Week-1\`):
- `notebooks/sd-aws.ipynb`, `sd-factory.ipynb`, `sd-strategy.ipynb`, `sd-shipping-estimator.ipynb`
- `week1-shipping-estimator/` – `cdk/app.py`, `cdk/stack.py`, `cdk/cdk.json`, `cdk/requirements.txt`, `lambda/handler.py`, `lambda/factory.py`, `lambda/strategy.py`, `test_shipping_estimator.py`, `test.sh`, `load_test.py`, plus the synthesized `cdk/cdk.out/Week1ShippingEstimatorStack.template.json`
- `Week1_Shipping_Estimator_Report.pdf` (10 pages, 15 figures; all text and every embedded screenshot were checked)

Report metadata: author **Vasu Vinodbhai Bhut**, NUID 002059499, bhut.v@northeastern.edu, AWS account **189541947550**, region **us-east-1**. Screenshots show the shell prompt `Rutuja@Rusu MINGW64` and a `.venv` on Windows (PowerShell + Git Bash).

---

## 1. Topic overview and learning objectives

**Course philosophy (sd-aws / sd-shipping-estimator intro):** "This is a class on software design, not graphic design." Design has to be checked *in production*, not only on a laptop. Some failure modes simply don't happen locally: timeouts, a call that succeeds on the server while the caller never hears back, duplicate delivery, cost per invocation, IAM boundaries failing silently, cold starts. The motto is **"cheap and local for structure, real and expensive for consequence."** Local and cloud work come one after the other; they aren't competing. The notebook's metaphor: pilots train in a flight simulator (the analogue of pytest and moto), but certification legally needs real flight hours (real AWS).

**Course workflow, every week:** Design problem → professor's prototype → build (local, then cloud) → **Break** (break scenarios) → analyse with AI → **Defend** (TA interview). The homework is the deployment, the break scenarios, the report, and the interview questions with your answers.

**Week 1 goals:**
1. First real AWS deployment with **AWS CDK (Python)**: one Lambda and one API Gateway **HTTP API**. No DB, no VPC, no persistence.
2. Two GoF patterns working together: **Strategy** (behavioural) decides *what* calculation runs. **Factory** (creational) decides *which* strategy object gets built.
3. The **Open/Closed Principle** (the "O" in SOLID): open for extension, closed for modification.
4. **Separation of concerns and local testability.** The business logic is plain Python, tested with pytest and no moto/LocalStack/mocks.
5. **Validation discipline.** Reject bad input early, at the boundary, with a `400`. A `400` means "caller's fault, don't retry the same input". A `500` means "server's fault, a retry may help".
6. First **Break** scenario: `speed_tier: "teleport"` must return a clean 400, not a 500 or a stack trace.
7. First **observability**: Lambda Monitor tab, API Gateway Monitor tab, and a CloudWatch dashboard with two widgets. Also, why the two layers are different *vantage points*.
8. The narrative arc: the Week 1 shipping logic becomes a real `ShippingService` in Week 4, and by Week 11 `OrderService` coordinates a SAGA across it.

---

## 2. Concepts taught in each notebook

### 2.1 `sd-aws.ipynb` – Platform and tooling
- **Why AWS and why production:** about a dozen real-world designs (Twitter/X-like, Stripe-like) will be built and then broken. Things a class diagram or a moto test can't teach (from later weeks): DynamoDB rejecting `float` (it wants `Decimal`), SNS cross-talk, the Kinesis single-shard ceiling, RemovalPolicy orphaning, SQS redelivery timing (act-before-write vs write-before-act).
- **Setup:** Python venv `.design`; the `uv` installer (`uv pip install -r`, `uv init` + `uv add -r requirements.txt`, `uv sync --active`, `uv pip sync`); AWS console; creating an IAM **access key** (the secret is shown only once, at most 2 active keys per user, never commit them); AWS CLI v2 install and `aws configure` (region `us-east-1`, output json); `aws sts get-caller-identity`; `npm install -g aws-cdk` (CDK 2.130+); `cdk bootstrap aws://<ACCOUNT_ID>/us-east-1`, which is a one-time step per account/region and creates the **CDKToolkit** stack: the S3 asset bucket, an ECR repo and deployment roles.
- **CDK concepts:**
  - IaC as code in a general-purpose language (TS, JS, Python, Java, C#). It is synthesized into **CloudFormation** templates. It is AWS-proprietary; Terraform is multi-cloud (and HashiCorp sunset CDKTF in favour of HCL).
  - Hierarchy: **App** (top-level container) → **Stacks** (unit of deployment, one CloudFormation stack each) → **Constructs** (building blocks).
  - Construct levels: **L1** = `Cfn*` resources, generated one-to-one from the CloudFormation spec. **L2** = higher-level, sensible defaults plus helper methods (for example `_lambda.Function`, `HttpApi`, `.metric_*()`, automatic IAM). **L3** = patterns that combine several resources.
  - Two halves: the **Construct Library** and the **CDK Toolkit (CLI)**.
  - CLI: `cdk init`, `cdk synth` (produce the CloudFormation template, a cheap correctness check), `cdk diff`, `cdk deploy`, `cdk destroy`.
  - The professor's complaint is resource-deletion failures: S3 buckets get left behind. The fix is `RemovalPolicy.DESTROY`.
  - Use cases: serverless apps, multi-account/multi-region, multiple environments, CI/CD (CodePipeline), security (IAM, encryption as code).
- Open question in the notebook: "DSL (HCL) vs general-purpose language for IaC – what do you think?" A possible answer: a DSL is declarative, constrained and easier to audit. A GPL gives you loops, abstraction, testing and IDE support, but makes it easier to write over-clever, non-deterministic infrastructure code.

### 2.2 `sd-factory.ipynb` – Creational patterns: Factory Method and Abstract Factory
- **Creational patterns** provide object-creation mechanisms that make code more flexible and reusable.
- **Factory Method:** "provides an interface for creating objects in a superclass, but allows subclasses to alter the type of objects that will be created."
  - Use case: a logistics app is coupled to `Truck`. Adding `Ship` would mean changes everywhere, with conditionals on transport type ("Bad juju").
  - Solution: replace direct constructor calls with a call to a *factory method*. The created objects are called **products**. Subclasses (`RoadLogistics`, `SeaLogistics`) override `createTransport()` to return `Truck` or `Ship`. All products must share a common interface (`Transport.deliver()`).
  - Structure: **Creator** declares the factory method, which returns the Product interface (it can be abstract or return a default). **Concrete Creators** override it. **Product** is the interface. **Concrete Products** are the implementations. A factory method does not have to create a new object every time; it can return one from a cache or pool.
  - Use it when your code doesn't know ahead of time the exact types or dependencies it will need.
- **Python ABCs** (`abc` module): an ABC cannot be instantiated. A subclass that doesn't implement every `@abstractmethod` raises `TypeError` when you instantiate it. It defines a contract.
- In-notebook question (answer left blank): **class method vs static method?** Also "trivia: ABC and Guido van Rossum". Model answers are in section 7.
- **Abstract Factory:** creates *families* of related products without naming concrete classes. Example code: `AbstractFactory.create_product_a/b`, `ConcreteFactory1/2`, `AbstractProductA/B`, `ConcreteProductA1/A2/B1/B2`. `B.another_useful_function_b(collaborator: AbstractProductA)` shows that products of the same variant collaborate. `client_code(factory)` only sees abstract types. Output: "The result of the B1 collaborating with the (The result of the product A1.)"
  - Use cases: Nike shoes; furniture shop (Chair, Sofa, CoffeeTable × Modern, Victorian, ArtDeco, so you never ship mismatched furniture). The app picks the concrete factory at initialisation from config or environment.
- **Factory Method vs Abstract Factory table:** single product vs a family of products; **inheritance** (subclass overrides a method) vs **composition** (a factory object is passed in); lower abstraction vs "factory of factories"; the client is often the class that holds the method vs an outside object that receives the factory via **DI**.
- **Dependency Injection:** an object receives its dependencies from outside instead of creating them. Bad example: `Car.__init__` creates `Car.V8Engine()` itself, which is hard to test (no mock engine) and hard to change. Better: `Car(engine)`. Benefits are testability (inject mocks), maintainability and loose coupling, and flexibility (swap in `ElectricEngine`). The notebook's example is the web browser.
- **Composition vs Inheritance table:** has-a/can-do vs is-a; loose vs tight coupling; behaviour swappable at runtime vs fixed; black-box vs white-box reuse. **Composition over inheritance:** deep hierarchies are fragile, and inheritance can't easily combine unrelated behaviours. Inheritance is still the right tool for core types and contracts (ABCs). *Method forwarding* means delegating to a contained "pseudo-parent". Python and C++ have multiple inheritance; Java and C# don't.
- **Related patterns:** Factory Method is a specialisation of **Template Method** and can be a step inside one. It pairs with **Iterator**. Designs often evolve from Factory Method into Abstract Factory, Prototype or Builder. **Builder** builds complex objects step by step, while Abstract Factory returns the product immediately. **Prototype** clones objects (no inheritance, but complex initialisation). **Singleton** guarantees one instance with a global access point.
- Note: cells [3] and [18] (`import abc as my_factory; my_factory.`) are deliberate autocomplete demos and raise `SyntaxError` when run.

### 2.3 `sd-strategy.ipynb` – Behavioural pattern: Strategy
- **Behavioural patterns** deal with algorithms and how responsibilities are assigned between objects.
- **Strategy:** "define a family of algorithms, put each of them into a separate class, and make their objects interchangeable." The notebook says it is like a **Decorator** that changes the *guts* instead of the *skin*, and like a restricted **State**: strategies are independent and unaware of each other, while states may know about each other and change the context's state.
- Use case: a navigation app whose route planning grows from car to walking, public transport, cyclists and tourist attractions. The main class doubles in size with every new mode, every change risks breaking the others, and the team suffers merge conflicts.
- Solution: pull each algorithm into its own **Strategy** class. The **Context** holds a reference to a strategy and *delegates* to it. The **client** chooses the strategy and passes it in. The context only knows the generic interface. "Use Strategy when you have a lot of similar classes that only differ in the way they execute some behavior."
- Related patterns: **Bridge, State, Strategy** (and partly Adapter) all use composition but solve different problems; a pattern also communicates intent. **Command** turns an operation into an object (queue it, defer it, keep a history), while Strategy is different ways of doing the same thing. **Template Method** works through inheritance at class level, so it's static; Strategy works through composition at object level, so it can change at runtime. **State** is an extension of Strategy.
- Implementation: `Context(strategy)` with a `strategy` property and setter (swap at runtime), and `do_some_business_logic()` calling `self._strategy.do_algorithm([...])`. `Strategy(ABC)` has the abstract `do_algorithm`. `ConcreteStrategyA` returns `sorted`; `ConcreteStrategyB` returns `reversed(sorted)`. Output: `a,b,c,d,e`, then after swapping, `e,d,c,b,a`.

### 2.4 `sd-shipping-estimator.ipynb` – The lab
- **The app:** a Shipping Cost Estimator. One endpoint, `POST /estimate`. The input is `weight_kg` (number), `destination_zone` (`local|regional|international`) and `speed_tier` (`standard|express|overnight`). The output is `{cost, estimated_days, speed_tier}`. No auth, no persistence, no workflow.
- **Why these patterns:** speed tiers really do differ in how they calculate cost. The naive version is an `if/elif/elif` chain in the handler. Strategy replaces it with a common interface, `estimate(weight, zone) -> {cost, days}`, and one class per tier. The punchline: "What happens when the business adds a fourth speed tier next month? With if/elif you edit code that's already tested and deployed. With Strategy, you add one new class." That is **OCP**. The Factory is "given a speed-tier string, construct and return the right Strategy… a dict lookup… dressed as a proper class". **Patterns collaborate:** the Factory picks, the Strategy executes.
- **Structural patterns (Adapter, Facade, Decorator) are deliberately left out.** They earn their place when you wrap something that already exists and is awkward to use.
- **Infrastructure:** exactly two resources: Lambda plus an **HTTP API (not a REST API)**, because it is simpler and faster to deploy and the REST features aren't needed yet. The IAM role is **auto-generated by CDK**, which the notebook calls a big "aha" moment. Account and region are auto-discovered.
- **Pricing spec:** `cost = (base + weight_kg × per_kg) × zone_multiplier`.
  - STANDARD: base 5, per_kg 0.5, 5 days
  - EXPRESS: base 15, per_kg 1.0, 2 days
  - OVERNIGHT: base 40, per_kg 2.0, 1 day
  - Zone multipliers (from the code): local 1.0, regional 1.5, international 3.0
  - "Keep the math trivial – the pattern is the lesson."
- **Where validation happens (§3.2):** bad business input (for example a negative weight) is the **handler's** job and is caught *before* a strategy is chosen ("reject early, at the boundary"). An invalid speed tier is the **Factory's** concern. It isn't bad data; it means "I don't have a Strategy for this", which is a different kind of failure. Both return 400, but through different code paths.
- **Local testability (§3.3):** pure Python, pytest, no moto, runs in under a second. "That's what good separation of concerns buys you."
- **Build → Break → Defend** starts in Week 1 (§3.4).
- **Repo layout and commands:** `pytest test_shipping_estimator.py -v` (the `-v` flag lists each test with PASSED/FAILED instead of `.`/`F`/`s`; "All 6 tests should pass"), `cdk synth`, `cdk deploy`, `aws cloudformation describe-stacks ... --query "Stacks[0].Outputs"`, `export API_ENDPOINT=...`, then the happy-path curl (`weight 3, regional, express`).
- **§6 Break scenario:** `teleport` should return a 400 with `"Unsupported speed_tier 'teleport'. Supported values: ..."`. It is *not* a data-validation failure; the Factory is being asked for something it has no blueprint for, so it raises the distinct `UnsupportedSpeedTierError`. "Try sending a negative weight_kg and compare the error message."
- **§6.1 Status codes:** `curl -w "%{http_code}"`, `-o /dev/null`, `-i` (shows a status line such as `HTTP/2 400`). The body tells a human *what* went wrong. The status code tells programs, load balancers and dashboards *how to categorise* it.
- **§6.2 Load test:** there is no shared state, so concurrency can't cause races (unlike the double-decrement in Weeks 5 and 11). The test is purely about *capacity and observability*. The Lambda account concurrency ceiling is about 1000. 40 students × 20 requests ≈ 800 invocations, which costs fractions of a cent. The class bash script sends 20 requests each, with about 1 in 10 using `teleport`. **v2** adds the CloudWatch dashboard with two widgets. The stack is identified by name + account + region, not by which directory you deploy from. **`cdk deploy --hotswap`** doesn't help when you add a new resource such as a Dashboard; hotswap only covers things like Lambda code and config. 1,000 hits cost about **$0.0013**.
- **§7 Console tour:**
  - Lambda tabs: Code, Configuration → Permissions (the auto-generated role), Monitor, Test.
  - A Test event needs `{"body": "<escaped JSON string>"}`. The **body is a string**, not a nested object; API Gateway always passes the raw text, and the handler calls `json.loads` on it. Every other field can be left out, which shows the "thin handler" idea.
  - The console has an "API Gateway HTTP API" event template.
  - API Gateway lists the API under **HTTP APIs** → Routes → POST /estimate → integration. The API Gateway Monitor tab is a *different vantage point*: it includes requests that never reached the function.
  - `export FUNCTION_NAME=...`: `export` makes a variable visible to child processes, and it only lasts for that terminal tab.
  - "You cannot try all the above from your laptop! Why?" Consoles, IAM, CloudWatch metrics, real cold starts and real invocation counts only exist on the deployed infrastructure, which is the professor's (or your) real AWS account.
- **§8 Interview questions** are reproduced verbatim in section 5 below.
- **§9 Teardown:** there is nothing to capture first because there is no data. Lambda and HTTP API are pay-per-invocation with no idle charge (unlike NAT Gateways, Fargate and Aurora later on), so destroying is about tidiness, not cost. `cdk destroy`.
- **§10 Homework:** work in teams of two. *Each* student deploys their own infrastructure, runs the tests and writes a report with results and evidence. TAs interview you with the report in hand.

---

## 3. Architecture of the lab

```
                         HTTPS  POST /estimate  (JSON body)
 +------------------+   ------------------------------------>   +-------------------------------------+
 | Client           |                                            | Amazon API Gateway  (HTTP API, v2)   |
 | curl / test.sh / |   <------------------------------------    |  Api: ShippingEstimatorApi           |
 | load_test.py     |      {"statusCode","headers","body"}       |  Stage: $default (AutoDeploy=true)   |
 +------------------+        mapped to HTTP response             |  Route: "POST /estimate"             |
                                                                 |    AuthorizationType: NONE (public)  |
                                                                 |  Integration: AWS_PROXY,             |
                                                                 |    PayloadFormatVersion 2.0          |
                                                                 +------------------+------------------+
                                                                                    | lambda:InvokeFunction
                                     Resource-based policy (AWS::Lambda::Permission) | principal apigateway.amazonaws.com
                                     SourceArn arn:...:execute-api:us-east-1:<acct>:<apiId>/*/*/estimate
                                                                                    v
 +-------------------------------------------------------------------------------------------------------+
 | AWS Lambda  ShippingEstimatorFunction  (python3.10, 128 MB, timeout 10 s, handler handler.lambda_handler)|
 |   Execution role: ShippingEstimatorFunctionServiceRole  (trust: lambda.amazonaws.com,                   |
 |                   managed policy AWSLambdaBasicExecutionRole -> CloudWatch Logs only)                   |
 |                                                                                                         |
 |   handler.lambda_handler(event)                                                                         |
 |     1. json.loads(event["body"] or "{}")         -> 400 "Request body must be valid JSON"               |
 |     2. validate weight_kg (number, not bool, >0) -> 400 "weight_kg must be a positive number"           |
 |     3. validate destination_zone in VALID_ZONES  -> 400 "destination_zone must be one of: ..."          |
 |     4. ShippingStrategyFactory.get_strategy(tier) -- UnsupportedSpeedTierError -> 400 "Unsupported..."  |
 |     5. strategy.estimate(weight, zone)  (Standard / Express / Overnight)                                |
 |     6. 200 {speed_tier, destination_zone, weight_kg, cost, estimated_days}                              |
 +-------------------------------------------------+-----------------------------------------------------+
                                                   | logs (stdout) + built-in metrics
                                                   v
 +-------------------------------------------------------------------------------------------------------+
 | Amazon CloudWatch                                                                                       |
 |   Logs: /aws/lambda/<function-name>                                                                     |
 |   Dashboard "Info7375-Week1-ShippingEstimator":                                                         |
 |     Widget 1 "Lambda - invocations vs. errors"   left=Invocations (Sum), right=Errors (Sum), width 12  |
 |     Widget 2 "API Gateway - requests vs. latency" left=Count (Sum), right=Latency (Avg),   width 12    |
 +-------------------------------------------------------------------------------------------------------+

Deploy-time path: cdk synth -> CloudFormation template (cdk.out) -> lambda/ dir zipped as an asset ->
uploaded to the bootstrap bucket cdk-hnb659fds-assets-189541947550-us-east-1 -> CloudFormation creates the stack.
```

**CDK constructs → CloudFormation resources** (from the synthesized template):

| CDK code (stack.py) | CloudFormation resource(s) |
|---|---|
| `_lambda.Function("ShippingEstimatorFunction")` (L2) | `AWS::IAM::Role` ShippingEstimatorFunctionServiceRole88CC9958 (auto) + `AWS::Lambda::Function` ShippingEstimatorFunction50B4342F |
| `apigwv2.HttpApi("ShippingEstimatorApi")` (L2) | `AWS::ApiGatewayV2::Api` + `AWS::ApiGatewayV2::Stage` (`$default`, AutoDeploy) |
| `http_api.add_routes(... HttpLambdaIntegration("EstimatorIntegration", fn))` | `AWS::ApiGatewayV2::Integration` (AWS_PROXY, v2.0) + `AWS::ApiGatewayV2::Route` ("POST /estimate") + `AWS::Lambda::Permission` (auto) |
| `cloudwatch.Dashboard("EstimatorDashboard")` | `AWS::CloudWatch::Dashboard` |
| (automatic) | `AWS::CDK::Metadata` |
| `CfnOutput` ×3 | Outputs: `ApiEndpoint`, `FunctionName`, `DashboardUrl` |

That is 9 resources in the template. The deploy and destroy counters show **10/10** because CloudFormation also counts the stack itself (`AWS::CloudFormation::Stack`). This explains the report's "all 10 resources".

**IAM has two separate pieces, and this comes up a lot in vivas:**
1. **Execution role** (identity-based): what the *Lambda function* is allowed to do. The trust policy lets `lambda.amazonaws.com` call `sts:AssumeRole`. The policy is the AWS-managed `AWSLambdaBasicExecutionRole`, which allows `logs:CreateLogGroup`, `logs:CreateLogStream` and `logs:PutLogEvents`. Nothing else is needed because the function calls no AWS services.
2. **Resource-based policy** (`AWS::Lambda::Permission`): *who* is allowed to invoke the function. The principal is `apigateway.amazonaws.com`, with `SourceArn` scoped to this API ID and the `/estimate` path (`/*/*/estimate`, i.e. any stage and any method). `HttpLambdaIntegration` generates this automatically. Without it, API Gateway would get a permission error and return a 500.

---

## 4. Code walkthrough

### 4.1 `lambda/strategy.py` (Strategy pattern)
- `ZONE_MULTIPLIERS = {"local": 1.0, "regional": 1.5, "international": 3.0}` (lines 26–30). A flat multiplier, not a real geographic model.
- `class ShippingStrategy(ABC)` (line 33): the **Strategy interface**, with `@abstractmethod estimate(self, weight_kg, destination_zone)` that "Returns {"cost": float, "estimated_days": int}" (lines 36–39).
- Concrete strategies, each with class constants `BASE_RATE`, `PER_KG_RATE`, `ESTIMATED_DAYS` and its own `estimate()`:
  - `StandardShipping` (line 42): 5.00 / 0.50 / 5 days
  - `ExpressShipping` (line 53): 15.00 / 1.00 / 2 days
  - `OvernightShipping` (line 64): 40.00 / 2.00 / 1 day
  - Formula: `cost = (BASE_RATE + weight_kg * PER_KG_RATE) * zone_multiplier`, then `round(cost, 2)` (lines 49–50, 60–61, 71–72).
- **The duplication is deliberate** (docstring, lines 12–18). Moving the shared formula into the base class, with only the constants varying, would blend Strategy with **Template Method**. Keeping each strategy self-contained means you meet one pattern at a time.
- Strategies are stateless; the constants are class attributes.
- Who is the "Context"? There is no separate Context class. `lambda_handler` acts as the context and client: it holds the strategy returned by the factory and calls `strategy.estimate(...)` polymorphically (handler.py:55). Unlike the notebook's `Context`, there is no setter for swapping at runtime; a new strategy is chosen per request.

### 4.2 `lambda/factory.py` (Factory)
- `class UnsupportedSpeedTierError(ValueError)` (line 20). It is deliberately a different error type from "malformed data", so the handler can tell the two failures apart even though both become 400.
- `_STRATEGIES = {"standard": StandardShipping, "express": ExpressShipping, "overnight": OvernightShipping}` (lines 32–36). It is a **registry dict that maps to classes, not instances**.
- `class ShippingStrategyFactory` with `@staticmethod get_strategy(speed_tier)` (lines 39–49). It does `_STRATEGIES.get(speed_tier)`. If the result is `None`, it raises with the message `"Unsupported speed_tier '{}'. Supported values: {}"`, where the supported list is `sorted(_STRATEGIES.keys())`, giving "express, overnight, standard". Otherwise it returns `strategy_class()`, a **new instance per call**.
- Pattern classification: strictly this is a **Simple Factory / parameterised (registry) factory**, not the GoF *Factory Method*, because no subclass overrides a creation method. The notebook itself calls it "a small Factory… a dict lookup… dressed as a proper class". The client asks for a product by key and receives it through the abstract `ShippingStrategy` interface.
- Because the error message is derived from the registry, it updates automatically when a tier is added.

### 4.3 `lambda/handler.py` (thin Lambda adapter)
- `VALID_ZONES = {"local", "regional", "international"}` (line 15).
- `_response(status_code, body)` (lines 18–23) returns `{"statusCode", "headers": {"Content-Type": "application/json"}, "body": json.dumps(body)}`. This is the proxy-integration response shape; API Gateway turns it into the HTTP response.
- `lambda_handler(event, context)` (line 26):
  1. `json.loads(event.get("body") or "{}")`, catching `json.JSONDecodeError` → 400 "Request body must be valid JSON" (lines 27–30). A missing or empty body becomes `{}`, which then fails the weight check with a 400.
  2. Weight check (line 40): `not isinstance(weight_kg, (int, float)) or isinstance(weight_kg, bool) or weight_kg <= 0` → 400 "weight_kg must be a positive number". **The `bool` check matters because `bool` is a subclass of `int` in Python**, so `true` would otherwise count as weight 1. Strings ("heavy"), `null`, a missing value, 0 and negatives are all rejected.
  3. Zone check (line 42): `destination_zone not in VALID_ZONES` → 400 listing the sorted zones.
  4. Factory call in `try/except UnsupportedSpeedTierError` → 400 `str(e)` (lines 50–53).
  5. `result = strategy.estimate(...)` → 200 with `speed_tier, destination_zone, weight_kg, cost, estimated_days` (lines 55–62).
- The comment at line 39 states the rule: "400 errors are CALLER errors. 500 errors are SERVER errors."
- The handler reads only `body`. It never touches `requestContext`, headers or `isBase64Encoded`.

**Edge cases found by running the handler locally (good material for "can you break it further?"):**

| Input body | Result | Why |
|---|---|---|
| `null`, `[1,2]`, `5` (valid JSON that isn't an object) | **Unhandled `AttributeError` → Lambda error → API GW 500 "Internal Server Error"** | `json.loads` succeeds, but `.get` doesn't exist on None/list/int |
| `"destination_zone": ["local"]` | **Unhandled `TypeError: unhashable type` → 500** | membership test of a list in a set |
| `"speed_tier": ["express"]` | **Unhandled `TypeError` → 500** | `dict.get(list)` |
| `"weight_kg": NaN` / `Infinity` | **200** with `"cost": NaN` / `Infinity` (invalid JSON in the response) | Python's `json` accepts the NaN/Infinity literals; `nan <= 0` is False |
| `"weight_kg": 1e308`, overnight | 200, cost `Infinity` | float overflow; no upper bound on weight |
| missing `speed_tier` | 400 "Unsupported speed_tier 'None'…" | the factory handles `None` |
| `"Express"` (capitalised) | 400 | lookup is case-sensitive, with no normalisation |
| `"weight_kg": true` | 400 | the bool guard |
| `weight_kg: 0.001` | 200, cost 5.0 | base rate dominates; no minimum weight |
| empty body / no body | 400 weight error | `or "{}"` fallback |

The report's claim "no request produced an unhandled 500" is true **for the 5 scenarios tested**. It is not a guarantee for every input. Suggested fix: after parsing, check `isinstance(body, dict)` and return 400 otherwise; check `isinstance(speed_tier, str)` and `isinstance(destination_zone, str)`; reject non-finite numbers with `math.isfinite`; consider `json.loads(..., parse_constant=...)` to refuse NaN; add an upper weight limit; optionally wrap everything in a catch-all that logs and returns 500 with a generic message.

**Other design observations:**
- **Two sources of truth for zones:** `VALID_ZONES` (handler) and `ZONE_MULTIPLIERS` (strategy). Adding a zone means editing both. A strategy called directly with an unknown zone raises `KeyError`. A better design is `VALID_ZONES = set(ZONE_MULTIPLIERS)`.
- **Money as float:** `round(cost, 2)` on floats. Python uses round-half-to-even and binary floats (`round(2.675, 2) == 2.67`). Real pricing should use `Decimal`, which foreshadows the DynamoDB float rejection in later weeks.
- **New strategy instance per request:** cheap, because the classes are stateless. You could cache singletons; the notebook notes a factory "can return existing objects from a cache/pool".
- **Imports run at cold start:** `factory` and `strategy` are imported at module load (the Init phase), and warm invocations reuse them.
- **Dependency direction:** the handler depends on the concrete `ShippingStrategyFactory`, and the factory imports the concrete strategies. That's fine at this scale. Full DIP would inject the factory.

### 4.4 `test_shipping_estimator.py` (6 tests, pure Python)
- `sys.path.insert(0, .../lambda)` so it can import `factory` and `strategy` directly.
- Tests:
  1. `test_factory_returns_correct_strategy_type`: isinstance checks for all 3 tiers.
  2. `test_factory_rejects_unknown_tier`: `pytest.raises(UnsupportedSpeedTierError)` for "teleport".
  3. `test_standard_shipping_local_zone`: 10 kg → (5 + 5) × 1.0 = **10.00**, 5 days.
  4. `test_express_shipping_regional_zone`: 4 kg → (15 + 4) × 1.5 = **28.50**, 2 days.
  5. `test_overnight_shipping_international_zone`: 2 kg → (40 + 4) × 3.0 = **132.00**, 1 day.
  6. `test_same_weight_different_tiers_cost_differently`: same 5 kg local input; overnight costs more and is faster than standard. This test demonstrates *why* Strategy exists.
- **Not tested:** `handler.py` (validation paths, response shape), the zones-mismatch case, the edge cases above. A gotcha: the "thin handler" still contains logic (validation) that has no unit tests. It was only exercised live through `test.sh`.

### 4.5 `cdk/app.py`
- `cdk.App()`, then `ShippingEstimatorStack(app, "Week1ShippingEstimatorStack", env=cdk.Environment(account=try_get_context("account") or CDK_DEFAULT_ACCOUNT, region=try_get_context("region") or CDK_DEFAULT_REGION or "us-east-1"), description="Info7375 Week 1 - ...")`, then `app.synth()`.
- The account and region are auto-discovered from your active credentials, so the same code works for every student's account. `-c account=...` overrides it. Setting `env` makes the stack *environment-specific* rather than environment-agnostic.

### 4.6 `cdk/stack.py`
- `LAMBDA_DIR = os.path.join(os.path.dirname(__file__), "..", "lambda")` (line 31). The whole `lambda/` folder is zipped as the asset. In `cdk.out` the asset folder also contains `__pycache__` (built with cpython-313), which is harmless; Lambda's Python 3.10 ignores those files.
- `_lambda.Function` (lines 38–46): `Runtime.PYTHON_3_10`, `handler="handler.lambda_handler"` (module `handler.py`, function `lambda_handler`), `Code.from_asset(LAMBDA_DIR)`, `timeout=Duration.seconds(10)` (the Lambda default is 3 s), `memory_size=128` (the minimum; CPU scales with memory).
- `apigwv2.HttpApi` (lines 48–52), then `add_routes(path="/estimate", methods=[POST], integration=HttpLambdaIntegration("EstimatorIntegration", estimator_fn))` (lines 54–60).
- Outputs: `ApiEndpoint` = `{api_endpoint}/estimate`, and `FunctionName` (lines 62–63).
- The docstring explains HTTP API vs REST API: REST adds usage plans, request validators, WAF integration and so on, which aren't worth it here.
- Dashboard (lines 76–92): `dashboard_name="Info7375-Week1-ShippingEstimator"`. GraphWidget 1 plots `metric_invocations()` against `metric_errors()`. GraphWidget 2 plots `http_api.metric_count()` against `metric_latency()`. Each is 12 wide (the dashboard grid is 24 columns). The comment explains why the two vantage points are deliberately kept separate. The `DashboardUrl` output is built from `self.region`.
- Not configured: CORS, throttling, an authorizer, access logging, alarms, X-Ray, log retention (the Lambda log group defaults to never expiring), reserved concurrency, and widgets for the 4xx/5xx metrics.

### 4.7 `cdk/cdk.json`, `requirements.txt`
- `"app": "python app.py"` plus two feature flags: `@aws-cdk/aws-lambda:recognizeLayerVersion` and `@aws-cdk/core:checkSecretUsage`.
- `aws-cdk-lib>=2.150.0`, `constructs>=10,<11`.

### 4.8 `test.sh` (the student's live harness)
- Hard-coded `ENDPOINT="https://2d4qjqppl4.execute-api.us-east-1.amazonaws.com/estimate"`.
- A `run()` helper calls `curl -s -w "\nHTTP Status: %{http_code}\n" -X POST`.
- 3 happy paths: standard/local/5 kg; express/regional/4 kg; overnight/international/2 kg.
- 5 break cases: teleport; zone "mars"; weight -10; weight "heavy"; malformed JSON `{"weight_kg": 5, "destination_zone":`.
- Its echo labels ("Fig 8"–"Fig 15") follow the assignment's numbering, not the report's figure numbers (the report says so in its Figure 9 caption).

### 4.9 `load_test.py` (the student's Python load test, which replaced the class bash loop)
- `ThreadPoolExecutor(max_workers=12)`, `executor.map(send_single_request, range(120))`.
- Each request has a 10% chance of `teleport` (local zone, weight 1–15). Otherwise the tier and zone are random and the weight is uniform between 0.5 and 20.
- It uses `urllib.request.urlopen`, a new connection for every request (no keep-alive or connection reuse), and **no timeout**.
- Latency is measured around `urlopen`.
- **How the result codes work (important):**
  - `except urllib.error.HTTPError as e: return e.code, latency`. Any real HTTP error response, including a real 500, is recorded with its actual status and a non-zero latency.
  - `except Exception: return 500, 0`. **Any non-HTTP exception** (connection reset, URLError, SSL error, timeout) is recorded as the sentinel "500" with latency 0.
  - Stats: `status_500` counts `>= 500`; latencies with `lat > 0` are averaged, so the 4 failures are excluded from the latency figures.
- **This is a measurement bug:** client-side exceptions are mislabelled as server 500s, and the exception type is never logged. It is the root cause of the report's "4 Server Errors (500)". It also proves the report's explanation: a genuine HTTP 500 would have gone through the `HTTPError` branch with a real latency, so the four `(500, 0)` results *cannot* be HTTP responses. Fix: return e.g. `("CLIENT_EXC", type(e).__name__)` and log it.

---

## 5. Homework / assignment questions (verbatim) and answers

**Homework (sd-shipping-estimator §10):** "In teams of two, you *each* deploy your own infrastructure, run the tests in this notebook, and write a report with results *and* evidence included. TAs will interview you with your report in hand, next week."

**§8 Interview questions (verbatim):**

**Q1. "A new speed tier, `same_day`, needs to be added next month. Which files change? Which files do NOT change?"**
- *Report's answer (OCP paragraph, §6):* "Adding a new tier (e.g., DroneShipping) requires only adding a new subclass of ShippingStrategy and registering it in _STRATEGIES in factory.py. No existing pricing algorithms or request handlers need to be rewritten."
- *Model answer:*
  - **Change:** `strategy.py` (add `class SameDayShipping(ShippingStrategy)` with its own `estimate()`; it could also live in a new file), `factory.py` (one new line: `"same_day": SameDayShipping`), and `test_shipping_estimator.py` (new tests).
  - **No change:** `handler.py`, the other three strategy classes, `stack.py`, `app.py` and the infrastructure.
  - The error message's "Supported values" list updates by itself.
  - Redeploy with `cdk deploy`; because only Lambda code changed, `--hotswap` would work in dev.
  - Honest caveat: `factory.py` is still *modified* (the registry line), so OCP is not 100% met. Making it fully closed would need **self-registration** (a decorator such as `@register("same_day")`, or `ShippingStrategy.__init_subclass__` filling the registry), or auto-discovery through `ShippingStrategy.__subclasses__()` or a plugin entry point.

**Q2. "Why does `handler.py` validate `weight_kg`/`destination_zone` itself, but hand `speed_tier` off to the Factory instead of checking it directly?"**
- *Report:* the break-scenario table attributes each failure to the right component: the teleport case to "ShippingStrategyFactory (UnsupportedSpeedTierError)", and zone and weight to "handler.py Input Validator / Type & Range Validator", with malformed JSON to "handler.py JSON Decoder". There is no explicit prose answer.
- *Model answer:* They are different kinds of failure.
  - A bad weight or zone is **malformed data**. It's a boundary concern ("reject early") and is checked before any strategy is chosen.
  - An unknown tier is a **capability** failure: "I have no Strategy for this". The only component that knows which tiers exist is the Factory's registry. If the handler kept its own list of tiers, there would be two sources of truth, and adding a tier would mean editing the handler too, which breaks OCP.
  - The distinct exception type (`UnsupportedSpeedTierError`, a subclass of ValueError) keeps the two failure modes identifiable in logs and code, even though both map to HTTP 400.
  - Irony to admit if asked: zones *are* duplicated (`VALID_ZONES` vs `ZONE_MULTIPLIERS`).

**Q3. "What would the code look like *without* Strategy – a single function with an `if/elif` chain per speed tier? What specifically gets worse as more tiers are added?"**
- *Report:* no explicit answer beyond the OCP and separation-of-concerns paragraphs.
- *Model answer:* It would look like this:
  ```python
  def estimate(weight, zone, tier):
      m = ZONE_MULTIPLIERS[zone]
      if tier == "standard":   return {"cost": round((5 + weight*0.5)*m, 2), "estimated_days": 5}
      elif tier == "express":  return {"cost": round((15 + weight*1.0)*m, 2), "estimated_days": 2}
      elif tier == "overnight":return {"cost": round((40 + weight*2.0)*m, 2), "estimated_days": 1}
      else: raise ValueError(...)
  ```
  What gets worse as tiers are added:
  - Every new tier edits a function that is already tested and deployed, so there is regression risk in the existing tiers (this violates OCP).
  - The function and its cyclomatic complexity grow linearly.
  - Tier-specific rules (surcharges, cut-off times, weekend rules) get tangled together.
  - You can't unit-test or reason about one tier in isolation.
  - Merge conflicts appear when several developers touch the same function.
  - The list of valid tiers ends up implicit in branches, often duplicated elsewhere.
  - SRP is violated.
  - Honest trade-off: with three tiers that differ *only in constants*, a data table (`dict` of constants) is even simpler than Strategy. Strategy pays off once the *algorithms* differ structurally.

**Other open questions in the notebooks:**
- Factory notebook: "**What is the difference between a class method and a static method?**" (answer left blank) and "**Trivia: About ABC and Guido van Rossum.**" Answers are in section 7 (Q15, Q16).
- Course intro: "Design needs to be verified in production… **Why do you think?**" (Q1 in section 7).
- §7: "**You cannot try all the above from your laptop! Why do you think?**" (Q38).
- CDK: "DSL vs GPL for IaC… **What do you think?**" (section 2.1).

---

## 6. Report summary (every number and claim the TA might probe)

**§1 Executive Summary and Architecture (p.1):**
- Strategy: `StandardShipping`, `ExpressShipping`, `OvernightShipping` behind `ShippingStrategy`.
- Factory: `ShippingStrategyFactory` maps the tier string to a class.
- A "thin AWS Lambda adapter" behind an HTTP API, built with CDK (Python), monitored by a CloudWatch dashboard.
- **Figure 1** (architecture diagram): Client/Test Suite → HTTP POST /estimate → API Gateway HTTP API → "Proxy Event" → AWS Lambda Handler → "1. Validate Input" → Handler Schema Validation → "2. Request Tier" → ShippingStrategy Factory → "3. Instantiate" → ShippingStrategy Class → "4. Calculate" → Cost & Delivery Days → JSON Response back to the client. The "Observability" box shows API GW → CloudWatch Dashboard ("Metrics: Request Count, Latency") and Lambda → Dashboard ("Metrics: Invocations, Errors").

**§2 Infrastructure Deployment (pp.1–4):**
- **Figure 2:** CloudFormation console. `Week1ShippingEstimatorStack` **CREATE_COMPLETE**, created 2026-09-17 10:29:30 UTC-0400. The `CDKToolkit` (bootstrap) stack is CREATE_COMPLETE at 10:24:32 the same day. The Outputs tab shows 3 outputs: ApiEndpoint, DashboardUrl, FunctionName.
- **Figure 3:** `cdk deploy` trace.
  - The prompt "Stack includes security-sensitive updates and '--require-approval' is set to 'broadening'. Do you wish to deploy these changes? (y/n) y" appears because a new IAM role and a Lambda permission broaden access.
  - Progress goes 0/10 → 10/10, from REVIEW_IN_PROGRESS at 10:29:30 to the stack CREATE_COMPLETE at 10:31:52.
  - **Deployment time 37.03 s. Total time 187.67 s** (includes synth, asset publishing and the time waiting at the approval prompt).
  - Stack ARN `arn:aws:cloudformation:us-east-1:189541947550:stack/Week1ShippingEstimatorStack/31be93f0-b2a4-11f1-b747-0e6b23b2b0bb`.
  - Creation order: Role and Api first, then Stage, Function (with "Eventual consistency check initiated"), Dashboard, Permission, Integration, Route.
- **§2.2 Outputs:**
  - Endpoint `https://2d4qjqppl4.execute-api.us-east-1.amazonaws.com/estimate`
  - Function `Week1ShippingEstimatorSta-ShippingEstimatorFunctio-OI6CJNJKYH7w` (CloudFormation truncates the logical names and adds a random suffix)
  - Dashboard `Info7375-Week1-ShippingEstimator`
- **Figure 4:** API Gateway Routes. `ShippingEstimatorApi (2d4qjqppl4)`, route **POST /estimate (ID 8yjeer5)**, ARN `arn:aws:apigateway:us-east-1::/apis/2d4qjqppl4/routes/8yjeer5`. It shows "**No authorizer attached to this route**", which means the API is publicly open. Integration ID `nj1o7d6`.
- **Figure 5:** Lambda function overview. API Gateway is the trigger, Layers (0), "This function belongs to an application" (Week1ShippingEstimatorStack), last modified 37 minutes earlier.
- **Figure 6:** Lambda Monitor tab, 3 h window:
  - **Invocations sum 130**
  - **Duration min 1.05 ms / avg 1.822 ms / max 19.74 ms**
  - **Errors max 0**, success rate min **100%**
  - **Throttles max 0**
  - **Concurrent executions max 10**
  - Recursive invocations: no data
- **Figure 7:** the dashboard with both widgets.

**§3 Local tests (p.4), Figure 8:** `pytest week1-shipping-estimator/test_shipping_estimator.py -v` on win32, **Python 3.13.7, pytest 9.1.1**, plugin typeguard-2.13.3, rootdir `...\Week-1`. **6 passed in 0.20 s.** It ran "without AWS mocking frameworks or network access". Note the local Python is 3.13 while Lambda runs 3.10; it doesn't matter for this code, but it is a version mismatch.

**§4 Live verification and Break testing (pp.4–8):**
- **Figure 9** shows the `test.sh` source.
- **Figure 10:**
  - standard/local/5 kg → `cost 7.5, estimated_days 5`, HTTP 200 [(5 + 2.5) × 1.0]
  - express/regional/4 kg → `28.5, 2 days`, 200 [(15 + 4) × 1.5]
  - overnight/international/2 kg → `132.0, 1 day`, 200 [(40 + 4) × 3]
  - teleport → 400 `"Unsupported speed_tier 'teleport'. Supported values: express, overnight, standard"`
- **Figure 11:**
  - mars → 400 `"destination_zone must be one of: international, local, regional"`
  - -10 → 400 `"weight_kg must be a positive number"`
  - "heavy" → 400, same message
  - malformed JSON → 400 `"Request body must be valid JSON"`
- **Summary table**, component responsible for each case:
  1. Unsupported tier → `ShippingStrategyFactory (UnsupportedSpeedTierError)`
  2. Invalid zone → `handler.py Input Validator`
  3. Negative weight → `handler.py Type & Range Validator`
  4. Non-numeric weight → `handler.py Type & Range Validator`
  5. Malformed JSON → `handler.py JSON Decoder`
  - (The PDF table text wraps oddly, but this is the mapping.)
- Conclusion: "Every caller error returned a structured HTTP 400… no request produced an unhandled 500."

**§5 Load test (pp.8–9), Figure 12 (`python .\load_test.py`):**
- 12 worker threads, 120 mixed requests, about 90% valid and 10% teleport.
- **Total 120. Duration 3.14 s. 200 = 103. 400 = 13. "500" = 4. Avg latency 303.58 ms. Min 121.65 ms. Max 1829.55 ms.**
- Consistency checks:
  - 103 + 13 + 4 = 120.
  - Expected 400s ≈ 12 (10% of 120); 13 is within normal randomness. Some of the 4 failed requests might also have been teleport requests.
  - Throughput ≈ 120 / 3.14 ≈ **38 req/s**. Per thread ≈ 3.2 req/s ≈ 314 ms per request, which matches the 303 ms average latency (Little's-law-style check: 12 × 3.14 s / 0.304 s ≈ 124 ≈ 120).
- **The report's note on the 4 "500"s:** "exceptions caught locally by the Python urllib client under concurrent load (e.g. transient connection resets), not HTTP 500 responses actually returned by API Gateway or Lambda." CloudWatch shows zero Lambda errors.
  - Evidence available: Lambda Errors = 0, and the code path (latency 0 means it came from the generic `except Exception`).
  - Weakness: the exception type was **never logged**, so "connection resets" is a plausible guess, not a verified cause. Also, Lambda Errors = 0 alone doesn't rule out API Gateway 5xx (for example integration failures); the HTTP API `5xx` metric would be the direct check. The decisive argument is the code: a real 5xx is caught as `HTTPError` with its own code and a non-zero latency.

**§5.2 CloudWatch vantage points (p.9):**
- "The 8 test.sh requests plus 120 load-test requests sum to the ~129 total invocations." **Gotcha: 8 + 120 = 128, not 129.**
  - The dashboard axes top out at 129.
  - The Lambda Monitor (Figure 6) says **sum 130**.
  - Both dashboard graphs show an earlier data point of **1** (one earlier request, probably the first manual curl or warm-up, with **268 ms** API GW latency, likely a cold start) followed by a period with **129**. 1 + 129 = 130 matches the Monitor sum. So the 129 includes at least one invocation beyond the 128 scripted ones; possibly another manual request.
  - If the 4 failed load-test requests had never reached the server, you would expect about 124 server-side requests in that period. The higher count suggests some or all of them did reach Lambda and failed while the client was reading the response, or that there were extra manual invocations. This can't be settled from the evidence. Be honest about it.
- **Figure 13:** "Invocations climb to 129 while Errors stays flat at 0."
- **Figure 14:** "request Count climbs to 129 in step… latency peaking near 268 ms." Reading the graph: the latency line falls from about 268 ms (first data point, count 1) to about **29.2 ms** (the burst period average). The "climb" is really two 5-minute Sum data points joined by a line, not a cumulative counter.
- Claims:
  - **400s DO appear in API Gateway Count**, because API GW counts every HTTP transaction.
  - **400s do NOT appear in Lambda Errors**, which only counts unhandled exceptions or crashes. The handler caught everything and *returned* a 400, so the invocation succeeded from Lambda's point of view. The 4 client "500"s don't appear there either.
  - Note: the dashboard has no separate 4xx widget, so you can't *see* the count of 400s on it. You would add `http_api.metric_client_error()` / `metric_server_error()`, or look in the API GW Monitor/Metrics.

**§6 Insights (p.10):**
- Separation of concerns: domain logic is decoupled from transport, enabling local tests in milliseconds.
- OCP: the DroneShipping example (Q1).
- IaC: "Cloud resources, **IAM least-privilege roles**, route integrations, and metric dashboards are version-controlled, auditable, easily recreated or destroyed."
  - Probe: the role uses the AWS-managed `AWSLambdaBasicExecutionRole`, which grants log actions on `*` resources. It's minimal in *scope of actions* (logs only, nothing else), but not strictly least-privilege on *resources*. The invoke permission *is* tightly scoped by SourceArn.

**§7 Teardown, Figure 15:** `cdk destroy` → "Are you sure you want to delete: Week1ShippingEstimatorStack (y/n) y". From 12:03:12 pm to 12:03:33 pm (**about 21 s**), 10/10 DELETE_COMPLETE, then "Week1ShippingEstimatorStack: destroyed". Deletion order: Dashboard, Stage, Metadata, Permission, Route → Integration → Function, Api → IAM Role last, then the stack. CloudFormation deletes in reverse dependency order. Note: the CDKToolkit bootstrap stack, the S3 asset bucket and possibly the Lambda **log group** (created by Lambda at runtime, not by the stack) are left behind.

---

## 7. Likely TA viva questions with model answers

### A. Conceptual pattern questions

**1. Why must design be verified in production and not just on a laptop?**
Some phenomena don't exist locally. A local function call returns or throws immediately and deterministically. In the cloud you get network timeouts, partial failures (the server succeeds but the client never hears), duplicate delivery, cold starts, per-request cost and IAM denials. Structural design (SOLID, GoF) is best learned cheaply in isolation; systems design has to be validated on real infrastructure. In Week 1 itself, the vantage-point lesson (client "500"s vs Lambda Errors = 0), the concurrency of 10, cold-start latency and the IAM role auto-generation could only be seen after deploying.

**2. Define the Strategy pattern and map its roles onto your code.**
A family of interchangeable algorithms, each in its own class, behind a common interface.
- Strategy interface: `ShippingStrategy` (ABC with abstract `estimate`, strategy.py:33–39).
- Concrete strategies: `StandardShipping`, `ExpressShipping`, `OvernightShipping`.
- Context/client: `lambda_handler`, which holds the strategy and calls `strategy.estimate(weight_kg, destination_zone)` (handler.py:55) without knowing the concrete class.
- Selection is delegated to the factory.

**3. Define Factory and map it onto your code. Is it GoF Factory Method?**
`ShippingStrategyFactory.get_strategy(speed_tier)` (factory.py:39–49) looks up `_STRATEGIES` and returns a new instance, or raises `UnsupportedSpeedTierError`. Strictly it's a **Simple/parameterised Factory (registry)**. GoF Factory Method relies on **inheritance**, with subclasses overriding a creation method (`RoadLogistics.createTransport()` → Truck). A Factory Method version here would be an abstract `ShippingCreator.create_strategy()` with `StandardCreator`, `ExpressCreator` and so on, which is overkill when the choice is driven by a runtime string. The two share the important property: the client depends only on the abstract product, and creation lives in one place.

**4. Why use Strategy *and* Factory together? Aren't they alternatives?**
They do different jobs. The Factory decides *which* object to build (creational), and the Strategy decides *what* the calculation does (behavioural). Without the factory, the handler would need an if/elif to pick a strategy, which moves the conditional instead of removing it. With the factory, the only "conditional" left is one data-driven dict lookup.

**5. Factory Method vs Abstract Factory?**
- Factory Method: one product, inheritance, subclass overrides a method; lower abstraction.
- Abstract Factory: a family of related products that must be compatible (Modern chair + Modern sofa); composition, where a factory object is injected (DI); "factory of factories".
- Abstract Factory example in our domain: a `CarrierFactory` per carrier (UPS/FedEx) creating a matching `RateCalculator` + `LabelPrinter` + `Tracker`.

**6. Strategy vs State vs Template Method vs Command vs Decorator?**
- **State:** states may know about each other and switch the context's state. Strategies are independent and unaware of each other.
- **Template Method:** inheritance, class level, static. Strategy: composition, object level, swappable at runtime.
- **Command:** turns an operation into an object (queue it, undo it, log it, send it remotely). Strategy: different ways of doing the same thing.
- **Decorator:** changes the skin (wraps and adds behaviour). Strategy changes the guts.

**7. Why are the three `estimate()` bodies duplicated? Isn't that a DRY violation?**
It's deliberate (strategy.py docstring, lines 12–18). Moving the formula into the base class with per-subclass constants would turn it into **Template Method** (base defines the skeleton, subclasses fill in steps), and the lab wanted to introduce one pattern at a time. In production, since the tiers differ only in constants, a single parameterised class or a config table would be cleaner. Strategy really pays off when the algorithms differ structurally (for example overnight with a flat surcharge or a cut-off time).

**8. What is the Open/Closed Principle, and does your code fully satisfy it?**
Software entities should be open for extension and closed for modification. It's mostly satisfied: a new tier is a new class, with no change to the handler or the existing strategies. But `factory.py`'s `_STRATEGIES` dict must still be edited, so the factory isn't fully closed. Fixes: a registration decorator, `__init_subclass__` auto-registration, or discovery via `ShippingStrategy.__subclasses__()`. The trade-off is that implicit registration is "magic" and depends on import order.

**9. What is Dependency Injection, and where is it (or isn't it) used here?**
An object receives its dependencies from outside instead of constructing them (`Car(engine)` vs `Car()` building a V8Engine itself). The handler receives its strategy from the factory instead of constructing it, which is a form of inversion. But the handler *hard-codes* the factory class, and the factory imports the concrete strategies, so there's no constructor injection. For testability you could inject a factory or registry into the handler (for example `make_handler(factory)`), which would allow fake strategies in handler tests.

**10. Composition vs inheritance: which does your design use?**
Both. Inheritance defines the *contract* (`ShippingStrategy(ABC)` → concrete tiers, an is-a relationship). Composition/delegation is how the handler *uses* behaviour: it holds a strategy and delegates `estimate` to it (has-a/uses-a). That matches the notebook's guidance: inheritance for core types and contracts, composition for reusing and swapping behaviour.

**11. What does `ABC` + `@abstractmethod` actually enforce?**
You can't instantiate `ShippingStrategy` directly. A subclass that doesn't implement `estimate` raises `TypeError` *when you instantiate it* (not when the class is defined). It's a runtime contract, not static typing. Python also accepts duck typing; `typing.Protocol` is the structural alternative.

**12. Why does `UnsupportedSpeedTierError` subclass `ValueError`?**
Semantically it is an invalid value for an argument. Subclassing keeps it catchable by generic `except ValueError` code, while the specific type lets the handler (and logs) tell "no strategy for this" apart from other value errors. It makes the failure mode identifiable.

**13. Which SOLID principles show up here?**
- **SRP:** the handler translates HTTP ↔ Python, the factory chooses, the strategies calculate.
- **OCP:** add tiers without editing the handler.
- **LSP:** any `ShippingStrategy` can be substituted; all return `{cost, estimated_days}`.
- **ISP:** a single-method interface.
- **DIP:** partial. The handler depends on the abstraction `ShippingStrategy` for calculation, but on the concrete factory for creation.

**14. When would Strategy be overkill?**
When the variants are only data (constants). Then a dict like `{"standard": (5, 0.5, 5), ...}` is simpler. Also when there will only ever be one or two variants, or when the variation is trivial. Patterns add indirection, so use them when the variation is behavioural and expected to grow.

**15. (Notebook question) Class method vs static method?**
`@classmethod` receives the class (`cls`) as its first argument. It can read or modify class state and works polymorphically: called on a subclass, `cls` is that subclass. It's typically used for alternative constructors and factory methods, e.g. `Date.from_string()`. `@staticmethod` receives neither `self` nor `cls`; it's a plain function namespaced in the class. `ShippingStrategyFactory.get_strategy` is a `@staticmethod` because it only needs the module-level `_STRATEGIES`. If the registry were a class attribute and you wanted subclass factories with different registries, `@classmethod` would be better. Side note: `abstractclassmethod` and `abstractstaticmethod`, imported in the notebook, have been deprecated since Python 3.3; stack `@classmethod` with `@abstractmethod` instead.

**16. (Notebook trivia) ABC and Guido van Rossum?**
Abstract Base Classes were added to Python by **PEP 3119** (2007), authored by Guido van Rossum (Python's creator, former BDFL) and Talin, and shipped in Python 2.6/3.0 as the `abc` module (and `collections.abc`). They formalised "interfaces" in a duck-typed language without forcing inheritance (`register()` creates virtual subclasses).

### B. "Why did you do X?" / design decisions

**17. Why HTTP API instead of REST API?**
CDK's `HttpApi` is simpler, faster to deploy, cheaper (roughly $1.00 vs $3.50 per million requests in us-east-1) and has lower latency. The REST API extras (usage plans and API keys, request validators, WAF, caching, request/response mapping templates) weren't needed. If we later need per-client throttling, API keys, WAF or schema validation at the edge, we'd switch to REST API.

**18. Why is the handler "thin"?**
So that all the logic worth testing lives in plain Python modules with no AWS dependency. Those can be tested in milliseconds with pytest and no moto or credentials (6 tests in 0.20 s). The handler only converts the API Gateway event to a function call and back to a response. It also makes the logic portable: the same strategies could run in a container or a CLI tool.

**19. Why return 400 and not 500 for teleport?**
It's the caller's fault: the request is well-formed but asks for something unsupported. A 400 tells clients and monitoring "don't retry with the same input". A 500 would wrongly signal a server fault, trigger retries and page the on-call engineer, and a raw stack trace would leak internals.

**20. Why does the handler check `isinstance(weight_kg, bool)`?**
In Python `bool` is a subclass of `int`, so `isinstance(True, int)` is True and `{"weight_kg": true}` would be priced as 1 kg. The extra check rejects it.

**21. Why put the account and region in `env` with `CDK_DEFAULT_ACCOUNT` instead of hard-coding them?**
The artifact is shared with every student, each deploying to their own account. The CDK CLI sets `CDK_DEFAULT_*` from your active credentials. `try_get_context` allows overriding with `-c account=...`. The default region is us-east-1. An explicit env makes the stack environment-specific, which some features need, such as lookups and region-specific ARNs.

**22. Why a CloudWatch dashboard in CDK instead of the consoles' Monitor tabs?**
One shared, version-controlled URL that's ready before the load test, instead of jumping between two consoles. It deliberately keeps two widgets for two vantage points: Lambda (did the function run or error) and API Gateway (did the request arrive, and how long the full round trip took). It's IaC for observability too, recreated identically on every deploy.

**23. Why did you write `test.sh` and `load_test.py` instead of using the class bash loop?**
`test.sh` combines all 3 happy paths and all 5 break scenarios into one reproducible run that captures the evidence in one go. `load_test.py` uses threads (12 workers) for real concurrency (the bash loop is sequential), measures latency, and works natively on Windows without WSL. The trade-off is that it introduced the mislabelled "500" sentinel.

**24. Why 128 MB and a 10-second timeout?**
128 MB is the minimum and cheapest setting. The work is trivial (about 1.8 ms average duration), so more memory (and therefore more CPU) isn't needed. The 10 s timeout is generous versus the 3 s default; it's a safety margin for cold starts. The HTTP API's integration timeout is 30 s max, so the Lambda timeout should stay below it. For this workload 3 s would be fine too.

### C. "What happens if…?" / Break scenarios

**25. What happens if I POST `[1,2]` or `null` as the body?**
`json.loads` succeeds (valid JSON) but returns a list or None. `body.get` then raises `AttributeError`, which is unhandled. Lambda reports an error (the Errors metric increments) and API Gateway returns **500 `{"message":"Internal Server Error"}`**. A list as `destination_zone` or `speed_tier` gives `TypeError: unhashable`, also a 500. This is a real gap in "no unhandled 500s". Fix: `if not isinstance(body, dict): return 400`, plus type checks on the strings.

**26. What about `{"weight_kg": NaN}` or `Infinity`?**
Python's `json` accepts those non-standard literals. `nan <= 0` is False, so it passes validation and returns a **200 with `"cost": NaN`**, which isn't even valid JSON for most clients. `1e308` with overnight overflows to `Infinity`. Fix: `math.isfinite(weight_kg)`, an upper bound, or `parse_constant` to reject them.

**27. What if I send `"speed_tier": "Express"` or leave it out?**
400. The lookup is case-sensitive, and a missing tier becomes `None`, giving "Unsupported speed_tier 'None'". You could normalise with `.strip().lower()`, but the strictness is defensible.

**28. What if I send GET /estimate or POST /estimates?**
API Gateway has no matching route, so it returns **404 `{"message":"Not Found"}` without invoking Lambda**. This is the textbook case of the API GW vantage point seeing something the Lambda metrics never will (Count and 4xx increase, Invocations don't).

**29. What if the Lambda throws an unhandled exception or times out?**
The Lambda Errors metric increments (or Duration hits 10 s for a timeout). API Gateway returns a 500 (for an integration timeout it can be a 503/504-class error). The caller gets a generic message, and the stack trace goes only to CloudWatch Logs.

**30. What happens if the `AWS::Lambda::Permission` is removed?**
API Gateway can no longer invoke the function. Requests fail with a 500 at the API layer, Lambda Invocations stay at 0, and the Lambda Errors metric doesn't move. You'd diagnose it with API GW access logs or metrics, which is another vantage-point lesson.

**31. What if 10,000 people hit it at once?**
There's no shared state, so correctness is fine. Capacity limits:
- Lambda account concurrency. The notebook says 1000. New accounts can have lower quotas; check with `aws lambda get-account-settings`. Note our Monitor showed concurrent executions max 10 with Throttles 0.
- Concurrency ≈ RPS × duration. With about 2 ms per invocation, one environment can handle hundreds of RPS, so 1000 concurrency covers a huge load.
- The HTTP API account throttle defaults to 10,000 RPS steady with a 5,000 burst per region.
- Above those limits you get 429s and Lambda throttles.
- Cost scales linearly and there's no auth, so an open endpoint is a denial-of-wallet risk. Mitigations: route throttling, an authorizer, WAF (that would need a REST API or CloudFront), and reserved concurrency as a cap.

**32. What happens on a cold start, and where did you see it?**
Lambda creates a new execution environment: it downloads the code, starts the Python runtime and runs module-level imports (`factory`, `strategy`). That's the Init phase, reported separately as "Init Duration" in the logs, not in the Duration metric. The first invocations are slower. Evidence: the first dashboard data point had about **268 ms** API GW latency against about 29 ms average during the burst; Lambda max Duration was **19.74 ms** against a 1.82 ms average; the client-side max latency was **1829.55 ms**, plausibly due to several concurrent cold starts (up to 10 new environments) plus fresh TCP/TLS handshakes. That's not proven without the per-request logs.

**33. If you change only `strategy.py`, how do you redeploy fastest?**
`cdk deploy --hotswap` updates the Lambda code directly through the API and skips CloudFormation. It's for development only, since it causes drift. It doesn't help for new resources such as the Dashboard (the notebook's v2 note), where CDK falls back to a full deploy. A full `cdk deploy` here is still quick (37 s).

### D. AWS and CDK specifics

**34. Walk me through what happens on `cdk deploy`.**
1. `cdk.json` tells the CLI to run `python app.py`.
2. The App builds the construct tree and synthesizes a CloudFormation template plus asset manifest into `cdk.out`.
3. The `lambda/` dir is zipped and uploaded to the bootstrap bucket `cdk-hnb659fds-assets-<acct>-<region>`, keyed by its hash.
4. The CLI shows the security diff: IAM changes "broadening" permissions require approval (`--require-approval broadening` by default). We answered `y`.
5. CloudFormation creates the resources in dependency order: Role → Function; Api → Stage/Integration/Route; Permission; Dashboard.
6. Outputs are printed.
- Measured: 37.03 s deployment, 187.67 s total.

**35. What is `cdk bootstrap` and why is it needed?**
It's a one-time setup per account/region. It creates the **CDKToolkit** CloudFormation stack: the S3 bucket for file assets (our Lambda zip), an ECR repo for image assets, and IAM roles that the CLI and CloudFormation assume to publish and deploy. It also creates the `BootstrapVersion` SSM parameter, which our template checks through the `BootstrapVersion` parameter. In Figure 2, the CDKToolkit stack was created at 10:24:32, five minutes before our stack.

**36. Explain L1 / L2 / L3 constructs, with examples from your stack.**
- L1 = `Cfn*` one-to-one CloudFormation resources (e.g. `CfnFunction`).
- L2 = intent-based with defaults and helpers. We used only L2: `_lambda.Function` (auto-creates the IAM role, `metric_invocations()`), `HttpApi` (auto `$default` stage), `HttpLambdaIntegration` (auto permission), `Dashboard`/`GraphWidget`.
- L3 = patterns combining resources (e.g. `LambdaRestApi`, `ApplicationLoadBalancedFargateService`).

**37. What IAM did CDK generate, and what does each piece do?**
(See section 3.)
- (a) `ShippingEstimatorFunctionServiceRole`: trust `lambda.amazonaws.com`, managed policy `AWSLambdaBasicExecutionRole` (CloudWatch Logs create/put), so the function can write its logs. It has no other permissions because it calls no AWS APIs.
- (b) `AWS::Lambda::Permission`: a resource-based policy that lets `apigateway.amazonaws.com` invoke the function, only from `execute-api:us-east-1:189541947550:<apiId>/*/*/estimate`.
- The execution role is what Lambda can *do*. The resource policy is *who can call* Lambda. We wrote zero policy JSON.

**38. (Notebook) "You cannot try all the above from your laptop – why?"**
The Lambda/API Gateway consoles, the auto-generated IAM role, real invocation metrics, throttles and cold starts only exist on the deployed infrastructure in a real AWS account. Specifically, in class it was the professor's account, which students can't open in the console. Locally there's no API Gateway, no IAM, no CloudWatch.

**39. What does the API Gateway event look like, and why is `body` a string?**
HTTP API payload v2.0 has `version`, `routeKey` ("POST /estimate"), `rawPath`, `headers`, `requestContext` (http method, sourceIp, requestId…), `body` (a raw *string*), and `isBase64Encoded`. HTTP bodies are bytes or text regardless of content type, so API GW forwards text and the handler must `json.loads` it. In the console Test tab you must therefore use `{"body": "{\"weight_kg\": 3, ...}"}`, with the body as an escaped string, not a nested object. Caveat: our handler ignores `isBase64Encoded`; a base64-encoded body (binary/unknown content types) would fail to parse and return a 400.

**40. Where did the HTTP status code come from? Who decided 400?**
Our Lambda returned `{"statusCode": 400, "headers": {...}, "body": "..."}` through `_response`. With AWS_PROXY integration, API Gateway maps `statusCode` to the HTTP status and `body` to the payload. A status code and a body answer different questions: machines categorise by code, humans read the message.

**41. What is left behind after `cdk destroy`?**
- The CDKToolkit bootstrap stack and its S3 asset bucket (and the uploaded asset zips).
- Likely the Lambda's CloudWatch **log group** `/aws/lambda/<fn>`, because Lambda creates it at runtime outside the stack, with infinite retention by default.
- Metric data (which expires on its own).
- The professor's general complaint: stateful resources like S3 buckets are retained unless you set `RemovalPolicy.DESTROY`. Our stack had no stateful resources.

**42. How much did this cost?**
Close to $0. HTTP API is about $1 per million requests and Lambda $0.20 per million plus GB-seconds (128 MB × ~2 ms is negligible), and both fall within the free tier. The notebook estimates 1,000 hits ≈ $0.0013. Our ~130 invocations cost a fraction of a cent. There's no idle cost (unlike NAT/Fargate/Aurora later), so teardown is about tidiness.

**43. Is your API secure?**
No authentication: "No authorizer attached to this route" (Figure 4), AuthorizationType NONE, and the URL is in the report. No route throttling, no CORS config, no WAF. Acceptable for a stateless demo with negligible cost per call, but not production. Improvements: a JWT/Lambda authorizer or IAM auth, stage/route throttling, API keys/usage plans (REST API), CloudFront + WAF, a reserved-concurrency cap, and budget alarms.

### E. Report-number and evidence questions

**44. Your load test says 4 "Server Errors (500)". Were there server errors?**
No. In `load_test.py`, real HTTP errors are caught by `except urllib.error.HTTPError` and recorded with their real code and real latency. The `(500, 0)` tuple is only produced by the generic `except Exception`, i.e. client-side failures such as connection resets, DNS/SSL errors or URLError. The server side confirms it: Lambda Errors = 0 and the success rate is 100%. Admit the weakness: I didn't log the exception type, so "connection reset" is an inference, and labelling client exceptions as 500 is a measurement bug I would fix. The direct server-side check for API GW 5xx would be the HTTP API `5xx` metric.

**45. 8 + 120 = 128, but you report ~129 invocations, and Figure 6 says 130. Explain.**
- The dashboard has an earlier data point of 1 request (≈268 ms latency, likely a cold-start manual curl), then the burst period shows 129. 1 + 129 = 130 matches the Lambda Monitor sum.
- So there were at least one or two invocations beyond the 128 scripted requests: manual curls or a console test.
- Also, if the 4 failed load-test requests had never reached Lambda, you'd expect fewer than 128. The counts suggest they reached the server and the failure happened while reading the response, or that more manual requests were made.
- The "~" in the report acknowledges imprecision; I'd correct the arithmetic to "128 scripted + manual requests".
- CloudWatch graph points are 5-minute Sums, so the line "climbing to 129" is two data points joined, not a cumulative counter.

**46. Client average latency was 303.58 ms, but API GW latency was ~29 ms and Lambda duration ~1.8 ms. Where did the other ~270 ms go?**
- Lambda Duration (≈1.8 ms) is only our handler code.
- API GW Latency (≈29 ms average in the burst) adds API Gateway processing and integration overhead.
- Client latency adds DNS, a **new TCP and TLS handshake for every request** (urllib without connection reuse), the internet round trip from the client to us-east-1, Python thread contention (GIL) on the client, and occasional cold starts.
- The gap shows why you measure from several vantage points. A client with keep-alive (for example a `requests.Session`) would cut it a lot.

**47. Why did Lambda show max 10 concurrent executions with 12 client threads?**
Concurrency ≈ arrival rate × duration. Each invocation takes about 2 ms, but each client thread spends about 300 ms on the network per request, so at any moment only some threads have a request "inside" Lambda. Lambda reuses warm environments when they're free. 10 is just the peak number of environments that happened to be needed (and created, i.e. cold-started). Throttles were 0, so no limit was hit. (If the account's concurrency quota were 10, more than that would show as throttles/429s. None were seen.)

**48. What was your throughput, and is that a Lambda limit?**
120 requests in 3.14 s ≈ 38 req/s. It's limited by the **client** (12 threads × ~300 ms per request), not by AWS. Lambda and API Gateway were nowhere near their limits. To find the real ceiling, you'd use more threads/async, connection reuse, or a tool like Artillery/k6, and run from inside AWS to remove internet latency.

**49. Your report says "IAM least-privilege roles." Is that accurate?**
Partly. The role only has logging actions (minimal *actions*; no DynamoDB, S3 or other access), and the invoke permission is scoped to our API and route via SourceArn. But `AWSLambdaBasicExecutionRole` is an AWS-managed policy allowing log actions on `*` resources, not scoped to our log group. Strict least-privilege would use an inline policy limited to `arn:aws:logs:us-east-1:<acct>:log-group:/aws/lambda/<fn>:*`.

**50. Your pytest only covers Strategy/Factory. How do you know the handler validation works?**
It was verified live through `test.sh` (5 break scenarios → 400 with the expected messages) and the load test (13 × 400). The handler has no unit tests, and that gap is exactly why the non-object-JSON/NaN/list edge cases weren't caught. I'd add handler tests that call `lambda_handler({"body": ...}, None)` directly. That needs no AWS either, because the handler is a plain function.

**51. You ran tests on Python 3.13.7 but Lambda runs python3.10. Any risk?**
For this code, no: no 3.11+ features (no `match`, no `ExceptionGroup`, no `tomllib`, no new typing syntax). In general it's a real risk, since tests should run on the same version as production. Fix: pin the local venv to 3.10, or upgrade the Lambda runtime (`Runtime.PYTHON_3_12`/`3_13`). Older runtimes also reach end-of-support over time, so the runtime should be kept current.

**52. Which numbers prove the patterns worked in production?**
Same weight and zone, different tiers, different results from the same code path: 5 kg local standard = 7.5/5 days; express 4 kg regional = 28.5/2 days; overnight 2 kg international = 132.0/1 day. These match the local unit tests (28.50 and 132.00 are identical) and the hand calculation. The handler had no tier-specific code, and the only thing that changed was which Strategy object the Factory returned.

### F. Gotcha / follow-ups

**53. Is the strategy chosen per request or per container? Is there shared state?**
Per request. `get_strategy` creates a new instance each time. The strategy classes are stateless (constants only), so even sharing an instance across concurrent requests would be safe. Each Lambda environment handles one request at a time anyway. No shared mutable state means no race conditions, which is why the load test is about capacity, not correctness.

**54. If you needed tier pricing to change without redeploying, what would you do?**
Move the constants into configuration: environment variables, SSM Parameter Store/AppConfig, or a DynamoDB table, with a cached read at cold start. The Strategy structure stays the same; only the source of the constants changes. Trade-off: you add a runtime dependency, latency and IAM permissions, and you lose pure-local testability unless that configuration is injected.

**55. What does the Errors metric count, exactly?**
Invocations that ended in a function error: an unhandled exception, a timeout, or a runtime crash/out-of-memory. A handled exception that *returns* a 400/500 dict is a successful invocation. That's why the 13 × 400 don't appear there. Throttled requests are counted separately in Throttles, not in Errors or Invocations.

**56. How would you see the number of 400s on your dashboard?**
Add `http_api.metric_client_error()` (4xx) and `metric_server_error()` (5xx) to the API GW widget. Or, for application-level detail, emit a custom metric or structured log (EMF) from the handler per error type (validation vs unsupported tier), and add CloudWatch alarms on 5xx > 0.

**57. Why does deletion order go Route/Permission/Stage first and the IAM Role last?**
CloudFormation deletes in reverse dependency order. The Route depends on the Integration, which depends on the Function, which depends on the Role. Deleting the Role first would break the function. Destroy took about 21 s (12:03:12 → 12:03:33).

**58. Could a client tell the difference between your Factory's 400 and the handler's 400 without reading the text?**
No. Both are HTTP 400 with an `error` string. The distinction exists in the code (different exception and code path), not in the API contract. Improvement: add a machine-readable error code, e.g. `{"error_code": "UNSUPPORTED_SPEED_TIER", ...}` vs `"INVALID_INPUT"`, or use 422 for semantic validation. Keep it 4xx either way.

**59. Where would this Week 1 code go next in the course?**
The Week 4 `ShippingService` (a real microservice), then the Week 11 SAGA where `OrderService` coordinates shipping, inventory and payment. The habits that carry over are thin handlers, validation at the boundary, local tests for the business logic, IaC, status-code discipline, and observing from several vantage points.

---

## 8. Quick-reference cheat sheet

- **Formula:** `(base + kg × per_kg) × zone`. Standard 5/0.5/5d, Express 15/1.0/2d, Overnight 40/2.0/1d. Zones: local 1.0, regional 1.5, international 3.0.
- **Classes/functions:** `ShippingStrategy` (strategy.py:33), `StandardShipping` :42, `ExpressShipping` :53, `OvernightShipping` :64, `ZONE_MULTIPLIERS` :26; `UnsupportedSpeedTierError(ValueError)` (factory.py:20), `_STRATEGIES` :32, `ShippingStrategyFactory.get_strategy` (@staticmethod) :39–49; `VALID_ZONES` (handler.py:15), `_response` :18, `lambda_handler` :26, weight check :40, zone check :42, factory try/except :50–53, `estimate` call :55.
- **Lambda:** python3.10, 128 MB, 10 s, `handler.lambda_handler`, asset = `../lambda`.
- **API:** HTTP API `2d4qjqppl4`, route `POST /estimate` (ID 8yjeer5), `$default` stage with auto-deploy, AWS_PROXY, payload v2.0, no auth.
- **Outputs:** ApiEndpoint, FunctionName (`Week1ShippingEstimatorSta-ShippingEstimatorFunctio-OI6CJNJKYH7w`), DashboardUrl. Dashboard: `Info7375-Week1-ShippingEstimator`.
- **Deploy:** 10/10 CREATE_COMPLETE, 37.03 s deploy / 187.67 s total, 2026-09-17 10:29:30–10:31:52 (UTC-4). **Destroy:** 10/10 at 12:03:12–12:03:33.
- **pytest:** 6 passed in 0.20 s (Python 3.13.7, pytest 9.1.1).
- **Live tests:** 7.5 / 28.5 / 132.0 → 200; 5 break cases → 400.
- **Load test:** 120 requests, 12 threads, 3.14 s, 103 × 200, 13 × 400, 4 client exceptions (labelled 500), latency avg 303.58 / min 121.65 / max 1829.55 ms, ≈38 req/s.
- **CloudWatch:** Lambda Invocations sum 130 (dashboard peak 129), Errors 0, success rate 100%, Throttles 0, max concurrency 10, Duration min 1.05 / avg 1.822 / max 19.74 ms; API GW count 129, latency from ~268 ms (first point) to ~29.2 ms.


---

<a id="week-2"></a>

# INFO 7375 Week 2 Viva Prep: Persistence, Singleton, Mediator, Repository, CAP/PACELC

Source folder: `C:\Users\Rutuja\Desktop\System-Designs\Week-2\`
Everything here was read directly from the files. Where something can't be verified, the notes say so.

---

## 0. READ FIRST: two reports that don't agree

There are **two different reports** in the folder, and their numbers don't match:

| | `Week2_Shipping_Estimator_Report.pdf` (10 pages) | `Week2_Shipping_Estimator_Report.md` |
|---|---|---|
| Author / partner | **Vasu Vinodbhai Bhut** (NUID 002059499, bhut.v@northeastern.edu, AWS acct 189541947550) / teammate **Wan Lin Yang** (acct 265779924374) | "Rutuja" / partner "Lin" |
| pytest | 14 passed in **14.34s** (screenshot) | 14 passed in **0.85s** (no screenshot) |
| Load test (vs `t4au21smqf`) | 120 req, **3.07s**, **94** ok / **13** 400 / **13** 500, avg **298.91 ms**, min **111.56**, max **1824.55** | 120 req, **5.36s**, **107** / **10** / **3**, avg **488.92**, min **256.01**, max **2290.95** |
| Break 3 latency claim | client durations ~131–155 ms for all GETs | "~40 ms vs ~245 ms" (these are the **professor's** numbers from the break notebook, not the student's) |
| Consistency benchmark | Yes (Sec 6.1, real numbers) | Not included |

**The PDF looks like the submitted deliverable.** It has screenshots behind every number and the user's own email. The `.md` reads like an earlier or parallel draft (possibly a classmate's on the same machine; git user is "Rutuja") with numbers that have no screenshots behind them. **In the viva, quote PDF numbers only.** If the TA has the MD, be ready to explain it.

---

## 1. Topic overview and learning objectives

Week 1 was a **stateless** Lambda: Strategy + Factory computed a shipping cost and forgot everything. Week 2 **adds persistence (state)**, which brings in the hard parts of distributed systems.

Learning objectives:
1. **Creational pattern: Singleton.** One instance plus a global access point. Python versions: `__new__` with double-checked locking, and Borg/Monostate.
2. **Behavioral pattern: Mediator.** Components talk only through a mediator, which reduces N-to-N coupling. The notebook treats it as a synonym for the "Controller" in MVC and even "Repository".
3. **Repository pattern** (the notebook also calls it a "Data Access layer" and, loosely, "Memento"). One class owns all DB access.
4. **Distributed data theory:** ACID vs BASE, the CAP theorem stated precisely (Gilbert & Lynch), **PACELC**, latency vs throughput (batching), DynamoDB's real consistency modes, the 2x RCU cost of strong reads, replication vs partitioning, eleven nines of durability, and hardware failure rates.
5. **Production discipline:** unit tests with `moto`, then `cdk synth`/`deploy`, a happy-path round-trip check, a real-AWS measurement (`compare_read_consistency.py`), deliberate **break scenarios** (400/404/500), forensics with CloudWatch Logs and dashboard, a partner load test, a cost estimate, a cost alarm, and `cdk destroy`.

Key recurring themes the professor stresses:
- "Client sees nothing, logs are where the truth lives."
- "Error" as a business concept is not the same as "Errors" as an AWS metric.
- "Know what your mock does and does not reproduce."
- "A design choice that's correct for production can create friction for testing."

---

## 2. Concepts taught in each notebook

### 2.1 `sd-singleton.ipynb` (Creational patterns)
- **Definition:** a class with exactly one instance plus a global access point. It solves two problems at once (single instance and global access), so it **violates the Single Responsibility Principle**.
- **Use case:** controlling access to a shared resource such as a DB or a file.
- **Generic recipe:** make the constructor private, then add a static creation method that builds the object once, caches it in a static field, and returns the cached copy afterwards.
- **Implementation 1 (`__new__` + `threading.Lock`, double-checked locking):**
  - `__instance = None` and `__lock = threading.Lock()` are class attributes. Both names are mangled to `_Singleton__instance`.
  - `__new__` checks `if cls.__instance is None`, then takes the lock, then checks again before calling `super().__new__`. The second check handles the race where two threads both pass the first check.
  - Because Python **always calls `__init__` after `__new__`**, the class keeps an `__initialized` flag so the second construction doesn't overwrite state.
  - Demo: `Singleton('Redis')` then `Singleton('Postgres')` prints "Object is already initialized so returning...". Both have the same `id()`, and `db_name` stays `'Redis'`.
- **Implementation 2 (Borg / Monostate):** `_shared_state = {}` is a class dict, and every instance sets `self.__dict__ = self._shared_state`. There are many objects with different identities but one shared state.
  - Demo: the first print shows HTTP only; the second shows HTTP + SNMP.
  - **Subtle detail (gotcha):** the subclass `Singleton(Borg).__init__` never calls `super().__init__()`, so `self.__dict__` is never actually rebound. The demo works only because `__str__` prints the class-level `_shared_state`.
- **Singleton vs Borg:** Singleton gives same identity, one object. Borg gives shared state with many identities.
- **Python idiom:** a module is itself a singleton, because `sys.modules` caches it. **This is exactly the kind of Singleton used in the lab (`repository._table`).**
- Downsides worth knowing: hidden global state, hard to test or mock (shown in this lab), concurrency issues, and SRP violation.

### 2.2 `sd-mediator.ipynb` (Behavioral patterns)
- **Definition:** "lets you reduce chaotic dependencies between objects… restricts direct communications… forces them to collaborate only via a mediator object." Also known as Intermediary or Controller (the notebook also says "Repository").
- **Use case:** a customer-profile dialog. For example, the "I have a dog" checkbox reveals the dog-name field, and Submit validates every field. Without a mediator, every UI element is coupled to the others and can't be reused.
- **Solution:** components only notify the mediator (the dialog); the mediator routes calls. You can extract a common mediator interface with `notify()` for even looser coupling.
- **Analogy:** pilots talk to the **air traffic control tower**, not to each other. The tower only enforces constraints in the terminal area.
- **MVC:** the mediator is the Controller.
- **Code:**
  - `Mediator(ABC)` with `notify(sender, event)`.
  - `ConcreteMediator(component1, component2)` wires itself into each component's `.mediator`.
  - On event "A" it calls `component2.do_c()`. On "D" it calls `component1.do_b()` and then `component2.do_c()`. Events "B" and "C" are ignored.
  - `BaseComponent` stores the mediator through a property and setter. `Component1.do_a/do_b` and `Component2.do_c/do_d` each call `self.mediator.notify(self, "X")`.
  - Output: `c1.do_a()` gives "Component 1 does A" then "Mediator reacts on A" then "Component 2 does C". `c2.do_d()` gives D, then B, then C.
- **Trade-off:** the mediator can turn into a "God object". Coupling is centralized rather than removed.
- **How it maps to the lab (not explicitly coded as a Mediator class):** `handler.py` behaves like a mediator/controller. `strategy.py`, `factory.py` and `repository.py` never import each other (factory imports strategy only to build it). The handler alone coordinates Factory, then Strategy, then Repository, then the HTTP response. API Gateway also mediates between clients and the Lambda.

### 2.3 `sd-persistance.ipynb` (main theory lecture, 17 Sep 2026)
Sections: CAP, BASE, PACELC, latency vs throughput, DynamoDB, code repo, unit tests, deploy, under-the-hood durability, conclusion, and Appendix A (eleven nines).

- **History:** a single machine has one clock, one disk and one lock manager, so ACID is solvable. Web scale means many machines, and the network between them can fail.
- **CAP:** Brewer's conjecture (2000), proved by Gilbert & Lynch (MIT, 2002).
  - **C = linearizability.** Every read sees the most recent write or gets an error. This is not the "C" in ACID.
  - **A:** every non-failing node returns a non-error response, even if the data is stale.
  - **P:** the system keeps working despite dropped or delayed messages.
  - **The misconception:** "pick 2 of 3" is misleading. P is not optional because networks fail. The real choice is C vs A **only during a partition**. Without a partition, a system can have both.
  - Under Gilbert & Lynch's strict definition, many leader/follower databases are "unavailable" during a partition.
- **Two-node demo (`Node`, `DistributedStore`):**
  - `write()` bumps a version and writes to A, and to B only if not partitioned.
  - `read_AP_style` always reads B, so it can be stale. `read_CP_style` raises `RuntimeError("Refusing to answer - nodes disagree during partition")` if A != B.
  - Run: before the partition both return `(49.99, 1)`. During the partition the write of 59.99 reaches A only. AP returns stale `(49.99, 1)`; CP refuses.
  - Moral: a stale cart is annoying; a cart that won't load is worse.
- **BASE** = Basically Available, Soft state, Eventually consistent. The Amazon Dynamo paper (2007) is the ancestor of DynamoDB, built to keep the shopping cart available.
- **PACELC** (Daniel Abadi): **if P, choose A or C; Else, choose L or C.** CAP is silent when nothing is broken, and PACELC names the trade-off in normal operation.
  - In this code, `QuoteRepository.get()` (eventual) chooses **L**, and `get_strongly_consistent()` (`ConsistentRead=True`) chooses **C**.
  - Neither involves a partition. A system can be "CP" and still choose low latency the rest of the time.
- **Latency vs throughput (batching demo):** a 5 ms simulated round trip and 100 items.
  - One at a time: 0.618 s, 162 items/s. Batched by 25: 0.025 s, 3987 items/s.
  - The "confirmed" markdown shows 0.512 s / 195 vs 0.020 s / 4912. That's **~25x**, because 4 round trips replace 100.
  - Cost: an item that arrives just after a batch closes waits longer, so per-item latency rises. This mirrors Week 5's `AnalyticsConsumer`/Kinesis `put_records()`.
  - **Batching is NOT PACELC.** There is no "C" involved. Latency is the shared "currency", spent on different things.
- **DynamoDB:**
  - Fully managed, serverless NoSQL with single-digit-ms latency, flexible schema, Global Tables (multi-region, multi-active, 99.999%), and DAX for microseconds.
  - Core concepts: Table, Item, Attribute, Primary Key (determines partitioning).
  - **Sacrifices:** rigid queries (you must know the partition key; no SUM/AVG/COUNT; sorting only by the sort key; new access patterns need a GSI), a **400 KB item limit** (MongoDB allows 16 MB), vendor lock-in (DynamoDB Local exists for testing only), and limited types (no native date/timestamp).
  - **Production advantage:** it's accessed over plain HTTPS API calls, so there is **no persistent DB connection to exhaust** (unlike Postgres/Aurora's connection ceiling; the "Taylor Swift concert" database). It also needs **no VPC**, so no subnets, security groups or NAT Gateway.
- **Code repo walk-through:** `lambda/` is runtime code and `cdk/` is provisioning. The request path, the patterns, and the **"seven pieces of infrastructure"**: Lambda, IAM role, DynamoDB table (PAY_PER_REQUEST, RemovalPolicy.DESTROY), HTTP API, two routes sharing one integration, and a dashboard with 4 widgets.
- **Two testing tools:** `test_shipping_estimator.py` has 14 tests using moto to check that the logic is correct. `compare_read_consistency.py` runs on real AWS only, because **moto reports identical ConsumedCapacity (0.5) for both modes**.
- **Unit tests and the Singleton problem (Sec 7):** steps 1–5 explain that `repository._table` is built at import time, before `@mock_aws` patches botocore, so the patch is not retroactive.
  - The fix: `create_table` inside the mock, **then** `importlib.reload(repository)`. Reload re-executes the module's top-level code in the same module object, so `_table` becomes a new object (different `id`) wired to moto.
  - **Order matters:** if you reload before creating the table, you get `ResourceNotFoundException`.
  - Deeper point: if repository built a client per call, there'd be no test problem, but it would be slow in production.
- **Deploy and happy path (Sec 8):**
  - `cdk synth` then `cdk deploy`, then export `API_ENDPOINT`, `QUOTES_TABLE`, `DASHBOARD_URL` from CloudFormation outputs.
  - POST 3 kg regional express returns cost 27.0, 2 days, and a quote_id. GET returns `cost: 27` (Decimal becomes int).
  - Round-trip checks, in increasing rigor: status 200 (proves the Decimal-to-JSON fix; without it you'd get a 500), then requested ID == returned ID, then a field-by-field diff of POST vs GET, then the raw `aws dynamodb get-item` (`{"N": "27"}` proves the write-side Decimal conversion).
  - Then `?consistent=true`, then `compare_read_consistency.py`. Professor's numbers: eventual mean 19.104 / median 18.786 ms, strong 19.529 / 19.512 ms, **RCU 0.5 vs 1.0**.
- **Replication vs partitioning (the notebook's Q&A):**
  - **Replication:** always on. Every item is copied across **3 AZs** for durability. This is why `ConsistentRead` exists.
  - **Partitioning:** DynamoDB storage/scaling units chosen by hashing the partition key (`quote_id`). A small table has one partition with three replicas.
  - **DynamoDB's "partition" ≠ CAP's "P"** (a network failure). This terminology trap is likely on an exam.
- **Throttling:**
  - On-demand is elastic, not infinite or instant.
  - Per-partition ceiling: **~3,000 RCU or 1,000 WCU per second**. A hot key can throttle even when the table overall looks fine.
  - **boto3 silently retries throttles with exponential backoff**, so the client just sees slower success. That's why the `ThrottledRequests` widget matters ("should stay at 0").
  - CloudWatch publishes nothing when there's nothing to report, so "No data" means zero.
- **Under the hood:** hardware fails constantly. Backblaze annual failure rates: **HDD ~1.64%, SSD ~0.98%**, roughly 1–2% per drive per year.
  - DynamoDB runs on SSDs, chosen for latency, not durability. Durability comes from 3-AZ replication.
  - Lesson: "reliability isn't achieved by avoiding failures, it's achieved by engineering systems that survive them."
- **Conclusion:**
  - CAP is about storage under partition: A vs C.
  - PACELC's else branch is about replication: L vs C. Examples given: Amazon cart (L) vs bank statement (C).
  - Batching is L vs throughput.
  - **The bridge:** in DynamoDB a strong read costs 2x the RCU, so at a fixed budget it **halves the read throughput**. That's a fact about DynamoDB billing, not about PACELC itself.
- **Appendix A, eleven nines:** P(loss) = 10⁻¹¹ per object-year. 10⁷ objects × 10⁻¹¹ = 10⁻⁴ losses per year, which means about 1 loss per **10,000 years**. This is an expected value, not a guarantee.

### 2.4 `sd-persistence-break.ipynb` (break lab)
- **Setup:**
  - Deploy, then `export STACK=...`, `API_ENDPOINT`, `QUOTES_TABLE`, `DASHBOARD_URL`.
  - Note the difference: `VAR=` creates a shell variable; `export VAR=` creates an environment variable that child processes inherit. The professor admits he originally forgot to export STACK.
  - Place one real order as a 200 baseline.
- **Break 1: malformed ID.** `GET /quotes/not-a-real-id-at-all` returns **400** with a clean, specific error.
- **Break 2: well-formed but missing.** `GET /quotes/00000000-0000-0000-0000-000000000000` returns **404**. Same route and handler, two distinct error categories. 400 = the server can't understand the request; 404 = it understood, but the resource doesn't exist.
- **Break 3: sentinel `__trigger_500__`.**
  - `_validate_quote_id` raises `RuntimeError` and nobody catches it, deliberately. The client gets **500** with Lambda/API GW's generic `{"message":"Internal Server Error"}`.
  - Forensics: `aws logs describe-log-streams --order-by LastEventTime --descending --limit 1`, then `get-log-events` (single-quote the stream name because it contains `$LATEST`).
  - The traceback shows `handler.py` line 53 (`lambda_handler`), then line 113 (`_get_quote`), then `repository.py` line 120 (`get`), then line 94 (`_validate_quote_id`).
  - Professor's Lambda **Duration was 40.91 ms for the failed request vs 245.87 ms for the POST before it**, because the failure never reached DynamoDB. "A fast failure isn't necessarily a healthy one."
  - A multi-line traceback is **one** CloudWatch log event with one timestamp.
- **Dashboard reading:**
  - **400/404 do NOT count as Lambda Errors.** The handler returned a well-formed response, so the invocation succeeded. Only the uncaught 500 counts.
  - The API GW latency spike is probably a cold start.
  - DynamoDB GetItem showed one point at ~12.7–13.9 ms. PutItem shows in the legend but has too few points to render.
  - Throttled showed "No data", which is the good outcome.
- **"I think that's all the breaking we can do… What do you think?"** is an invitation to suggest more break scenarios (see Q&A).
- **AI exercise (homework):** "**load-test your teammate's deployment** … create **10 quotes** using one endpoint, save the quote IDs, then recall each using the other endpoint … total of **20**." You may use AI to adapt the Week 1 bash script.
- **Cost Q&A:** "How much would you be paying?" About **$0.000024** for Lambda + DynamoDB, or **~$0.000044 including API Gateway**.
  - Lambda ~$0.0000103: $0.20 per million requests plus compute at 128 MB and ~150 ms.
  - DynamoDB writes ~$0.0000125: 10 WRU at $1.25 per million.
  - Reads ~$0.00000125 eventual vs ~$0.0000025 strong (**2x**).
  - **Writes cost 5x reads** ($1.25 per million WRU vs $0.25 per million RRU, the notebook's figures). Replication makes writes expensive.
  - (Caution: AWS cut on-demand DynamoDB prices around Nov 2024. Current list prices may be about half of these, but the 5x ratio is the same. Quote the notebook's numbers and add this caveat only if asked.)
- **Task:** set up an AWS cost alarm (the professor uses $10) because `cdk destroy` sometimes leaves resources behind.

---

## 3. Lab architecture

```
 Client (curl / break_scenarios.py / load_test.py / run_consistency_check.py)
   |  HTTPS
   v
 API Gateway HTTP API (v2)  "ShippingEstimatorApi"  ($default stage, auto-deploy)
   |-- POST /estimate ---------------\   one shared HttpLambdaIntegration "EstimatorIntegration"
   |-- GET  /quotes/{quote_id} ------/   (2 Lambda::Permission resources, one per route)
   v  payload format 2.0 event (requestContext.http.method, pathParameters, queryStringParameters, body)
 AWS Lambda "ShippingEstimatorFunction" (Python 3.10, 128 MB, 10 s timeout, env QUOTES_TABLE)
   handler.lambda_handler  (dispatcher / mediator / controller)
     |-- POST --> _create_estimate: validate -> ShippingStrategyFactory.get_strategy(tier)
     |             -> strategy.estimate(w, zone) -> QuoteRepository.save(quote) -> 201
     |-- GET  --> _get_quote: ?consistent=true ? get_strongly_consistent : get
     |             -> 200 / 400 (InvalidQuoteIdError) / 404 (QuoteNotFoundError) / 500 (uncaught)
   repository.py  (only file importing boto3; module-level Singleton _dynamodb/_table)
   |  boto3 over HTTPS (IAM role from grant_read_write_data; no VPC)
   v
 DynamoDB "QuotesTable"  PK quote_id (S), PAY_PER_REQUEST, RemovalPolicy.DESTROY
   (1 storage partition at this size; each item on 3 AZ replicas: leader + followers)

 Observability: CloudWatch Logs /aws/lambda/<fn> (tracebacks)
                CloudWatch Dashboard "Info7375-Week2-ShippingEstimator" (4 widgets):
                  1 Lambda invocations (L) vs errors (R)    2 API GW count (L) vs latency (R)
                  3 DynamoDB SuccessfulRequestLatency GetItem/PutItem   4 ThrottledRequests GET/PUT
 Stack outputs (CfnOutput): ApiEndpoint, FunctionName, QuotesTableName, DashboardUrl
```

**CDK constructs** (`cdk/stack.py`): `dynamodb.Table`, `_lambda.Function` (`Code.from_asset("../lambda")`), `quotes_table.grant_read_write_data(fn)`, `apigwv2.HttpApi`, `apigwv2_integrations.HttpLambdaIntegration`, 2× `http_api.add_routes`, 4× `CfnOutput`, `cloudwatch.Dashboard` with 4 `GraphWidget`s.

`cdk/app.py`:
- stack id `"Week2ShippingEstimatorStack"`.
- env account/region come from `-c` context or `CDK_DEFAULT_ACCOUNT`/`CDK_DEFAULT_REGION`, defaulting to us-east-1.
- description: "Info7375 Week 2 - Shipping Cost Estimator + Quotes (Repository + Singleton patterns)".

`cdk.json`: app is `python app.py`. `requirements.txt`: `aws-cdk-lib>=2.150.0`, `constructs>=10,<11`.

**14 CloudFormation resources** (counted from the `cdk destroy` screenshot):
- Stack, CDKMetadata
- 2× ApiGatewayV2::Route (GET quotes, POST estimate), 1× ApiGatewayV2::Integration (shared), ApiGatewayV2::Stage (DefaultStage), ApiGatewayV2::Api
- 2× Lambda::Permission, Lambda::Function
- IAM::Role (ServiceRole), IAM::Policy (DefaultPolicy, created by the DynamoDB grant)
- DynamoDB::Table, CloudWatch::Dashboard

Week 1 had 10. The four new ones are Table, IAM Policy, the GET Route, and its Permission.

**What changed from Week 1** (verified against `Week-1/week1-shipping-estimator`):
- `strategy.py` and `factory.py`: **unchanged**.
- `handler.py`:
  - It was a single function and is now a dispatcher with `_create_estimate` and `_get_quote`.
  - It adds the `_json_default` Decimal serializer.
  - POST now returns **201** (Week 1 returned **200**).
  - It imports `repository`.
- New `repository.py` (Repository + Singleton).
- `stack.py` adds the DynamoDB table, the env var, the grant, the GET route, a shared integration object (Week 1 created it inline), a QuotesTableName output, and 2 DynamoDB widgets.
  - The `ApiEndpoint` output is now the base URL. Week 1 appended `/estimate`.
  - Dashboard name changed from `...-Week1-...` to `...-Week2-...`.
- Tests go from 3 to 14 (11 new, moto-backed).
- New tools: `compare_read_consistency.py`, plus the student's own `break_scenarios.py` and `run_consistency_check.py`. `load_test.py` was carried over and modified.

---

## 4. Code walkthrough (file:line)

### `lambda/strategy.py`
- `ZONE_MULTIPLIERS` (l.26): local 1.0, regional 1.5, international 3.0.
- `ShippingStrategy(ABC)` (l.33) with `@abstractmethod estimate(weight_kg, destination_zone)`.
- Concrete strategies:
  - `StandardShipping` (l.42): base 5.00, 0.50/kg, 5 days.
  - `ExpressShipping` (l.53): base 15.00, 1.00/kg, 2 days.
  - `OvernightShipping` (l.64): base 40.00, 2.00/kg, 1 day.
- Formula: `cost = (BASE + w*PER_KG) * zone_mult`, `round(cost, 2)`.
- The duplicated `estimate()` bodies are **deliberate**. Pulling them up into the base class would mix in **Template Method**.
- Worked examples:
  - 3 kg, regional, express: (15+3)·1.5 = **27.0**.
  - 5 kg, regional, express: (15+5)·1.5 = **30.0** (the quote in the consistency screenshot).
  - 10 kg, local, standard: (5+5)·1 = **10.0** (the unit test).

### `lambda/factory.py`
- `UnsupportedSpeedTierError(ValueError)` (l.20). It's deliberately a different type from data validation errors, though both become 400.
- `_STRATEGIES` dict registry (l.32).
- `ShippingStrategyFactory.get_strategy(speed_tier)` (l.39–49) is a `@staticmethod` that looks up the dict and returns a **new instance** on every call. The error message lists the supported tiers.
- This is a Simple Factory / registry rather than GoF Factory Method. Factory decides **which** object; Strategy decides **what** it does.

### `lambda/repository.py` (new)
- l.23 `QUOTES_TABLE = os.environ.get("QUOTES_TABLE", "quotes")`. CDK injects the real auto-generated name.
- **l.27–28, the Singleton:** `_dynamodb = boto3.resource("dynamodb")` and `_table = _dynamodb.Table(QUOTES_TABLE)` run **once per execution environment, at import time (Lambda INIT / cold start)**. They're reused across warm invocations.
  - This is a module-level singleton (Python's module cache), not the private-constructor GoF form.
  - Each concurrent Lambda environment has **its own** instance. It is not global across containers.
- l.35 `_QUOTE_ID_PATTERN`: lowercase hex 8-4-4-4-12.
  - The comment says UUID4, but the regex doesn't check the version nibble. That's why all-zeros passes and gives a 404.
  - Uppercase UUIDs get a 400.
- l.40 `InvalidQuoteIdError(ValueError)` maps to 400. l.50 `QuoteNotFoundError(LookupError)` maps to 404.
- l.55 `_to_dynamodb_safe(obj)`: recursive float → `Decimal(str(obj))` for lists and dicts.
  - It uses `str()` to avoid binary-float artifacts: `Decimal(0.1)` would give 0.1000000000000000055…
  - boto3's resource layer raises `TypeError: Float types are not supported` on raw floats. The professor hit this in Week 5's `order_producer`.
- l.72 `QuoteRepository`, all `@staticmethod`:
  - `save(quote)` (l.74): `uuid.uuid4()` id, then `dict(quote, quote_id=...)`, then the Decimal conversion, then `put_item`, then returns the id. No `ConditionExpression` (UUID collisions are negligible).
  - `_validate_quote_id` (l.81): the **sentinel check comes first (l.93–94)**, otherwise `__trigger_500__` would just be a 400. Format check at l.95. It's shared by both read paths so they can't drift apart.
  - `get(quote_id)` (l.101): validate (**l.120**, the traceback line), then `get_item(Key=...)` with **no ConsistentRead**, so it's eventually consistent. No "Item" raises `QuoteNotFoundError`.
  - `get_strongly_consistent(quote_id)` (l.127): identical except `ConsistentRead=True` (l.145). The docstring notes moto does not model the 2x RCU.
- No handling of `botocore` `ClientError`. Throttling (after retries), AccessDenied or ResourceNotFound would all surface as an uncaught 500.

### `lambda/handler.py`
- It never imports boto3; it imports the repository's exceptions and class.
- `_json_default` (l.21): Decimal becomes `int` if whole (`obj % 1 == 0`), otherwise `float`. That's why POST returns `"cost": 27.0, "weight_kg": 3.0` (Python floats) but GET returns `27` and `3`. It's the read-side sibling of `_to_dynamodb_safe`.
- `_response` (l.39): statusCode, Content-Type JSON, `json.dumps(body, default=_json_default)`.
- `lambda_handler` (l.47) reads the **HTTP API payload v2.0** shape: `event["requestContext"]["http"]["method"]`.
  - If GET and `quote_id` is in pathParameters, it calls `_get_quote` (**l.53**).
  - Anything else falls through to `_create_estimate`. This is safe only because API Gateway exposes just two routes.
- `_create_estimate` (l.58):
  - Invalid JSON returns 400.
  - `weight_kg` must be int/float, not bool (bool is a subclass of int), and > 0.
  - zone must be in `VALID_ZONES`.
  - The factory may raise, which becomes 400.
  - Then `estimate`, build the quote dict, `QuoteRepository.save` (l.94), return **201** (l.96).
- `_get_quote` (l.99):
  - `consistent == "true"` must be the exact string. "True" or "1" are ignored and fall back to eventual.
  - Calls `get_strongly_consistent` (l.111) or `get` (**l.113**).
  - Catches Invalid→400 and NotFound→404. **Deliberately does NOT catch RuntimeError**, so Lambda reports a function error and API GW returns 500.

### `cdk/stack.py`: see section 3
- Comments explain DESTROY vs the CDK default **RETAIN** for stateful resources. An earlier week orphaned a Kinesis stream because of that default.
- On-demand billing means there's no consumed-vs-provisioned story to graph, so the widgets show latency and throttles instead.
- Dashboard name is hard-coded, so you can't deploy two copies in one account/region.

### `test_shipping_estimator.py` (14 tests)
- Setup:
  - l.27 adds `lambda/` to `sys.path`.
  - l.29–32 set dummy creds `testing`, region us-east-1, and `QUOTES_TABLE=quotes` via `setdefault`, so the import-time boto3 construction doesn't fail.
  - Then it imports `repository as repository_module` and `handler as handler_module`.
- `_fresh_repository()` (l.71): `create_table` (HASH `quote_id` S, PAY_PER_REQUEST), then `importlib.reload(repository_module)`, then **also `reload(handler_module)`**.
  - Why reload the handler too: it did `from repository import QuoteRepository, InvalidQuoteIdError, QuoteNotFoundError`. After the repository reload those are *new* class objects.
  - Without reloading the handler, its `except InvalidQuoteIdError` would refer to the *old* class and wouldn't catch the new exception.
- Tests:
  1. `test_factory_returns_correct_strategy_type`
  2. `test_factory_rejects_unknown_tier` ("teleport")
  3. `test_standard_shipping_local_zone` (10 kg local gives 10.00, 5 days)
  4. `test_save_and_get_round_trip` (float 27.00 in, `float(result["cost"]) == 27.00`, proving the Decimal fix)
  5. `test_get_raises_not_found_for_wellformed_missing_id`
  6. `test_get_raises_invalid_id_for_malformed_id`
  7. `test_get_sentinel_raises_uncaught_runtime_error`
  8. `test_get_strongly_consistent_round_trip` (mechanics only)
  9. `test_get_strongly_consistent_still_validates_id`
  10. `test_post_estimate_happy_path_returns_201_and_persists` (POST 201, then GET 200)
  11. `test_get_quote_malformed_id_returns_400`
  12. `test_get_quote_wellformed_missing_id_returns_404`
  13. `test_get_quote_with_consistent_true_query_param_still_works`
  14. `test_get_quote_sentinel_propagates_uncaught_exception` (asserts the handler raises; "If this test ever needs try/except to pass, someone defeated the scenario")
- Split: 3 carried over from Week 1 and 11 new. Tests 4–9 are repository tests (6) and 10–14 are handler tests (5).
- `_http_event` builds a v2.0-style event.

### `compare_read_consistency.py` (professor's tool, real AWS only)
- `ITERATIONS = 50`. It defaults `QUOTES_TABLE` to the student's hard-coded table name `Week2ShippingEstimatorStack-QuotesTable820F70F6-6K6YTC8P3R94`, which makes the `if not QUOTES_TABLE` guard dead code.
- It confirms the item exists, then runs 50 reads with `ConsistentRead=False` and 50 with `True`, both with `ReturnConsumedCapacity="TOTAL"` and timed with `time.perf_counter()`.
- It prints mean and median ms plus CapacityUnits (the **last** call's value only).
- It bypasses the API entirely and talks to DynamoDB directly.

### `run_consistency_check.py` (student's all-in-one extension)
- Defaults: endpoint `https://tx8dqdm35j...` and the same table name.
- `find_dynamodb_table_name()` checks the CLI argument first, then the `QUOTES_TABLE` env var, then the CloudFormation outputs of `Week2ShippingEstimatorStack` / `ShippingEstimatorStack`, then `list_tables` name matching, then the default.
- `create_quote()` POSTs 5 kg regional express using **`requests`**, a third-party dependency.
- `benchmark_dynamodb_direct()` does 50+50 direct reads with RCU. `benchmark_api_gateway()` does 50 `GET /quotes/{id}` and 50 with `?consistent=true`.
- `print_results()` prints mean/median, RCU, the ratio, and end-to-end latency.
- Bias: the **eventual batch always runs first**. There's no interleaving or randomization, and no warm-up runs are discarded.

### `break_scenarios.py` (student)
- stdlib `urllib`. Default endpoint `https://ek7exnlzl9.execute-api.us-east-1.amazonaws.com`, which can be overridden by the `API_ENDPOINT` env var or argv.
- `send_http_request` returns (status, ms, body) and catches `HTTPError` so 4xx/5xx bodies are captured.
- Steps: POST 3.0 kg regional express (201), GET it (200), malformed (400), all-zeros (404), `__trigger_500__` (500).
- Prints PowerShell log commands with the hard-coded function name `Week2ShippingEstimatorSta-ShippingEstimatorFunctio-2SIvcKBXe0lM`.

### `load_test.py` (student; adapted from Week 1)
- `API_URL` is hard-coded to `https://ek7exnlzl9…/estimate`. That's the student's own endpoint, but the report says it ran against Lin's `t4au21smqf` (the screenshot shows t4au21smqf, so the URL was edited before the run).
- **POST /estimate only.** About 10% of requests use `speed_tier: "teleport"` (expected 400). The rest pick a random tier, zone and weight between 0.5 and 20 kg.
- `ThreadPoolExecutor(max_workers=12)` and 120 requests.
- Latency uses `time.time()` (perf_counter would be better).
- **`except Exception: return 500, 0`:** any client-side exception (timeout, connection reset, URLError, SSL) is **counted as a "500" with latency 0** and excluded from the latency stats.
- 404/429 would fall into no bucket (status_500 counts `>= 500`). The buckets add up to 120, so none occurred.
- No GETs, no percentiles (p50/p95/p99), no ramp-up.

### Notable bugs and gotchas to own
1. **The load test doesn't match the homework.** The exercise asked for 10 POSTs, saving the IDs, then 10 GETs (20 total). The script sends 120 POSTs and no GETs. The read path was exercised separately by `break_scenarios.py` and `run_consistency_check.py` (50+50 API GETs).
2. **The PDF's explanation of the 13 server errors is wrong for this script.** It says "random mix of quote lookups… not-found or simulated-failure paths". But the script never does lookups, not-found gives a 404 rather than a 500, and the sentinel is only on GET. Better explanation: see Q&A #27.
3. **Dashboard vs script mismatch.** The Lambda Errors line peaks at ~1–2 (the 2-error dot at ~15:45 is probably earlier break testing). Invocations were 117 and API count was 120, while the script reported 13 "500s". So most "500s" were **not** Lambda function errors.
4. The regex comment says "UUID4" but the pattern doesn't enforce the version nibble.
5. `grant_read_write_data` is **broader than least privilege**. It grants Get/BatchGet/Query/Scan/ConditionCheck/DescribeTable/Put/Update/Delete/BatchWrite and more, while the code needs only GetItem and PutItem. The MD report calls it "least-privilege", which is a gotcha.
6. MD report claims to watch out for:
   - "Singleton reuses active TCP connection pools". This is partly true: the boto3 client keeps a urllib3 HTTP keep-alive pool (default 10), so warm calls skip the TLS handshake. But the notebook's point is that DynamoDB has **no server-side connection limit to exhaust**.
   - "Quorum check" for strong reads. This is imprecise: DynamoDB serves strong reads from the partition's **leader** replica.
7. Figure 6 in the PDF simplifies the write path as "200 OK then async replication". In reality the leader acknowledges after a **quorum of 2 of the 3 replicas** durably logs the write (per the 2022 DynamoDB USENIX paper). The third replica may lag, which is the one an eventual read could hit.
8. Hard-coded endpoints and names in the scripts: `ek7exnlzl9`, `tx8dqdm35j`, the table name, and the function name.
   - The `tx8dqdm35j` endpoint used for the consistency check differs from the `ek7exnlzl9` used for the break scenarios, so the stack was probably deployed more than once.
   - Cannot verify which deployment each run was against beyond the screenshots.

---

## 5. Homework and assignment items, with what the student did

| Item (notebook) | Wording (close to verbatim) | Student's evidence / answer |
|---|---|---|
| Unit tests | `pytest test_shipping_estimator.py -v  # expect 14 passed` | PDF Fig 3: **14 passed in 14.34s** (Python 3.13.7, pytest 9.1.1, venv, Windows) |
| Deploy | `cdk synth`, `cdk deploy`, capture outputs | PDF Fig 2: **14 resources CREATE_COMPLETE, 52.68s**; outputs ApiEndpoint, DashboardUrl, FunctionName, QuotesTableName |
| Happy-path round trip | "How *do we* actually confirm a round trip?" | break_scenarios Steps 1–2: 201 then 200. Same quote_id `b1390bd9-f6a1-4759-9a34-e33cee76978e`; cost 27.0 then 27 |
| PACELC measurement | Run `compare_read_consistency.py $QUOTE_ID` | Ran the extended `run_consistency_check.py` (PDF Fig 7): RCU **0.5 vs 1.0 (2.0x)**; latencies inverted (see 6) |
| Break 1/2/3 | 400 / 404 / 500 curl calls; diff bodies | PDF table + Fig 4 (below) |
| Logs | "How do we find out what went wrong in production?" (telemetry + logs) | PDF Fig 5: console log events, filter "Error", timestamp 2026-09-17T23:28:29.999Z, traceback to repository.py line 94 |
| Dashboard | `open "$DASHBOARD_URL"` | PDF Fig 9 (Lin's account) |
| AI Exercise | "load-test your teammate's deployment… create 10 quotes… save the quote IDs, then recall each… total of 20 quotes" | **Partly done.** It was a 120-request POST-only burst against Lin's endpoint, with no recall GETs |
| Cost | "How much would you be paying for this…?" | Not answered in the report. Notebook answer: ~$0.000024 (Lambda+DDB), ~$0.000044 with API GW |
| Cost alarm | "Please set one up ***now***" ($10) | Not mentioned in the report. Be ready to say whether you did it |
| Open questions | "Does DynamoDB always create a copy…?"; "How often does AWS hardware fail?"; "That's all the breaking we can do… What do you think?" | Answered in the Q&A below |
| Teardown | `cdk destroy` | PDF Fig 10: all 14 resources DELETE_COMPLETE (19:39:21 to 19:39:43 local), "destroyed" |

---

## 6. Report summary (PDF: the version to defend)

**Header:** Vasu Vinodbhai Bhut; teammate Wan Lin Yang; us-east-1; account 189541947550.

**Sec 1 (Exec summary and Fig 1 architecture diagram):**
- Client or test suite sends GET/POST to the API Gateway HTTP API, which passes a proxy event to the Lambda handler.
- "Core Business Logic": validate input / quote ID format, then ShippingStrategyFactory + Strategy classes, then QuoteRepository, which does PutItem/GetItem against DynamoDB QuotesTable.
- Observability: metrics (invocations, errors, requests, latency, DDB latency, throttles) go to the CloudWatch Dashboard; stack traces go to CloudWatch Logs.
- Bullets: QuoteRepository/DynamoDB; regex ID validation before any DB call; observability; 14 tests plus a live PACELC benchmark.

**Sec 2 (Fig 2):** 14 resources (10 in Week 1), all CREATE_COMPLETE in **52.68 s**.

**Sec 3 (Fig 3):** 3 Week 1 tests plus 11 new, **14 passed in 14.34 s**. "Catching an issue in pytest costs seconds; after cdk deploy costs minutes."

**Sec 4 (break scenarios, Fig 4)** against `ek7exnlzl9`. Durations are **client-side round-trip** times:

| Step | Request | Status | Duration | Body |
|---|---|---|---|---|
| Baseline 1 | POST /estimate (3.0 kg regional express) | 201 | **459.20 ms** | `{"speed_tier":"express",…,"weight_kg":3.0,"cost":27.0,"estimated_days":2,"quote_id":"b1390bd9-…"}` |
| Baseline 2 | GET /quotes/b1390bd9-… | 200 | **154.98 ms** | `{…"weight_kg":3,"cost":27,…}` |
| Break 1 | GET /quotes/not-a-real-id-at-all | 400 | **131.00 ms** | `{"error":"quote_id 'not-a-real-id-at-all' is not a valid quote ID format"}` |
| Break 2 | GET /quotes/00000000-… | 404 | **144.94 ms** | `{"error":"No quote found with id '00000000-…'"}` |
| Break 3 | GET /quotes/__trigger_500__ | 500 | **142.49 ms** | `{"message":"Internal Server Error"}` |

Why the 201 is slowest: it's probably the first request (a possible cold start) and it does a write. Why the 500 is not dramatically faster from the client's view: client round-trip time (laptop to us-east-1, TLS, API GW) dominates, so the ~200 ms server-side saving shows up in Lambda's `Duration` (the professor saw 40.91 vs 245.87 ms), not in client timing.

**Sec 5 (Fig 5):**
- CloudWatch console, log group `/aws/lambda/Week2ShippingEstimatorSta-ShippingEstimatorFunctio-2SIvcKBXe0lM`, stream `2026/09/17/[$LATEST]a1b22a384c034c1dbc5a22a250753460`, filter "Error".
- Traceback: handler.py 53 (`lambda_handler`), handler.py 113 (`_get_quote`), repository.py 120 (`get`), repository.py **94** (`_validate_quote_id`, `raise RuntimeError(...)`).
- "The client only ever sees `{"message": "Internal Server Error"}`."

**Sec 6 (consistency theory, Fig 6 sequence diagram):**
- Write path: PutItem goes to the leader, which acks 200, then replicates asynchronously ("typically single-digit ms").
- An eventual GetItem can hit a replica and may return the OLD value. A strong read goes to the leader, which always returns the latest value at higher latency and cost.
- Bullets: eventual reads cost 0.5 RCU per 4 KB and may be stale; strong reads cost 1 RCU per 4 KB.
- **Design justification:** eventual consistency is fine because "a quote is written once and read afterward with no concurrent updates". Strong consistency would be needed for read-your-own-write in the same request chain, or for multiple racing writers.

**Sec 6.1 (live benchmark, Fig 7)** via `run_consistency_check.py` against `tx8dqdm35j`:
- Created quote `74f05d80-a14f-48b2-b7b4-aa7af9eb44c8` (5.0 kg regional express, cost 30.0) in **1171.30 ms** (likely a cold start).

| Metric | Eventual | Strong |
|---|---|---|
| Raw DDB mean | **51.268 ms** | **35.006 ms** |
| Raw DDB median | **50.136 ms** | **32.660 ms** |
| RCU per call | **0.5** | **1.0** (2.0x) |
| End-to-end mean | **595.80 ms** | **549.58 ms** |
| End-to-end median | **580.32 ms** | **538.47 ms** |

- The student's conclusion: the latency inversion (strong faster) is network jitter at this scale. The RCU cost is the reproducible, architecturally guaranteed number worth citing.
- Additional explanations to give:
  - Order effect: the eventual batch ran first and may have absorbed connection or DNS warm-up and network variance.
  - Laptop-to-us-east-1 RTT (~30–50 ms) swamps a sub-ms to few-ms server-side difference. Compare the professor's 19.1 vs 19.5 ms.
  - Only 50 samples, with no interleaving.
  - DynamoDB's server-side `SuccessfulRequestLatency` (1–15 ms on the dashboard) shows the true scale.

**Sec 7 (load test vs Lin's `t4au21smqf`, Fig 8):**
- 120 requests, **3.07 s** (about **39 req/s**, computed rather than stated in the PDF).
- **94** successes (78.3%), **13** 400s (10.8%; 10% random injection would expect ~12), **13** 500s (10.8%).
- avg **298.91 ms**, min **111.56**, max **1824.55** (cold starts: 12 concurrent threads can force up to ~12 new execution environments).
- PDF text: "Unlike Week 1… this run shows 13 genuine 500s… expected… random mix of quote lookups…". **This explanation is weak and wrong for this script** (see Q&A #27).

**Sec 7.2 (Fig 9, dashboard on Lin's account 265779924374, 1h view, ~15:25–16:22 local):**
- Lambda: invocations climb to **117** around 16:15–16:20. Errors axis max 2: a dot at 2 around 15:45 (earlier testing), then a line from 1 to 0 during the burst.
- API GW: count climbs to **120**. Latency spikes to about **567.5 ms** during the burst; earlier points are around 15:30.
- DynamoDB latency: PutItem up to about **14.6 ms**, GetItem about **1 ms**. The PDF says "roughly 1–15 ms".
- Throttled: **"No data available"**, meaning zero throttles.
- Note: invocations of 117 vs API requests of 120 suggests about 3 requests never ran the function, which fits throttling or 5xx before invoke.

**Sec 8 (Fig 10):** `cdk destroy` removed all 14 resources (DELETE_COMPLETE, 7:39:21 to 7:39:43 pm), "Week2ShippingEstimatorStack: destroyed". The DynamoDB table was deleted because of `RemovalPolicy.DESTROY`.

(The MD draft's numbers are in section 0. Don't mix them up.)

---

## 7. Likely TA viva questions with model answers

### A. Patterns

**1. Where exactly is the Singleton in your code, and why is it there?**
`lambda/repository.py` lines 27–28: `_dynamodb = boto3.resource("dynamodb")` and `_table = _dynamodb.Table(QUOTES_TABLE)` at module level. Lambda runs module-level code once per execution environment, during the INIT/cold-start phase. Warm invocations reuse the same `_table`, which avoids rebuilding the boto3 session, credential resolution, endpoint setup and TLS handshake on every request. It's a module-level singleton: Python caches modules in `sys.modules`. It's not the GoF private-constructor version.

**2. Is it truly a single instance?**
It's one per execution environment, not global. With 12 concurrent requests, Lambda may run up to 12 environments, each with its own `_table`. In the notebook's `__new__` version it's one per Python process. Lambda handles one request at a time per environment, so the thread-safety of the boto3 resource isn't an issue here.

**3. Explain the notebook's thread-safe Singleton. Why the double check?**
The first `if cls.__instance is None` avoids taking the lock on the fast path. The lock serializes creation. The second check handles two threads that both passed the first check before either created the instance. `__init__` still runs on every `Singleton(...)` call, which is why there's an `__initialized` flag. That's why `Singleton('Postgres')` keeps `db_name='Redis'` and prints "already initialized".

**4. Singleton vs Borg?**
Singleton means one object and one identity (`id(s1) == id(s2)`). Borg/Monostate allows many objects with different ids that share one `__dict__`. Borg plays better with inheritance and doesn't need `__new__` tricks. Both are really global state. (Bonus: the notebook's Borg subclass never calls `super().__init__`; it only works because `__str__` prints the class dict.)

**5. Downsides of Singleton? Did you hit one?**
It violates SRP, hides dependencies (global state), causes concurrency issues, and is hard to test. I hit the testing problem directly: `_table` was built at import time, before `@mock_aws` was active, so it pointed at real AWS. I fixed it by creating the moto table and then calling `importlib.reload(repository)` inside the mock.

**6. Why reload `handler` as well as `repository` in the tests?**
`handler` did `from repository import QuoteRepository, InvalidQuoteIdError, QuoteNotFoundError`, which binds names to the original objects. Reloading `repository` creates new class objects, including new exception classes. If `handler` isn't reloaded, its `except InvalidQuoteIdError` refers to the old class, so a new-class exception wouldn't be caught and the 400/404 tests would fail. Reloading `handler` rebinds those names.

**7. Why must `create_table` happen before the reload?**
The reload only rewires the client to moto; it doesn't create anything in moto's backend. In this code, building `Table(...)` doesn't call AWS, so reloading first wouldn't fail at construction. But the first `put_item`/`get_item` against a table that doesn't exist yet would raise `ResourceNotFoundException`. The professor's ordering guarantees the table exists before any code path uses the rebuilt object.

**8. What is the Repository pattern, and how is it applied here?**
It's an abstraction over a data store that offers domain-level operations (save, get) and hides the persistence technology. `QuoteRepository` is the only code that touches boto3. The handler never imports boto3, and strategy/factory don't know a database exists. Benefits: you could swap DynamoDB for Postgres by changing one file, tests can mock one boundary, and type conversion (float↔Decimal) and validation live in one place. The repository also translates storage outcomes into domain exceptions (`QuoteNotFoundError`, `InvalidQuoteIdError`), and the handler translates those into HTTP codes.

**9. Where is the Mediator pattern in your lab?**
There's no class named Mediator. The notebook equates Mediator with the MVC Controller (and even Repository). `handler.lambda_handler` acts as the mediator/controller: Factory, Strategy and Repository don't talk to each other, and the handler coordinates the flow (validate, get_strategy, estimate, save, respond) and maps exceptions to status codes. In the notebook's code, `ConcreteMediator.notify(sender, event)` routes "A" to `c2.do_c()` and "D" to `c1.do_b()` plus `c2.do_c()`. The analogy is the control tower and pilots. The risk is that the mediator becomes a god object.

**10. Strategy vs Factory: what does each do here? Why not one if/elif?**
The Factory (`ShippingStrategyFactory.get_strategy`, factory.py:41) decides **which** class to build from the `_STRATEGIES` registry. Each Strategy (strategy.py) decides **how** to compute cost. Adding a tier means adding one class and one dict entry, with no change to the handler (open/closed principle). The repeated `estimate()` bodies are deliberate; hoisting them would turn it into Template Method.

**11. What changed from Week 1?**
- Strategy and Factory are unchanged.
- The handler became a dispatcher with a new GET route. POST returns 201 instead of 200, and there's a Decimal JSON serializer.
- New `repository.py`.
- The stack gains a DynamoDB table, env var, IAM grant, second route, shared integration, and 2 new dashboard widgets. It went from 10 to 14 resources.
- Tests went from 3 to 14.
- New real-AWS measurement script. The theory moved from stateless to CAP/PACELC.

### B. CAP / BASE / PACELC

**12. State CAP precisely. What's wrong with "pick two of three"?**
During a network partition, a distributed store must choose between linearizable consistency and availability (every non-failed node responds without error). P isn't a choice, because partitions happen. Outside a partition you can have both C and A. Brewer conjectured it in 2000; Gilbert & Lynch proved it in 2002.

**13. Is CAP's C the same as ACID's C?**
No. CAP's C is linearizability: every read sees the latest write as if there were one copy. ACID's C means transactions preserve integrity constraints and invariants.

**14. Explain PACELC and map it to your code.**
If Partitioned, choose A or C; Else, choose Latency or Consistency. My code exposes the Else branch per request: `GET /quotes/{id}` calls `QuoteRepository.get()`, which is eventually consistent and chooses L. `?consistent=true` calls `get_strongly_consistent()`, which uses `ConsistentRead=True` and chooses C. No partition is involved.

**15. Is DynamoDB AP or CP?**
It's configurable per read. Default reads are eventually consistent (AP-ish / EL). `ConsistentRead=True` reads are strongly consistent (C). If the leader is unreachable, a strong read can fail (returning a 500 error) while an eventual read may still succeed. In PACELC terms it's roughly PA/EL by default, with an opt-in to C. (Global tables: cross-region replication is eventually consistent by default.)

**16. Why does a strong read cost more and possibly take longer?**
Every item lives on three replicas across three AZs. A partition's writes go through a leader replica and are acknowledged once a quorum (2 of 3) has logged them, so one replica may lag. An eventual read can be served by any replica. A strong read must go to the leader, which is guaranteed current. That's more routing constraint, so less load-spreading. AWS bills it at 1 RCU per 4 KB vs 0.5 RCU for eventual.

**17. Your benchmark shows strong reads *faster* (35.0 vs 51.3 ms). Doesn't that disprove the theory?**
No. The expected server-side difference is tiny (sub-ms to a few ms). My measurement was from my laptop, so it's dominated by internet RTT and jitter. The eventual batch always ran first (an order effect), and n=50 with no interleaving. The professor measured 19.1 vs 19.5 ms, essentially equal. The reproducible, contractual signal is the RCU: 0.5 vs 1.0. To measure properly I'd run from inside AWS (a Lambda or EC2 in us-east-1), interleave or randomize modes, discard warm-up, use more samples, report p50/p95/p99, and compare with CloudWatch `SuccessfulRequestLatency`.

**18. Why did you keep eventual consistency as the default for GET /quotes?**
Quotes are write-once and immutable, with no concurrent updates. The only risk is reading immediately after a POST and getting a 404 if the read hits a lagging replica. That window is typically milliseconds and very unlikely in practice. Eventual reads cost half as much and have equal or lower latency. A caller that truly needs read-your-write can pass `?consistent=true`. For a bank balance I'd default to strong.

**19. What does the 2x RCU mean for throughput?**
At a fixed capacity budget, strong reads halve the reads per second you can serve. Per partition, 3,000 RCU/s means about 6,000 eventual or 3,000 strong 4 KB reads per second. So the C choice in PACELC also costs throughput. That's a DynamoDB billing fact, not part of PACELC.

**20. Is batching an example of PACELC?**
No. Batching trades per-item latency for throughput, and there is no consistency dimension. The demo showed ~25x more throughput (100 round trips reduced to 4) at the cost of items waiting for a batch. The common thread is that latency is the currency: PACELC spends it on consistency, batching spends it on throughput.

**21. ACID vs BASE?**
ACID (Atomicity, Consistency, Isolation, Durability) is natural on one machine with one clock, disk and lock manager. Enforcing it across a partition-prone network is expensive or impossible without losing availability. BASE (Basically Available, Soft state, Eventually consistent) accepts temporary divergence, and replicas converge. Dynamo (2007) kept the cart available. (DynamoDB does offer ACID transactions today via `TransactWriteItems`, but that's not used here.)

**22. "Partition" in DynamoDB vs CAP?**
In CAP, a partition is an unplanned network failure between nodes. In DynamoDB, a partition is a planned storage and throughput unit chosen by hashing the partition key (`quote_id`), used for horizontal scaling. Each storage partition is replicated across three AZs for durability. My small table likely has one partition with three replicas.

### C. DynamoDB and AWS specifics

**23. Why DynamoDB rather than RDS/Postgres?**
- It's HTTPS-based and stateless, with no connection pool to exhaust. Lambda's bursty concurrency can easily exhaust Postgres `max_connections` without RDS Proxy.
- It needs no VPC, subnets, security groups or NAT Gateway, so the stack stays small and fast to deploy.
- On-demand billing scales automatically with no idle cost.
- The access pattern is a simple key-value lookup by `quote_id`.
- Trade-offs: no ad-hoc queries or aggregations, a 400 KB item limit, lock-in, and no native date type.

**24. Why does the code convert float to Decimal, and back again?**
boto3's resource layer rejects Python floats (`TypeError: Float types are not supported. Use Decimal types instead`). `_to_dynamodb_safe` uses `Decimal(str(x))` to avoid binary float noise. On the way back, DynamoDB returns every number as Decimal, and `json.dumps` can't serialize Decimal, so `_json_default` turns whole numbers into int and others into float. Without it, every GET would 500. That's why POST shows `27.0` and `3.0` while GET shows `27` and `3`.

**25. Why `PAY_PER_REQUEST`, and does on-demand mean no throttling?**
There's no capacity planning and no idle cost, which suits spiky, low-volume lab traffic. But on-demand is elastic, not infinite or instant. A sudden spike above recent peaks can throttle, and each partition caps at ~3,000 RCU / 1,000 WCU per second, so a hot key can throttle. boto3 retries throttles silently, so the client sees latency rather than errors. That's why the `ThrottledRequests` widget exists. Mine showed "No data", meaning zero.

**26. Why `RemovalPolicy.DESTROY`? What's the default?**
CDK's default for stateful resources like tables is RETAIN, which would leave the table (and its cost) behind after `cdk destroy`. An earlier course stack orphaned a Kinesis stream this way. For lab data DESTROY is right; in production you'd keep RETAIN (or SNAPSHOT) plus point-in-time recovery and deletion protection. My `cdk destroy` screenshot shows `QuotesTable DELETE_COMPLETE`.

**27. Your load test reported 13 server errors. What caused them?** (Likely the hardest question.)
Be honest. The PDF's explanation ("quote lookups hitting not-found or simulated failures") doesn't fit: `load_test.py` sends only POST /estimate, not-found returns 404, and the sentinel only exists on GET. The evidence:
- (a) `load_test.py` counts **any client-side exception** (timeout, connection reset, URLError) as a "500" with latency 0.
- (b) Lin's dashboard shows only ~1–2 Lambda Errors, while API GW counted 120 requests and Lambda counted 117 invocations. So most "500s" were not function errors.
- (c) Likely causes: **Lambda concurrency throttling**, because new accounts often have a low account concurrency quota (e.g. 10) and 12 parallel threads would exceed it; throttled invokes don't count as invocations or errors and API Gateway returns a 5xx. Or client-side network errors. Or an occasional Lambda/DynamoDB error during cold-start bursts.
- To confirm: check the Lambda `Throttles` metric, API GW `5XXError`, and the Lambda logs for the period. Fix the script to record the real status code and exception type separately.
(Do not claim certainty; the root cause was not verified in the report.)

**28. Why do 400/404 not show up as Lambda Errors?**
The Lambda `Errors` metric counts only function errors: unhandled exceptions, timeouts, out-of-memory. 400 and 404 are responses the handler returned on purpose, so from Lambda's point of view those invocations succeeded. Only the uncaught `RuntimeError` counts. A business "error" is not the same as an AWS "Error". API GW's 4XX/5XX metrics would show them.

**29. Walk me through finding the root cause of the 500.**
- The client saw only `{"message":"Internal Server Error"}`.
- I got the function name from the stack outputs, then ran `aws logs describe-log-streams --order-by LastEventTime --descending --limit 1` and `get-log-events` for that stream (or used the console with the "Error" filter, as in my Fig 5).
- The traceback: `handler.py:53 lambda_handler`, then `:113 _get_quote`, then `repository.py:120 get`, then `:94 _validate_quote_id raise RuntimeError`.
- A multi-line traceback is one log event.
- The dashboard Errors spike lines up with the log timestamp (2026-09-17T23:28:29Z).

**30. Why did the 500 take 142 ms on your client when the professor saw 40 ms?**
Different measurements. Mine is the client-side round trip (laptop, internet, TLS, API GW, Lambda, back). His is the Lambda `Duration` from the REPORT log line. The failure is faster server-side because it raises before any DynamoDB call, but network overhead dominates the client's view. (The MD draft's "~40 vs ~245 ms" are the professor's numbers; don't claim them as your own.)

**31. Why HTTP API rather than REST API? What's the event format?**
HTTP API is simpler, cheaper and faster to deploy, and we don't need REST API extras such as usage plans, request validators or API keys. It sends payload format 2.0, which is why the handler reads `event["requestContext"]["http"]["method"]`. A REST API (v1) event uses `event["httpMethod"]`.

**32. How is the table name passed to Lambda? Why not hard-code it?**
CDK auto-generates the physical name (e.g. `Week2ShippingEstimatorStack-QuotesTable820F70F6-…`) and injects it as the env var `QUOTES_TABLE: quotes_table.table_name`. At deploy time CloudFormation resolves the reference. That avoids naming collisions and supports multiple deployments. The default `"quotes"` is only for tests.

**33. What IAM permissions does the Lambda have? Is that least privilege?**
`quotes_table.grant_read_write_data(estimator_fn)` creates the IAM DefaultPolicy on the auto-generated role, scoped to this table's ARN. It grants read and write actions (Get/BatchGet/Query/Scan/ConditionCheck/DescribeTable plus Put/Update/Delete/BatchWrite). Strict least privilege would be only `dynamodb:GetItem` and `dynamodb:PutItem`, e.g. via `grant(fn, "dynamodb:GetItem", "dynamodb:PutItem")`. It's scoped to the resource but broader than needed in actions.

**34. Why does `compare_read_consistency.py` exist separately from pytest? Why not use moto?**
moto mocks the API contract, not AWS billing internals. It reports ConsumedCapacity 0.5 for both modes. pytest with moto answers "is the logic correct?"; the real-AWS script answers "what does it actually cost?". Know what your mock does and does not reproduce.

**35. How did you verify a true round trip?**
In increasing rigor:
- POST returned 201 with a quote_id.
- GET returned 200, which proves the Decimal-to-JSON fix holds on real DynamoDB.
- The requested ID equals the returned ID (`b1390bd9-…`).
- Fields match between POST and GET (cost 27.0 vs 27, numerically equal).
- Optionally, `aws dynamodb get-item` shows `{"N":"27"}`, a real numeric type, which proves the write-side conversion.

**36. What does on-demand DynamoDB cost for the 20-request exercise? Why are writes more expensive?**
About $0.000024 for Lambda plus DynamoDB, or ~$0.000044 including API Gateway (notebook figures). Writes are $1.25 per million WRU vs $0.25 per million RRU (5x), because a write must be durably replicated to a quorum across AZs. Strong reads double the read cost. An item under 1 KB costs 1 WRU to write; under 4 KB costs 0.5 RRU eventual or 1 RRU strong. (Caveat: AWS reduced on-demand prices in late 2024, but the ratios hold.)

**37. Durability: eleven nines and hardware failure rates?**
Eleven nines means a 10⁻¹¹ loss probability per object-year. With 10⁷ objects that's 10⁻⁴ losses per year, about one per 10,000 years, and it's an expected value. Drives fail at ~1–2% a year (Backblaze: SSD 0.98%, HDD 1.64%). At AWS fleet scale something is always failing, so durability comes from 3-AZ replication. DynamoDB uses SSDs for latency, not durability.

### D. Code-specific and "what if"

**38. What happens if you remove the sentinel check or move it after the regex?**
`__trigger_500__` isn't a valid UUID, so it would return 400 instead of 500. That's why the sentinel check comes first (repository.py:93–94, before 95).

**39. What if someone sends an uppercase UUID, or `?consistent=True`?**
The regex is lowercase-only, so an uppercase UUID returns 400 (malformed). The handler compares `== "true"` exactly, so `True` or `1` silently fall back to an eventual read. Improvements: normalize with `.lower()` and parse booleans leniently.

**40. Does the regex actually enforce UUID4?**
No. It checks the 8-4-4-4-12 lowercase hex shape only, not the version digit "4" or the variant bits. That's why all-zeros passes the format check and reaches DynamoDB, giving a 404. `save()` does generate UUID4s.

**41. What if DynamoDB throttles, the table is deleted, or IAM is wrong?**
`repository.py` doesn't catch `botocore.exceptions.ClientError`. After boto3's automatic retries (standard/legacy mode with exponential backoff), it raises `ProvisionedThroughputExceededException`/`ThrottlingException`, `ResourceNotFoundException` or `AccessDeniedException`. That propagates as an unhandled 500, visible in the logs and the Errors metric. A production fix would catch `ClientError` in the repository, map it to a domain error, return 503 with Retry-After for throttling, and add alarms.

**42. Suggest more break scenarios** (the professor asked "What do you think?"):
- Remove the IAM grant: AccessDenied gives a 500.
- Point `QUOTES_TABLE` at a wrong name: ResourceNotFound gives a 500.
- Remove `_to_dynamodb_safe`: the float TypeError makes POST 500.
- Remove `_json_default`: every GET 500s.
- Hot-key load on one `quote_id`, or burst above on-demand's previous peak: throttling, hidden by boto3 retries, so watch the ThrottledRequests widget.
- An item over 400 KB: ValidationException.
- Set the Lambda timeout to 1 s, or reserved concurrency to 1, then burst: timeouts/throttles giving 5xx/503.
- Read immediately after write with eventual consistency to try to observe staleness (rarely visible).
- Delete the table out-of-band, then run `cdk destroy`/`deploy` (drift).
- Malformed JSON body: 400.

**43. Why is the handler "deliberately thin" and why doesn't it import boto3?**
Separation of concerns. The handler translates between HTTP events and Python calls; business logic lives in strategy/factory, and persistence in the repository. This makes strategy/factory testable with zero AWS, and confines mocking to one boundary.

**44. What does `cdk synth` do vs `cdk deploy`? What's in `cdk.out`?**
`synth` runs `app.py` and produces the CloudFormation template (`Week2ShippingEstimatorStack.template.json`), plus asset manifests and a hashed copy of `lambda/` (`asset.<hash>/`). It's a cheap structural check. `deploy` uploads assets to the CDK bootstrap bucket and creates or updates the CloudFormation stack. `cdk.out` contains two asset hashes, which means the Lambda code was synthesized twice (identical copies of the four files).

**45. Cold starts: where do they show up in your data?**
- Consistency run: the first POST took 1171 ms.
- Break run: the first POST took 459 ms.
- Load test: max 1824.55 ms, versus min 111.56 ms.
- Dashboard: the API GW latency spike.

The INIT phase loads the Python runtime, imports modules and builds the boto3 resource (the Singleton). 128 MB also means proportionally little CPU. Mitigations: more memory, provisioned concurrency, SnapStart for Python, and fewer imports.

**46. How would you improve your load test?**
- Implement the actual assignment: POST 10, save the IDs, GET 10, optionally with `?consistent=true`.
- Record exact status codes (including 404/429/502/503) and exception types separately instead of folding them into "500".
- Use `perf_counter`.
- Report p50/p95/p99 and throughput.
- Add warm-up and ramp-up.
- Cross-check with Lambda `Throttles`, API GW `5XXError` and `4XXError`, and DynamoDB metrics.

**47. Throughput number?**
- PDF: 120 requests in 3.07 s, about 39 req/s (computed).
- MD draft: 22.39 req/s (120 in 5.36 s). Don't cite that one unless asked about the MD.

**48. Why are there two Lambda::Permission resources if the integration is shared?**
API Gateway needs permission to invoke the function for each route's source ARN. CDK's `HttpLambdaIntegration` adds one `lambda:InvokeFunction` permission per route that uses it, while the `AWS::ApiGatewayV2::Integration` itself is created once.

**49. What would a strongly consistent read *not* protect you from?**
Concurrent writers overwriting each other (lost updates); you'd need conditional writes or optimistic locking with a version attribute. Cross-region staleness in global tables. Strong reads are also not supported on GSIs. And it doesn't help during a leader outage, where the strong read may error, the A-vs-C trade-off in action.

**50. One-sentence takeaways the TA wants to hear:**
- "Week 2's real lesson is that state turns 'did my write succeed?' into a non-binary question."
- "PACELC, not CAP, explains my `get()` vs `get_strongly_consistent()`."
- "The 2x RCU is the reproducible number; latency differences at this scale are noise."
- "A production-correct Singleton made testing harder, and `importlib.reload` inside the mock is the fix."
- "Clients see generic 500s; the truth is in CloudWatch Logs."
- "A business error is not an AWS Error metric."


---

<a id="week-3"></a>

# INFO 7375 Week 3 Viva Notes: Monolith on AWS (Build, Break, Defend)

Sources analysed: `sd-monolith-2.ipynb` (Lecture 3, "Monolith Architecture", 24 Sep 2026), `sd-monolith-break.ipynb` ("Breaking the Monolith"), `REPORT.md` (draft, author "Rutuja"), **`INFO7375_Week3_Report_Vasu_Bhut.pdf` (the submitted report, 18 pages)**, and all code in `week3-monolith-4/week3-monolith-4/`. I also checked the raw Artillery outputs (`baseline.out`, `scenario-a/c/d.json`) against the report numbers.

> The TA grades the **PDF**. REPORT.md is an older draft, and some of its claims are wrong or unsupported (see section 6.4). If you're asked about a number, quote the PDF or the raw files.

---

## 1. Topic overview and learning objectives

**Theme:** take a "laptop" FastAPI e-commerce monolith, run it locally, move it to AWS with IaC (CDK, which builds "the house") and CodeDeploy (which moves in "the furniture"), seed it, load-test it, then break it on purpose to see how monoliths fail.

**Lab rhythm (README):** Build (cdk deploy, seed, verify /health, baseline Artillery run), then Break (4 failure scenarios), then Defend (a live TA interview, which is this viva).

**Learning objectives**
1. Know what a monolith is: one deployable unit, one process (here 2 uvicorn workers), one shared DB, one shared connection pool. Understand its pros and cons.
2. See the hidden infrastructure cost of a "simple" monolith. The instructor says about 57 resources; the actual stack has **49 CloudFormation resources** (the PDF says 49/49).
3. Infrastructure as Code (CDK and CloudFormation) and a deployment pipeline (S3 to CodeDeploy, using lifecycle hooks).
4. Debug in the cloud: SSM Session Manager (no SSH keys), systemd, journalctl, `ss -tlnp`, ALB target health, CodeDeploy lifecycle events.
5. Secrets management: Secrets Manager is the source of truth, never hardcode credentials or restore them from a stale backup.
6. Network isolation: RDS sits in private (isolated) subnets. You reach it only via EC2 or an SSM port-forward tunnel.
7. Load testing with Artillery: phases, arrival rate, weighted scenarios, CSV payload, and `ensure` thresholds (p99 < 300 ms, error rate < 1%).
8. Percentile latency (p50/p95/p99) and why averages hide the tail.
9. Monolith failure modes:
   - Connection-pool exhaustion (CPU stays low).
   - Cache stampede and in-process cache limits.
   - Head-of-line blocking through the shared pool (missing index).
   - Fault isolation via Strategy seams.
   - Memory blast radius (Scenario E, discussed only).
10. Design patterns in the code: Strategy (payment and shipping), Factory/registry, Repository/session factory, cache-aside, Dependency Injection (FastAPI `Depends`).
11. These seams set up Week 4 microservices: the Strategy interfaces become service boundaries.

---

## 2. Concepts taught in each notebook

### 2.1 `sd-monolith-2.ipynb` (Build)

**TOC:** fixing app bugs, deploy infra (cdk), CloudFormation outputs, "Is monolith a good design?", deploy app (CodeDeploy), fixing deployment bugs, SSM, health check, seeding, payload generation, load testing. Appendices: CodeDeploy redeploy, DB connection pools, connecting to RDS via psql.

**1. App bug fixes**
- **DB connection string:** `repository/database.py` reads `os.environ["DATABASE_URL"]`, which raises a KeyError if the variable isn't set. Export it, e.g. `postgresql://user:pass@localhost:5432/db`.
- **Duplicate index bug:** `Order.created_at` had `index=True` and also appeared in `Index("ix_orders_created_at", ...)` in `__table_args__`. `user_id` had `index=True` and also sat in the composite `Index("ix_orders_user_status", "user_id", "status")`. SQLAlchemy tried to create the same index twice and crashed. The rule: if a column is in an explicit `Index(...)`, remove `index=True`.
- **FastAPI vs uvicorn:**
  - FastAPI is an ASGI framework built on Starlette and Pydantic. It auto-generates OpenAPI docs at `/docs` and supports sync and async handlers.
  - Uvicorn is the ASGI server.
  - ASGI is async: one worker handles many concurrent requests by yielding during I/O. WSGI (Flask/Django classic) is synchronous, one request per thread.
  - `--workers 2` means two separate processes, each with its **own pool and its own in-process LRU cache**.
- **Extras:** `uvicorn[standard]` pulls in uvloop (a libuv-based event loop, 2-4x faster) and httptools. `uv` (Astral's Rust package manager) is a different, unrelated tool.

**2. Health endpoint.** It returns `status`, `db{status,ping_ms}`, `connection_pool{pool_size,checked_out,overflow,checked_in}`, `cache{hits,misses,hit_rate,size,max_size=500,ttl_s=300}` and `instance{hostname,python,pid}`.
- Why `overflow = -19` at idle: SQLAlchemy's `QueuePool.overflow()` returns `checked-out total minus pool_size`. With 1 connection open and pool_size 20, that's 1 - 20 = -19. A negative value means "this many more connections can be created before overflow is used".

**3. Migrating with CDK**
- Fix for newer CDK versions: `InstanceTarget` moved to `aws_elasticloadbalancingv2_targets` (`targets.InstanceTarget(instance, 8000)`).
- The BucketDeployment construct was removed. Its Lambda is hardcoded to Python 3.9 in CDK 2.155.0, while the bundled AWS CLI's urllib3 uses `X | Y` union types (3.10+), so it throws a TypeError. Workaround: zip `app/` manually and `aws s3 cp` it to the artifact bucket.
- Run `cdk synth`, then `cdk deploy`. The ALB and RDS take the longest. The instructor's deploy took about 466 s.

**4. "Is monolith a good design?"** The infrastructure inventory:
- VPC
- EC2 t3.medium
- ALB
- RDS db.t3.micro PG15
- Secrets Manager
- S3 artifact bucket (versioned, which CodeDeploy needs)
- CodeDeploy
- CloudWatch (dashboard, 3 alarms, SNS, log groups)
- IAM roles

The punchline: "The monolith is simple in code. It is not simple in infrastructure." The notebook compares this with Week 2's Lambda + DynamoDB.

*Notebook text vs actual `stack.py` (gotcha material):*
- The notebook says NAT Gateway, Amazon Linux 2, `AllAtOnce`, an RDS CPU alarm and about 57 resources.
- The code says `nat_gateways=0`, `PRIVATE_ISOLATED` subnets, `AMAZON_LINUX_2023`, `ONE_AT_A_TIME`, alarms on EC2 CPU / ALB target 5xx / ALB p99, and 48 template resources (49 with the stack itself).

**5. CodeDeploy**
- `aws deploy create-deployment --s3-location bucket=$BUCKET,key=app/app.zip,bundleType=zip`.
- Debug with `get-deployment`, `list-deployment-instances` and `get-deployment-instance`, which shows the lifecycle events.

**6. Deployment debugging (the "Sherlock" section)**
- `ValidateService` failed with "validate.sh failed to complete in 30 seconds".
- Over SSM: systemd said `active`, but nothing was listening on 8000.
- `app.log` showed `ValueError: invalid literal for int() with base 10: 'null'`, because `.env` had `DATABASE_URL=...@null:null/null`.
- **Root cause:** a backup/restore ordering bug. `before_install.sh` copied whatever `.env` existed (good or bad) to `/tmp/.env.backup`, and `after_install.sh` blindly restored it. The design had no source of truth, and a fresh instance (e.g. after an ASG replacement) would get a placeholder URL.
- After the manual fix, the ALB returned **503**. That page is ALB-generated and means the target group has no healthy or registered targets.
  - `describe-target-health` came back empty.
  - The deployment group used `WITH_TRAFFIC_CONTROL`. The failed deployment left the instance deregistered (BlockTraffic happened, AllowTraffic was skipped).
  - Stopgap: `aws elbv2 register-targets`.
  - Correct fix: a fresh deployment.
- **Real fix:** `after_install.sh` now resolves `DbSecretArn` from the CloudFormation stack outputs and fetches live credentials from Secrets Manager with `jq` on every deploy. It URL-encodes the password and fails fast if any field is empty. The backup/restore logic was deleted, and `cloudformation:DescribeStacks` (scoped to the stack ARN) was added to the EC2 role.
- Target health states to know:
  - Empty: not registered.
  - `Target.FailedHealthChecks`: the ALB can reach the instance, but the health check fails.
  - `Target.Timeout`: usually a security group is blocking.
  - `healthy` but still 503: a listener or rule problem.
- Binding: an app on `127.0.0.1` would work from SSM but not from the ALB. It must bind `0.0.0.0`.
- After stopping and starting EC2, expect a **502** while the target is booting. Stopped RDS restarts automatically after 7 days.

**7. Seeding**
- The laptop can't reach RDS (private subnet; "all databases live on private subnets").
- `scripts/seed.py` isn't in the CodeDeploy bundle, because only `app/` is zipped.
- Option A is an SSM port-forward (`AWS-StartPortForwardingSessionToRemoteHost`, local 5433 to RDS 5432). Option B is to copy `seed.py` via S3 and run it on EC2.
- `source .env` doesn't export variables. Use `export`, or `set -a; source .env; set +a`.
- The seed creates 1,000 products, 500 users and 5,000 orders.
- The notebook's cost table for 12 idle hours is about $0.85. Stopping EC2 and RDS reduces it to storage only.

**8. Payload**
- `gen_payload.py` runs `SELECT id FROM users ORDER BY random() LIMIT 200` and `SELECT id FROM products WHERE stock_count > 5 ORDER BY random() LIMIT 200`, then writes 500 random pairs. The file has 501 lines with the header.
- The instructor's "devilish" homework: the EC2 role lacks `s3:PutObject`, so uploading the payload from EC2 failed. Students had to find their own way to get the payload onto the laptop.
- Your files: `payload.csv` has 501 lines, 181 distinct users and 188 distinct products.

**9. Load testing:** four phases, about 9 minutes (see 3.4). Weights: browse 70, single product 10, place order 18, health 2. Thresholds: `ensure: p99: 300, maxErrorRate: 1`. Watch EC2 CPU, ALB p99 (target under 300 ms), RDS connections and ALB request count.

**10. The instructor's own baseline results**
- 40,350 requests; 200 = 32,909, 201 = 6,438, 404 = 25, 409 = 826; 152 ERR_SOCKET_TIMEOUT.
- p50 19.1 ms, p95 90.9 ms, p99 144 ms, max 1,101 ms; 75 rps.
- Problem outcomes: (25 + 826 + 152) / 40,350 = **2.49%**, so his run **fails** maxErrorRate. His 409s were about 11% of orders, suspected low inventory.
- CloudWatch: EC2 CPU 16.36%, ALB p99 spike to 675 ms, RDS connections 13 to 26, zero 5xx. Verdict: passes on latency, fails on error rate, and the setup is "a Dyson vacuum to pick up a spider".
- He disregarded an earlier bump caused by `$randomInt` (should be `$randomNumber`).

**Side note: percentiles**
- p50 is the typical user. p99 is the unlucky user. max is the single worst request.
- The mean hides the tail: 999 requests at 10 ms plus one at 5 s averages about 15 ms.
- Artillery gates on p99.

**Appendix II: connection pools**
- RDS PostgreSQL `max_connections` is about `DBInstanceClassMemory / 9531392`, so roughly 80-110 on a db.t3.micro (1 GB).
- Each PG connection is a forked backend process with its own memory, even when idle. Setup costs a TCP handshake, auth and session setup (tens of ms).
- Traffic spikes plus per-request connections mean "too many connections" errors. A pool reuses a small set of connections.
- DynamoDB needs no pool: stateless HTTPS requests signed with SigV4, no server-side session, request-level throttling. RDS is stateful TCP to a real process.
- RDS Proxy is the managed alternative to pgbouncer.

**Appendix III: psql**
- Never open 5432 to your IP ("old testament rule"). Go through SSM to EC2, then `set -a; source /opt/app/.env; set +a`, then `psql $DATABASE_URL`.
- Investigate 409s with `SELECT id, stock_count FROM products WHERE stock_count < 20`.
- Class discussion question: what business use cases require migrating "your laptop" to the cloud?

### 2.2 `sd-monolith-break.ipynb` (Break)

TOC: A pool exhaustion, B cache stampede, C missing index / slow query, D "User Brain Damage" (payment failure injection), E memory pressure / GC thrash (discussed only). Then IV Defend phase (the live TA interview: hard questions and "what-if" hypotheticals; your own evidence, not the instructor's).

**Scenario A: connection pool exhaustion.** This is "the most important break". The system falls over while EC2 CPU stays low.
- Step 1: `sed -i 's/DB_POOL_SIZE=20/DB_POOL_SIZE=5/' /opt/app/.env`, restart, check `pool_size: 5` in /health.
  - With 2 workers that gives 10 connections, which the instructor found enough for 100 rps. The pool never saturated.
- Then pool = 1 and Peak raised to 200 arrivals/s. Note: `max_overflow` stayed at 5 (see the gotcha in Q8).
- Expected signals:
  - p99 climbs while p50 stays stable. That's the classic pool-exhaustion signature.
  - ERR_SOCKET_TIMEOUT.
  - Possibly no 5xx, because Artillery's socket times out before FastAPI responds.
  - EC2 CPU stays low.
- Instructor's table: baseline (pool 20) had 243 timeouts, p99 100 ms, 0 5xx, low CPU. Scenario A (pool 1) had 5,148 timeouts, p99 about 2,000 ms, 0 5xx, low CPU. His conclusion: "about 20x more timeouts, 20x worse p99, the bottleneck was DB connections."
- Lessons:
  - Pool size is per process, so total connections = workers × (pool_size + max_overflow).
  - Restore the load to 100 rps afterwards so scenarios stay comparable.
  - Reading summaries: `artillery report` no longer works; use the JSON `aggregate`, `tee`, or grep.
  - Interview tip: ask "what's your p99?", not "what's your average?"

**Scenario B: cache stampede.**
- Restart the service (flushes the in-process cache), then fire `artillery quick --count 300 --num 1 http://$ALB_DNS/products/`. The trailing slash avoids a 307 redirect. That's 300 VUs × 1 request each.
- `--count 300 --num 300` would be 90,000 sustained requests, not a burst. You can tell from `vusers.session_length` of about 157 s.
- Instructor's result: 300 × 200, p50 19.9, p95 115.6, p99 127.8, max 144 ms. Warm rerun: p95 87.4, p99 111.1. Cache stats: hits 300, misses 10, hit_rate 0.975.
- Lessons:
  - The in-process cache works on one instance, and warmup is fast.
  - It **does not survive restarts and is not shared across workers or instances**.
  - With a second EC2, DB load doesn't fall because each instance warms its own cache. That's the argument for ElastiCache.

**Scenario C: missing index / slow query.**
- During Peak, `DROP INDEX ix_orders_user_status;`.
- Then run a dozen times: `SELECT COUNT(*) FROM orders o JOIN order_items oi ON o.id=oi.order_id WHERE o.user_id=(SELECT id FROM users LIMIT 1);`.
- Restore with `CREATE INDEX ix_orders_user_status ON orders (user_id, status);`.
- Alternative: `pg_sleep(5)` injection, killed with `pg_cancel_backend`.
- Concept: **head-of-line blocking through the shared pool**. Slow order queries hold connections longer, so product queries wait, even though they share no code path.
- Instructor: p99 about 100 to 211.7 ms, RDS connections 31 (overflow in use), RDS CPU flat (dataset too small), same request count.
- The lesson: "no blast-radius containment in a monolith; microservices with separate pools give failure isolation."

**Scenario D: "User Brain Damage".**
- `echo 'PAYMENT_STUB_FAIL_RATE=0.2' >> /opt/app/.env`, restart, run the standard load. `StubStrategy` reads the variable at construction.
- Expected: `402` on /orders/, products unaffected. "Strategy pattern payoff": behaviour changes with one env var and zero code changes. The same mechanism gives feature flags, A/B tests, gradual rollouts and chaos engineering.
- The instructor's notebook says watch ALB 5xx "should appear". **Wrong:** 402 is a 4xx, so nothing shows on the 5xx panel.
- Instructor: 402 = 558, 201 = 2,097, so 558 / 2,655 = 21%. 409 = 4,395. Products 200 = 84,753 (his run had a different browse flow).
- Takeaway: "Clean errors are isolated; crashes are not."
- Restore with `sed -i '/PAYMENT_STUB_FAIL_RATE/d' /opt/app/.env`.

**Scenario E: memory pressure (not run).**
- Python uses reference counting plus a cyclic GC, so you don't get the dramatic JVM/Node-style GC-pause signature. Faking it with `bytearray(2GB)` is contrived, and an OOM on the t3.medium (4 GB) could hang the instance.
- Write-up: a memory leak in any module crashes the whole uvicorn process (payment, products, orders and health all at once). That's the monolith blast radius. The fix is separate processes (microservices).

### 2.3 Monolith theory (be ready beyond the notebooks)

**Monolith:** one codebase, one build artifact, one deployable, one runtime process (or pool of identical processes), usually one shared database.

**Pros:**
- Simple to develop, test, debug and deploy (a single artifact).
- In-process calls (ns-µs, versus network ms).
- ACID transactions across modules: an order and its stock decrement commit in one transaction.
- One place to observe.
- Low operational overhead at small scale.
- Easy refactoring across modules.

**Cons:**
- **Blast radius:** a crash, leak or slow query degrades everything (Scenarios C and E).
- Shared resources: connection pool, threadpool, CPU, memory, GIL.
- You can only scale the whole unit, not the hot module.
- Deploy coupling: any change redeploys everything.
- Team coupling and tech-stack lock-in.
- Long build and test cycles as the code grows.

**Scaling:**
- Vertical: a bigger EC2/RDS. Simple, but capped and with a single point of failure.
- Horizontal: an ASG behind the ALB. Needs **stateless** instances, so the in-process cache and the on-disk .env become problems. DB connections multiply: instances × workers × (pool + overflow) must stay below max_connections, so use RDS Proxy or pgbouncer. The DB becomes the bottleneck, so add read replicas, then caching.

**Modular monolith:** clean internal seams (like the Strategy classes here) give most of the code-level benefit without network costs. You can extract services later (Week 4).

**Failure-mode vocabulary:**
- Resource exhaustion (pools, threads, file descriptors, ports).
- Thundering herd / cache stampede.
- Head-of-line blocking.
- Cascading failure.
- Blast radius.
- Fail-fast (`pool_timeout=5`).
- Liveness vs readiness.

---

## 3. Lab architecture

### 3.1 Text diagram
```
 Laptop (Artillery, AWS CLI, SSM plugin)
     | HTTP :80                          | SSM (no inbound ports) / SSM port-forward 5433->RDS:5432
     v                                   v
+------------------------------ MonolithVpc (2 AZs) ------------------------------+
|  Public subnets (x2)                                                            |
|   [ALB "MonolithAlb", internet-facing]  --HTTP 8000-->  [EC2 t3.medium AL2023]  |
|    AlbSg: 80, 443 from 0.0.0.0/0        (TargetGroup       Ec2Sg: 8000 from AlbSg|
|    Listener :80 -> MonolithTg           health /health)          22 from 0.0.0.0/0|
|                                                       systemd "monolith":       |
|                                                       uvicorn --workers 2       |
|                                                       |- worker1: FastAPI, LRU cache, SQLA pool(20+5)
|                                                       `- worker2: FastAPI, LRU cache, SQLA pool(20+5)
|                                                            | TCP 5432           |
|  Private ISOLATED subnets (x2, no NAT, no internet)        v                    |
|                                           [RDS PostgreSQL 15 db.t3.micro, 20GB,  |
|                                            encrypted, single-AZ, 0-day backups]  |
|                                            RdsSg: 5432 from Ec2Sg only           |
+---------------------------------------------------------------------------------+
 Regional services reached by EC2 over the IGW (public IP; no VPC endpoints):
   Secrets Manager (DbSecret)  S3 ArtifactBucket  CodeDeploy  CloudWatch (logs/metrics) SSM
 Observability: Dashboard "Info7375-Week3-Monolith" (6 widgets), 3 alarms -> SNS AlertTopic,
                LogGroup /info7375/week3/app (1 week)
```

### 3.2 Request flow
1. Client sends GET/POST to the ALB DNS on :80.
2. The listener forwards to MonolithTg, which targets EC2:8000.
3. Uvicorn (2 processes sharing the listening socket; the kernel spreads connections between them) accepts the request, and Starlette/FastAPI routes it.
4. Sync `def` endpoints run in the AnyIO threadpool, about 40 threads per worker by default.
5. `Depends(get_db)` creates a `SessionLocal()`. A pool connection is checked out lazily, only at the first query.
6. `/products/`: cache-aside. Check the in-process LRU. On a hit, return without touching the DB. On a miss, query, then `cache.set`.
7. `/orders/` POST:
   1. Look up the user by PK.
   2. Look up each product by PK, checking stock (409 if short, 404 if missing).
   3. Get a shipping quote via ShippingCalculator (Strategy).
   4. Insert the Order and `flush()` to get its id.
   5. `PaymentProcessor.charge()` via PaymentStrategy, which in the stub sleeps 50 ms **while holding the DB connection and an open transaction**.
   6. On failure: rollback and 402.
   7. On success: add OrderItems, decrement stock, invalidate `product:{id}` in **this worker's** cache, commit, return 201.
8. The response passes back through the logging middleware (JSON log line) to the ALB and the client.

### 3.3 CDK constructs (`cdk/stack.py`, class `MonolithStack`; `cdk/app.py` creates stack id `Week3MonolithStack`, default region us-east-1)

| Construct | Key settings | Lines |
|---|---|---|
| `ec2.Vpc "MonolithVpc"` | max_azs=2, **nat_gateways=0**; subnets Public /24 and Private **PRIVATE_ISOLATED** /24 | 27-43 |
| `AlbSg` | ingress 80 and 443 from any IPv4 (no 443 listener exists) | 46-53 |
| `Ec2Sg` | 8000 from AlbSg; **22 from 0.0.0.0/0** ("SSH for lab debugging") | 55-64 |
| `RdsSg` | allow_all_outbound=False; 5432 from Ec2Sg | 66-72 |
| `rds.DatabaseSecret "DbSecret"` | username appuser (generated password; SecretTargetAttachment adds host, port, dbname, engine) | 75 |
| `rds.DatabaseInstance "MonolithDb"` | PG 15, t3.micro, isolated subnets, `database_name="monolithdb"`, multi_az=False, 20 GB, encrypted, no deletion protection, RemovalPolicy.DESTROY, backup 0 days, PI off, exports postgresql logs | 77-100 |
| `iam.Role "Ec2Role"` | managed: CloudWatchAgentServerPolicy, AmazonSSMManagedInstanceCore, **AmazonS3ReadOnlyAccess** (account-wide read); `db_secret.grant_read`; `cloudformation:DescribeStacks` on `stack/Week3MonolithStack/*` (the fix) | 103-130 |
| `logs.LogGroup "AppLogs"` | `/info7375/week3/app`, retention ONE_WEEK | 133-138 |
| User data | yum installs python3.11, pip, postgresql15, git, jq, ruby, wget, CloudWatch agent, CodeDeploy agent (`aws-codedeploy-<region>` installer); pip-installs deps; CW agent config (namespace Info7375/Week3, cpu/mem/disk, ships `/opt/app/logs/app.log`); fetches the secret and writes `.env` (**password not URL-encoded here**); writes the systemd unit | 141-234 |
| `ec2.Instance "MonolithEc2"` | t3.medium, **Amazon Linux 2023**, public subnet, gp3 20 GB root | 237-260 |
| `ApplicationLoadBalancer "MonolithAlb"` | internet-facing, AlbSg | 264-269 |
| `ApplicationTargetGroup "MonolithTg"` | port 8000 HTTP, `targets.InstanceTarget(instance, 8000)`; health check `/health`, codes 200, interval 30 s, healthy 2, unhealthy 3, timeout 5 s; deregistration delay 30 s | 271-286 |
| Listener `HttpListener` | port 80, default forward to the TG | 289-293 |
| SNS `AlertTopic` | "Info7375-Week3-Alerts" | 296 |
| Alarm `HighCpuAlarm` "Week3-HighCPU" | EC2 CPUUtilization avg > 80 for 3×1 min | 300-314 |
| Alarm `Alb5xxAlarm` "Week3-5xxErrors" | `HTTPCode_Target_5XX_Count` sum > 10, 2 periods, missing = not breaching | 317-332 |
| Alarm `AlbLatencyAlarm` "Week3-HighLatency" | `TargetResponseTime` p99 > 1.0 s for 3 periods | 335-350 |
| `cw.Dashboard "MonolithDashboard"` "Info7375-Week3-Monolith" | 6 widgets: EC2 CPU, ALB RequestCount (Sum/min), ALB TargetResponseTime p50/p99, **HTTPCode_Target_5XX_Count**, RDS CPU, RDS DatabaseConnections (Average/min) | 353-425 |
| `s3.Bucket "ArtifactBucket"` | DESTROY + `auto_delete_objects` (a custom-resource Lambda empties it), versioned, SSE-S3, BLOCK_ALL; `grant_read(ec2_role)` | 429-437 |
| BucketDeployment | commented out (Python 3.9 Lambda vs urllib3 issue) | 439-494 |
| `CodeDeployRole` | managed `service-role/AWSCodeDeployRole` | 498-506 |
| `ServerApplication "MonolithApp"` | `info7375-week3-monolith` | 508-511 |
| `ServerDeploymentGroup "MonolithDG"` | `week3-monolith-dg`, EC2 tag `aws:cloudformation:stack-name = <stack>`, **ONE_AT_A_TIME**, auto-rollback on failed and stopped deployments, `load_balancers=[LoadBalancer.application(target_group)]`, which gives WITH_TRAFFIC_CONTROL, in-place | 513-532 |
| Outputs | AlbDns, Ec2InstanceId, DbSecretArn, DbEndpoint, ArtifactBucketName, CodeDeployAppName, CodeDeployDGName, DashboardUrl | 535-559 |

Synthesized template resource counts (`cdk.out/Week3MonolithStack.template.json`):
- 3 alarms, 1 dashboard, CodeDeploy app + DG.
- 1 instance + instance profile.
- VPC, IGW, VPCGatewayAttachment, 4 subnets, **4 route tables**, 4 associations, 2 routes.
- 3 SGs + 2 SG ingress resources.
- ALB + listener + TG.
- 3 IAM roles + 1 policy.
- 1 Lambda (auto-delete objects) + Custom::S3AutoDeleteObjects.
- Log group, DB instance, DB subnet group, bucket + bucket policy, SNS, Secret + SecretTargetAttachment, CDK Metadata.

That's 48 resources, plus the stack itself = **49**, which matches the PDF.

`cdk.json`: `"app": "python app.py"`, region us-east-1, feature flags. `requirements.txt`: aws-cdk-lib>=2.130.0, constructs>=10.

Note: `cdk.out/asset.b3b09…` holds an **older** app bundle, from before your fixes: the backup/restore scripts, the old orm.py, and no driver rewrite in database.py. It's stale synth output, not what CodeDeploy deployed.

### 3.4 Deployment pipeline
```
cdk synth -> CloudFormation template -> cdk deploy (49 resources; ~8-10 min)
  -> EC2 user-data bootstraps (python3.11, agents, .env from Secrets Manager, systemd unit)
zip app/ (Compress-Archive on Windows) -> aws s3 cp app.zip s3://$BUCKET/app/app.zip
aws deploy create-deployment (app info7375-week3-monolith, DG week3-monolith-dg)
CodeDeploy agent on EC2 pulls the bundle and runs appspec.yml (files: / -> /opt/app, overwrite):
  [BeforeBlockTraffic] BlockTraffic (deregister from TG) [AfterBlockTraffic]
  ApplicationStop -> DownloadBundle
  BeforeInstall  before_install.sh (60s): systemctl stop monolith || true
  Install        copy files to /opt/app
  AfterInstall   after_install.sh (120s): pip3.11 install -r requirements.txt; describe-stacks ->
                 DbSecretArn; get-secret-value; jq parse; URL-encode password; validate non-empty;
                 write /opt/app/.env (DB_POOL_SIZE=20, DB_POOL_MAX_OVERFLOW=5, AWS_REGION, LOG_LEVEL);
                 mkdir logs; write systemd unit (stdout/stderr -> /opt/app/logs/app.log); daemon-reload; enable
  ApplicationStart start_app.sh (60s): systemctl start; sleep 10; fail if not active (dump journalctl)
  ValidateService  validate.sh (30s): up to 6 tries of curl -sf --max-time 5 /health, parse status ok|degraded
  [BeforeAllowTraffic] AllowTraffic (register to TG) [AfterAllowTraffic]
```
**Gotcha in `validate.sh`:** the retry loop can take up to 6 × (5 s curl + 5 s sleep), about 60 s. The appspec hook timeout is **30 s**. That's exactly why the instructor's deployment failed with "failed to complete in 30 seconds" when the app wasn't up.

Your deployment id: **d-UFUVFP0WL** (PDF Figure 7). /health through the ALB afterwards returned 200 with ping 2.7 ms.

---

## 4. Code walkthrough (paths under `week3-monolith-4/week3-monolith-4/`)

### `app/main.py`
- **Logging:** structured JSON via `pythonjsonlogger.JsonFormatter("%(asctime)s %(levelname)s %(name)s %(message)s")` on both a StreamHandler and a FileHandler(`logs/app.log`) (lines 17-29). Level comes from `LOG_LEVEL`.
  - On EC2, systemd also appends stdout to the same `app.log`, so every line is written **twice**. You can see the duplicated lines in the local `logs/app.log`.
- **`lifespan`** (asynccontextmanager, lines 35-40): logs "Starting up", runs `Base.metadata.create_all(bind=engine)` to create tables if missing (no migrations, although alembic is in requirements), and logs "Shutting down" on exit.
- **`FastAPI(title="Info7375 Week 3 - Monolith", lifespan=lifespan)`.**
- **Middleware `log_requests`** (lines 53-67): times each request and logs method, path, status_code and duration_ms.
- **`global_exception_handler(Exception)`** (lines 71-74): logs `unhandled_exception` and returns **500** `{"detail": "Internal server error"}`.
  - A SQLAlchemy pool `TimeoutError` would therefore become a 500, a target 5xx visible in CloudWatch.
  - **Zero target 5xx in Scenario A means no request ever hit the 5 s pool_timeout.** The failures were client-side (see 6.3).
- **Routers:** `health.router` (no prefix), `products.router` prefix `/products`, `orders.router` prefix `/orders`.

### `app/repository/database.py` (Repository / data-access layer)
- `DATABASE_URL = os.environ["DATABASE_URL"]` (line 18) fails fast with a KeyError.
- **Your addition (lines 19-22):** rewrites `postgresql://` and `postgres://` to `postgresql+psycopg2://`. This pins the driver explicitly (both psycopg2-binary and psycopg3 are in requirements) and accepts Heroku-style `postgres://`, which SQLAlchemy 1.4+ rejects.
- `POOL_SIZE = int(os.getenv("DB_POOL_SIZE","20"))` and `MAX_OVERFLOW = int(os.getenv("DB_POOL_MAX_OVERFLOW","5"))` (lines 24-25).
- `create_engine(..., pool_size, max_overflow, pool_pre_ping=True, pool_timeout=5, pool_recycle=300, echo=False)` (lines 30-38). QueuePool per process.
  - `pool_pre_ping`: test the connection on checkout, so stale connections are replaced.
  - `pool_timeout=5`: fail fast.
  - `pool_recycle=300`: recycle connections every 5 minutes.
- `SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)` and `Base = declarative_base()` (deprecated import path, `sqlalchemy.ext.declarative`).
- `get_db()` (lines 44-50): FastAPI dependency generator. It yields a session and always closes it in `finally`, which returns the connection to the pool.
- `check_db_connection()` (lines 53-69): `SELECT 1` timed into `ping_ms`. On exception it returns `status: error, detail`. It uses the **same pool**.
- `get_pool_stats()` (lines 72-80): `pool.size()`, `checkedout()`, `overflow()`, `checkedin()`.

### `app/models/orm.py`
- `new_uuid()`: String(36) UUID PKs.
- **Product:** id, name, description, price, `stock_count` (default 100), `category` (index=True), `weight_kg` (used by weight-based shipping), created/updated. `__table_args__ = Index("ix_products_category_price","category","price")`.
- **User:** id, `email` (unique + index), name, created_at.
- **Order:** id, `user_id` FK (**index=True removed, the fix**), `status` default "pending" (you have no single-column status index; the instructor's version kept `index=True` on status), total_amount, shipping_cost, `payment_provider` (which PaymentStrategy was used), `shipping_method` (which ShippingStrategy), created/updated. `__table_args__ = (Index("ix_orders_user_status","user_id","status"), Index("ix_orders_created_at","created_at"))` (lines 72-75).
- **OrderItem:** id, `order_id` FK index=True, `product_id` FK (**not indexed**), quantity, `unit_price` (price at time of order).
- Relationships: User↔Order, Order↔OrderItem (`cascade="all, delete-orphan"`), Product↔OrderItem.
- The docstring states the intent: all models share one engine/session, and therefore one pool, which is the Break-phase bottleneck.

### `app/routes/health.py`
- Docstring: "/health uses the SAME connection pool as application queries. If the pool is exhausted, /health also fails, which is correct. A health check that bypasses the pool gives false confidence." It also explains liveness (systemd) vs readiness (this endpoint).
- Status logic (lines 30-38):
  - DB error: `"error"` + **503**.
  - `ping_ms > 500`: `"degraded"` + 200.
  - Otherwise `"ok"` + 200.
- Payload adds the cache stats and instance hostname/python/pid. The pid tells you which uvicorn worker answered.
- Trade-off: because the ALB health check depends on the DB, a DB outage makes the ALB mark the only target unhealthy after 3 × 30 s, so the whole site returns ALB 503, including cache-only reads that could have been served. That's a deep-health-check cascade risk.

### `app/routes/products.py` (cache-aside)
- `ProductResponse` is a Pydantic model (`from_attributes`). `from_orm` is deprecated in Pydantic v2; `model_validate` replaces it.
- `GET /products/` `list_products(category, limit=20 (1..100), offset>=0)`:
  - Key `products:{category}:{limit}:{offset}`.
  - Hit: return. Miss: `db.query(Product)[.filter(category)].offset().limit().all()`, then `cache.set`.
  - No ORDER BY, so pagination order isn't deterministic.
- `GET /products/{product_id}`: key `product:{id}`. A miss queries by PK; not found gives 404.
- Docstring says "80% of load". The actual weights are 70 + 10 = 80% product reads.
- **Load-test detail:** `offset={{ $randomNumber(0,45) }}` with limit 20 means only **46 distinct list keys**, and only the first ~65 rows are ever listed. That's why the list cache hit rate is very high.

### `app/routes/orders.py` (write path, both Strategy seams)
- Request model: `CreateOrderRequest(user_id, items: list[OrderItemRequest(product_id, quantity>=1)] min 1, card_token="tok_test", shipping_method="flat_rate")`. Response: `OrderResponse`.
- `POST /orders/` `create_order(req, db=Depends(get_db), payment: PaymentProcessor = Depends(get_payment_processor))` (lines 62-143):
  1. User by PK, else 404.
  2. For each item, product by PK (else 404). If `stock_count < quantity`, **409** "Insufficient stock". Accumulate subtotal and weight.
  3. `get_shipping_calculator(req.shipping_method).quote(total_weight, n_items)`. Called directly, not via Depends.
  4. Create the `Order(status="pending", total=subtotal+shipping)`, `db.add`, `db.flush()` to get the id (an open transaction).
  5. `payment.charge(amount, card_token, order_id)`. If it fails: `db.rollback()`, log `payment_failed`, **402** "Payment failed".
  6. Set status "confirmed" and payment_provider. Add OrderItems, `product.stock_count -= qty`, `invalidate(f"product:{id}")`. Commit, refresh, log `order_created`, return 201.
- `GET /orders/{order_id}`: PK lookup, else 404.
- **Notable issues (good viva material):**
  - **Race condition / lost update:** the stock check and decrement are read-modify-write with no `SELECT ... FOR UPDATE`, no atomic `UPDATE ... SET stock = stock - 1 WHERE stock >= 1`, and no version column. Two concurrent orders can both pass the check and oversell.
  - **The 409 isn't a DB "conflict"**: it's an application stock check, i.e. inventory depletion.
  - **The DB connection and transaction are held across the payment call:** 50 ms stub sleep, or a real Stripe network call. That inflates connection hold time, so pool pressure grows with payment latency. A better design: reserve stock, commit, then pay with an idempotency key, or use the outbox/saga pattern.
  - **Cache invalidation is incomplete:** only `product:{id}` is evicted, and only in the worker that handled the order. The other worker's copy, and every `products:...` list page, keep stale `stock_count` for up to 300 s TTL.
  - An unknown `shipping_method` makes `get_shipping_calculator` raise **ValueError**, which becomes a 500. It should be a 422 or 400.
  - An unknown `PAYMENT_PROVIDER` raises ValueError in the dependency, so every order returns 500. With `PAYMENT_PROVIDER=stripe` and no key, the `StripeStrategy` constructor raises EnvironmentError, also 500.

### `app/services/cache.py` (in-process LRU, "intentional weak point")
- `LRUCache(maxsize=500)` from cachetools, a separate `_timestamps` dict for the 300 s TTL, and a `threading.Lock`.
- `_hits` and `_misses` are module-level counters, **per process**.
- `get(key)`: under the lock, if the timestamp is fresh and the value isn't None, count a hit and return it. Otherwise count a miss and return None.
- `set(key, value)`, `invalidate(key)`, `stats()` (hit_rate rounded to 3 places, size, max_size, ttl_s).
- **Caveats:**
  - `_timestamps` is never pruned when the LRU evicts, so it's a slow memory leak.
  - `stats()` reads without the lock (minor).
  - **No single-flight / request coalescing**: the lock covers only dict operations, not the miss, DB, set sequence, so concurrent misses on a cold key all hit the DB. That's the stampede.
  - No TTL jitter.
  - `cachetools.TTLCache` would do TTL natively.
- Docstring: "ElastiCache (Week 6) exists not as a performance optimisation but as a correctness requirement once you have more than one instance."

### `app/services/payment/strategies.py` (Strategy + Factory/registry + Context)
- `@dataclass PaymentResult(success, transaction_id, provider, amount_charged, duration_ms, error=None)`.
- `PaymentStrategy(ABC)`: `@abstractmethod process(amount, card_token, order_id) -> PaymentResult` ("must be idempotent on order_id") and abstract property `provider_name`.
- `StripeStrategy`: requires `STRIPE_SECRET_KEY`, else EnvironmentError. `stripe.Charge.create(amount=int(amount*100), currency="usd", source=card_token, idempotency_key=order_id, metadata)`. Exceptions are caught and return `success=False`; it never raises.
- `StubStrategy` (lines 96-133): the default.
  - `_fail_rate = float(os.getenv("PAYMENT_STUB_FAIL_RATE","0"))`, `_latency_ms = float(os.getenv("PAYMENT_STUB_LATENCY_MS","50"))`.
  - `process`: `time.sleep(latency)`. If `random.random() < fail_rate`, return failure "Stub: injected failure". Otherwise success with `stub_<hex16>`.
- `PaymentProcessor` (Context, lines 137-159): holds a strategy, `charge()` logs `payment_attempt` and `payment_result` and delegates to `process()`. It never imports concrete classes.
- `PAYMENT_STRATEGIES = {"stripe": StripeStrategy, "stub": StubStrategy}` (registry) and `get_payment_processor()` (FastAPI dependency) reading `PAYMENT_PROVIDER` (default "stub").
- A new strategy object is built **per request**. Env vars are read per request from the process environment, which systemd sets at service start, so changing .env needs a restart.
- Extension rule: "Adding a new provider = one new class + one dict entry. Zero changes elsewhere" (Open/Closed principle).

### `app/services/shipping/strategies.py`
- `ShippingQuote(cost, method, eta_days)`. `ShippingStrategy(ABC)`: `calculate(weight_kg, item_count)` and `method_name`.
- Concrete strategies:
  - `FlatRateStrategy`: $5.99, 5 days.
  - `WeightBasedStrategy`: $2.99 + $1.50/kg, 3 days.
  - `ExpressStrategy`: $19.99, 1 day, "added without touching ShippingCalculator".
- `ShippingCalculator.quote()` is the Context. Registry `SHIPPING_STRATEGIES` and factory `get_shipping_calculator(method="flat_rate")`.
- The load test always uses `flat_rate`.

### `app/appspec.yml` and `scripts/codedeploy/*.sh`
See 3.4. `before_install.sh` and `after_install.sh` contain the instructor's (`#~dk`) fix: backup/restore commented out, Secrets Manager fetch added.

### `app/requirements.txt`
fastapi>=0.110, uvicorn[standard]>=0.27, sqlalchemy>=2.0, psycopg2-binary, psycopg[binary], alembic, python-json-logger, cachetools, pydantic>=2, boto3, stripe.

### `scripts/seed.py`
- `create_engine(DATABASE_URL, pool_size=5)` and `Base.metadata.create_all`.
- 1,000 products across 8 categories, `stock_count = randint(10, 500)`, price 5.99-299.99, weight 0.1-10 kg, via `bulk_save_objects`.
- 500 users.
- 5,000 orders: random user and product, qty 1-3, status confirmed/shipped/delivered, created_at within the last 90 days, one OrderItem each. Batches commit when `i % 500 == 0`, so the first batch is just 1 order. That's why it prints 1/5000, 501/5000, and so on. The remainder is committed at the end.
- Seeding does **not** decrement stock for the historical orders.

### `scripts/gen_payload.py`
Prints the header `user_id,product_id`, picks 200 random users and 200 random products with stock > 5, and writes 500 random pairs.

### `load-test/load-test.yml`
- Target: `http://Week3M-Monol-Xst9Hh2n2sCi-1878151075.us-east-1.elb.amazonaws.com` (your Sept 29 stack).
- Phases:
  - Warm-up: 60 s at 10/s.
  - Ramp: 120 s, 10 to 100.
  - Peak: 300 s at 100.
  - Ramp down: 60 s, 100 to 5.
  - Total about 9 min, **40,350 arrivals**: 600 + 6,600 + 30,000 + 3,150.
- Payload `./payload.csv` (user_id, product_id), skipHeader. Default header `Content-Type: application/json`.
- `ensure: p99: 300, maxErrorRate: 1`.
- Scenarios:
  - Browse 70: `/products/?limit=20&offset={{ $randomNumber(0,45) }}`, the `$randomInt` fix.
  - Single product 10: `/products/{{ product_id }}`.
  - Place order 18: POST `/orders/` with one item, qty 1, flat_rate.
  - Health 2.
- Each scenario is **one request per VU**, so VUs equal requests.
- The `expect:` blocks only take effect if the `expect` plugin is enabled under `config.plugins`. It isn't in this file, so expectations are not enforced. Only network errors count as VU failures; 4xx do not. `baseline.out` contains no `ensure` "Checks" block, so don't claim Artillery itself printed pass/fail.
- In Scenario A, Peak was changed to 200. The file has been restored to 100.

### `app/logs/app.log` (local, 114 lines)
Mostly the instructor's Sept 22 startup lines, duplicated (handler double-logging), plus your Sept 24 local runs. 31 "Starting up", 5 "Shutting down", 4 `http_request` (GET /health 200, about 10-11 ms). No errors.

---

## 5. Assignment / lab questions and your answers

The notebooks have no numbered homework sheet. The "assignment" is: deploy, seed, run a baseline, run Scenarios A-D, write a report with your own evidence, and defend it live. Explicit prompts in the material:

1. **"What did you observe in Scenario A?"** (break notebook). PDF answer: 70,350 requests, 18,121 failed VUs (25.8%), p50 115.6 / p99 1,436.8 / max 6,698 ms, 4 × 502, EC2 CPU peak 36.2%, RDS connections mostly low, peaking about 13. "The limiting resource was database connections, not compute." *(See 6.3 for the important correction: 17,695 of those failures were client-side EADDRINUSE.)*
2. **Scenario B write-up:** the in-process cache doesn't survive restarts and isn't shared. PDF: restart gives 0/0/size 0. After the burst, hits 107 / misses 1 / hit rate 0.991 / size 1. "Counters account for only 108 of the 300 requests, so the rest were counted by a different process with its own cache."
3. **Scenario C write-up:** head-of-line blocking. PDF answer, which is honest: "With 5,000 orders in the table, the collected data does not show a measurable slowdown from the missing index."
4. **Scenario D write-up:** Strategy fault isolation. PDF: 1,006 × 402 out of 4,788 payment attempts (21.0%); 28,233 × 200 on /products/; no target 5xx.
5. **Scenario E (memory) write-up:** not run. Know the instructor's answer: a leak in any module crashes the whole uvicorn process, and every endpoint goes down at once.
6. **Instructor's "devilish" homework:** the EC2 role has no `s3:PutObject`, so get `payload.csv` onto the laptop another way. Your route: the **SSM port-forward tunnel** (local 5433 to RDS 5432, the same tunnel used for seeding in PDF Figures 10-12), running scripts locally. You did *not* widen IAM. Other valid fixes: add `artifact_bucket.grant_put(ec2_role)` / `grant_read_write`, print the CSV in the SSM shell and copy it, or write a short-lived presigned URL.
7. **Class discussion: "What business use cases require migrating your laptop to the cloud?"** Suggested answer:
   - Real concurrent users and elasticity.
   - Availability beyond one machine (multi-AZ).
   - Compliance, encryption and managed backups.
   - Global latency.
   - Team or CI/CD deployment.
   - Managed DB operations.
   - Observability and alerting.

   The counterpoint: for this load (CPU ≤ 36%), the stack is "a Dyson to pick up a spider". Right-size it.
8. **README "Defend: answer the 6 interview questions"** (RUNBOOK.md isn't in the repo). REPORT.md (draft) has 5 Q&As:
   - Q1: Why did p99 spike while CPU was low? Pool limits and queueing behind pool_timeout=5 s.
   - Q2: Why p99 over the average? The average hides the tail. Example: 95% at 20 ms and 5% at 5,000 ms averages about 269 ms.
   - Q3: Weakness of the in-process cache? Lost on restart, not shared across workers/instances; use Redis.
   - Q4: Head-of-line blocking in C? Slow order queries hold pool slots and block product queries.
   - Q5: How did Strategy contain failure in D? It returns an explicit error result instead of crashing, which maps to a 402.
   - These Q&As are **not** in the PDF.

---

## 6. Report summary (submitted PDF: "INFO 7375 Week 3 Deliverable Report", Vasu Vinodbhai Bhut, AWS account 189541947550, us-east-1, 18 pages)

### 6.1 Every key number in the PDF

**Executive summary.**
- Baseline: about 6K requests/min, EC2 CPU peak 27.7%, RDS connections level at 21, no target 5xx.
- A: 70,350 requests, 18,121 failed VUs, p99 1,436.8, max 6,698, CPU 36.2%.
- B: hits 107 / misses 1 = 108 of 300.
- C: p50 40, p99 175.9, max 1,067, CloudWatch p99 spikes about 400 ms, connections 21, RDS CPU single digits.
- D: 1,006 × 402 out of 4,788 (21.0%), 28,233 product 200s, no target 5xx.
- All 49 resources destroyed with `cdk destroy -f`.

**Section 2, architecture.**
- Figure 1 diagram: Artillery → ALB (HTTP listener + TG) → port 8000 → EC2 (systemd `monolith`, uvicorn + FastAPI, in-process LRU, SQLAlchemy pool) → port 5432 → RDS PostgreSQL `monolithdb` in private subnets. Supporting services: Secrets Manager DbSecret, CodeDeploy + S3, CloudWatch dashboard / alarms / SNS / log group.
- Table 2.1 lists: Networking (MonolithVpc, 2 public + 2 private subnets, route tables, IGW); Ingress (ALB, listener, TG); Compute; Database (RDS + DB subnet group); Security (Ec2Sg 8000 from the ALB SG, RdsSg 5432 from Ec2Sg, DbSecret, IAM roles); Deployment (CodeDeploy app/DG, S3; deployment d-UFUVFP0WL); Observability (dashboard Info7375-Week3-Monolith, alarms HighCpuAlarm / AlbLatencyAlarm / Alb5xxAlarm, SNS, log group).
- 2.2 "Application internals": routes /products/, /orders/, /health; LRU max_size 500, ttl_s 300; pool fields with pool_size 20; the orders model stores which Payment and Shipping strategy were used; /health reports hostname and pid.

**Section 3, local verification.**
- Figure 2: local `uvicorn main:app --host 0.0.0.0 --port 8000 --reload` with `$env:DATABASE_URL="postgresql://postgres:admin@localhost:5432/monolithdb"` on Windows PowerShell. The JSON startup log line appears.
- Figure 3: local /health 200 (ping 4.1 ms, pool_size 20, cold cache). The access log shows duration 10.5 ms.
- Figure 4: the Order model with the explicit indexes and "Fix: removed duplicate index=True" comments.

**Section 4, deployment.**
- `cdk deploy` reported 49/49 CREATE_COMPLETE, deployment time **475.34 s**, total **594.26 s** (Figure 5, outputs shown).
- Figure 6: PowerShell capture of the stack outputs.
- Figure 7: Compress-Archive, s3 cp, create-deployment, giving **d-UFUVFP0WL**.
- Figure 8: ALB /health 200, ping **2.7 ms**, pool idle, cache cold.
- Figure 9: dashboard after the first requests.

**Section 5, seeding.** SSM `AWS-StartPortForwardingSessionToRemoteHost` on local **5433** to RDS 5432 via EC2 (Figures 10-11). `seed.py` pulled the password from Secrets Manager (PowerShell `ConvertFrom-Json`) and loaded **1,000 products, 500 users, 5,000 orders** (Figure 12; a `datetime.utcnow()` DeprecationWarning is visible).

**Section 6, baseline.** The PDF shows only CloudWatch:
- Figure 13: about 6K req/min plateau, EC2 CPU peak 27.7%, RDS connections level at 21.
- ALB p99: one spike during the ramp; the axis maximum is 823.9 ms.
- Target 5xx: no data.
- Conclusion: "no server errors, CPU well below saturation".
- **The PDF doesn't quote the baseline Artillery latencies.** From `load-test/baseline.out` (Sept 29, 21:33-21:42 EDT):
  - 40,350 requests; 200 = 33,039, 201 = 7,125, 404 = 8, 409 = 178; vusers.failed = 0; 72 req/s.
  - Latency min 0, **median 40, p95 111.1, p99 223.7, max 1,549, mean 57 ms**. 4xx p99 219.2.
  - Scenario counts: Browse 28,106 (69.7%), Single 4,073 (10.1%), Order 7,311 (18.1%), Health 860 (2.1%).
  - Session length median 79.1, p99 284.3.
  - Against the thresholds: p99 223.7 < 300 **passes**. Error rate is 0% by Artillery's definition (no failed VUs). Even counting 4xx as "problems", (178 + 8) / 40,350 = **0.46% < 1%**, so it **passes** too (unlike the instructor's 2.49%).
  - Order success: 7,125 / 7,311 = 97.5%; 409 = 2.4% of orders.

**Section 7.1, Scenario A.**
- Method: DB_POOL_SIZE=1, restart, Peak 100 → 200, `artillery run load-test.yml --quiet --output scenario-a.json`, summarised with a Python one-liner (Figures 14-15).
- Results: total 70,350; 200 / 201 = 42,762 / 8,169; 502 = 4; failed VUs 18,121 (25.8%); p50 / p99 / max = 115.6 / 1,436.8 / 6,698 ms.
- CloudWatch (Figure 16, baseline about 01:33-01:40 UTC, A about 01:50-01:57): ALB about 10.3K/min vs 6K; CPU peak 36.2% vs 27.7%; RDS connections "mostly low, peaking around 13" vs 21; target 5xx no data in both.
- Analysis: failed VUs ended without an HTTP status, so they don't appear as 5xx. The 4 × 502 are ALB-generated, so `HTTPCode_Target_5XX_Count` excludes them. **This is a correct, sharp observation.**

**Section 7.2, Scenario B.**
- Method: SSM restart, `curl localhost:8000/health` cold (Figure 17: hits 0, misses 0, size 0, pool 20, instance ip-10-0-0-224, Python 3.11.16, pid 32414). Cold through the ALB too (Figure 18). Burst with `artillery quick --count 300 --num 1 ".../products/"`.
- Burst results (Figure 19): 300 × 200, **163 req/s**, min 33, median 49.9, p95 64.7, **p99 106.7, max 113**, mean 51.6; 0 failed; session median 104.6. Total time 3 s.
- After the burst (Figure 20): **hits 107, misses 1, hit_rate 0.991, size 1**.
- Figure 21 (CloudWatch): the burst barely registers at 1-minute resolution.
- Analysis: the restart empties the cache, and the counters cover 108 of 300, so the rest went to the other worker. "The stampede itself was mild."

**Section 7.3, Scenario C.**
- Method: `DROP INDEX ix_orders_user_status;`, then the standard profile with `--output scenario-c.json`. The PDF does **not** say the amplifying JOIN queries were run.
- Results: 40,350 requests; 200 / 201 = 33,038 / 5,371; **p50 40, p99 175.9, max 1,067**. RDS connections climb to 21 (same as baseline). ALB p99 spikes about 400 ms. RDS CPU single digits.
- Conclusion: **no measurable slowdown at 5,000 orders.**

**Section 7.4, Scenario D.**
- Method: `PAYMENT_STUB_FAIL_RATE=0.2` in `/opt/app/.env`, restart, standard profile, per-endpoint counters (Figure 24).
- Results: /products/ 200 = 28,233 (0 errors); /orders/ 201 = 3,782 (79.0%), 402 = 1,006 (**21.0%**), 409 = 2,515; "other routes" 4,814; total 40,350.
- The "other routes" figure breaks down as single-product 200 = 3,995, health 200 = 813, and orders 404 = 6, which sums to 4,814.
- Figure 25: target 5xx no data.

**Section 8, cross-scenario table.**
- A: 18,121 failed VUs, p99 1,436.8, CPU 36.2%.
- B: reset to 0; 108 of 300; 0 errors.
- C: p99 175.9, connections 21, RDS CPU single digits.
- D: 1,006 × 402 (21.0%), 28,233 × 200.

**Section 9, teardown.** `cdk destroy -f`, started 10:47:53 pm, stack DELETE_COMPLETE at 10:49:56 pm, 49/49 (Figures 26-27). The order: alarms, dashboard, listener, log group, CodeDeploy first; then RDS, subnets, VPC, secret, IAM last.

**Section 10, conclusion.** Baseline was error-free at modest CPU. The restricted pool caused 18,121 failures and a 1,436.8 ms p99 with CPU at 36.2%, so connections were the limit. The restart reset the per-process cache. No measurable index effect at 5,000 orders. Payment failures stayed on the order route as 402.

### 6.2 Extra facts from the raw files (useful if probed)

- **Timeline (UTC, Sept 30):** baseline 01:33, A 01:50:48, B burst about 02:05, C 02:18:30, D 02:32:14, destroy 02:47 (10:47 pm EDT, Sept 29).
- **Two separate deployments:** Sept 24 screenshots use ALB `Week3M-Monol-QSAtGpD1gRhs…` and instance `i-0000f65b02287039c`. Sept 29/30 runs use ALB `…Xst9Hh2n2sCi…` and instance `i-097ffbacda061c839` (Figure 17 prompt). So you tore the stack down after Sept 24 and **redeployed (and re-seeded) on Sept 29**. The seeding screenshots are from the first deployment. Be ready to say so.
- **Scenario A raw errors (`scenario-a.json`):** `errors.EADDRINUSE` **17,695**, `errors.ETIMEDOUT` **420**, `errors.ERR_SOCKET_TIMEOUT` **6**, which sum to 18,121.
  - 404 = 16, 409 = 1,280, 502 = 4 (3 on /products/, 1 on /orders/); responses 52,231; 130 req/s.
  - p95 572.6, mean 179.8. Per endpoint: /orders/ p50 202.4 / p99 1,495.5; /products/ p50 96.6 / p99 1,436.8; /health p50 122.7 / p99 1,380.5.
  - VU mix: Browse 49,173, Single 7,046, Order 12,745, Health 1,386.
  - Only Peak was raised to 200. The ramp still went to 100, so total = 40,350 + 30,000 = 70,350.
  - Errors start about 60 s into Peak and come in waves (about 1,000-1,445 per 10 s), with low latency inside those windows. That pattern is the signature of **client-side ephemeral-port exhaustion** (TIME_WAIT), not of the server pool.
- **Scenario C raw:** 404 = 9, **409 = 1,932**, failed 0, p95 111.1, mean 53.9. /orders/ p50 102.5 / p99 262.5; /products/ p50 39.3 / p99 141.2.
  - One 10-second window had p99 854 / max 1,067 (a transient). Every other window was 100-320 ms.
  - Scenario C p99 (175.9) is **lower** than baseline (223.7).
- **Scenario D raw:** 200 = 33,041, 404 = 6, order VUs 7,309 = 3,782 + 1,006 + 2,515 + 6. p50 40, p95 106.7, p99 172.5, max 1,096. /orders/ p50 98.5 / p99 252.2; /products/ p50 37.7 / p99 130.3.
- **409 trend across runs:** baseline 178, A 1,280, C 1,932, D 2,515. Successful orders: 7,125 + 8,169 + 5,371 + 3,782 = 24,447 stock decrements spread over the 188 payload products, each seeded with 10-500 stock and **never re-seeded**. Inventory depletion explains the rising 409s.
- **CloudWatch, Figure 16/22 (BreakC.png):** RDS CPU peaked about 19.6% during Scenario A. Connections dropped to about 2 after each restart (the pool is rebuilt lazily).

### 6.3 Critical caveats the TA may probe

1. **Scenario A's "18,121 failed VUs" are mostly NOT pool exhaustion.**
   - 17,695 are `EADDRINUSE`. That error is raised on the **load-generator (your Windows laptop)** when it can't bind a local ephemeral port.
   - Windows' dynamic range is 49152-65535, about 16K ports, and closed sockets sit in TIME_WAIT for about 120 s.
   - Artillery opens a new TCP connection per VU, so at 200 new connections/s that's about 200 × 120 = 24,000 ports needed, which is more than 16K. At 100/s, about 12,000 fit, which is why the baseline had 0 failures.
   - The server never saw those requests, which is why there were no target 5xx and RDS connections stayed low.
   - The genuine server-side signals: p50 roughly tripled (40 → 115.6), p99 ×6.4 (223.7 → 1,436.8) and max 6.7 s. Some of the 420 ETIMEDOUT (TCP connect timeouts) may also be client-side.
   - **The experiment changed two variables at once** (pool and load), so the latency rise is confounded. A clean test: pool = 1 at 100 rps (or 200 rps with pool 20) to isolate each effect. Run Artillery from an EC2 load generator or distributed workers to remove client limits.
   - How to say it in the viva: "Looking at the raw JSON, most failures were EADDRINUSE on my client, which is port exhaustion at 200 new connections per second. The server-side evidence of pool pressure is the latency tail, with no target 5xx and RDS connections capped around 13."
2. **"Pool = 1" was really 6 per worker.** `DB_POOL_MAX_OVERFLOW=5` was unchanged, so max connections = 2 workers × (1 + 5) = **12**. RDS showed about 13 (12 plus roughly one internal or monitoring session, e.g. rdsadmin). That matches the observed "peaking around 13". The instructor's "2 total connections" is wrong unless you also set max_overflow = 0.
3. **No 500s means no request waited the full 5 s `pool_timeout`.** A pool TimeoutError would be caught by `global_exception_handler` and returned as a 500 (a target 5xx). So pool pressure showed up as **queueing delay below 5 s**, not timeouts. The ALB health check (5 s timeout, 3 failures) also never pulled the target.
4. **/products/ got slower in A even though cache hits need no DB connection** (Session checks out a connection lazily, only on the first query). The shared bottleneck there is the **per-worker threadpool**: sync endpoints run on AnyIO's default 40 threads. Threads blocked waiting for DB connections, plus the client's own saturation at 200 rps, delay everything. That's another monolith shared-resource effect.
5. **Scenario C showed no head-of-line blocking in your data, and the app doesn't even use that index.**
   - `create_order` only does PK lookups on users and products, then INSERTs. `get_order` is a PK lookup. No load-test query filters orders by `user_id` or `status`.
   - So dropping `ix_orders_user_status` can't slow app traffic. If anything it slightly speeds up INSERTs (one fewer index to maintain).
   - The index would matter only for the manual JOIN query, or something like "list a user's orders".
   - Data: p99 175.9 (C) vs 223.7 (baseline), RDS CPU single digits. Also, the orders table had about 5,000 + 7,125 + 8,169 rows (about 20K), so a seq scan takes milliseconds.
   - The PDF wording is correct. **REPORT.md's "Persistent latency degradation" and "zero blast radius containment" are not supported by the data.** Don't repeat them as findings; present head-of-line blocking as the theory with the conditions it needs.
6. **Scenario B counter math:** /health shows only the worker that answered it. That worker counted 108 product requests (1 miss + 107 hits); the other about 192 went to the other worker. Each worker needs at least one miss, so at least 2 DB hits in total for one key. Only 1 key was ever involved, `products:None:20:0`.
   - The burst was 163 req/s spread over about 2 s, not truly simultaneous, and the first miss filled the cache within milliseconds, so there was no real stampede.
   - The ALB forwards over keep-alive connections, and each connection sticks to one worker process, so the split isn't 50/50.
7. **Index restore:** the break notebook says to `CREATE INDEX` after C. The PDF doesn't show the restore, so if asked whether D ran with or without it, answer honestly. It makes no difference to D anyway, since no query uses that index.
8. **402 vs 5xx:** D failures are 4xx by design, so the 5xx alarm and widget correctly stay silent. If the TA asks how you'd alert on payment failures, say: a custom metric or log metric filter on `payment_failed`, or ALB `HTTPCode_Target_4XX_Count` per target group/route.

### 6.4 Draft REPORT.md vs submitted PDF (don't mix them up)

- **REPORT.md** uses the baseline Artillery numbers (p50 40, p95 111.1, p99 223.7, mean 57, max 1,549) and says "RDS connections plateaued at 21 (2 workers × 10 pool + 1 health check)". That explanation is wrong. The pool size was 20 per worker, and connections are opened lazily: 21 is just the peak concurrent demand, about 20 app connections plus one other session.
- REPORT.md says EC2 CPU was 15-25%. The PDF says it peaked at 27.7%.
- REPORT.md's Scenario A table labels the 18,121 as "Connection Timeouts" (wrong) and the CPU as "< 35%". The PDF says 36.2%.
- REPORT.md's Scenario C table claims "p99 175.9 – 450 ms in CloudWatch, persistent latency degradation" and "connections maxed out". **The PDF says no measurable slowdown, connections at 21 (same as baseline).**
- REPORT.md's Scenario D table says "Product browsing 28,233 / total successful 32,015". The PDF is cleaner.
- Some REPORT.md image labels are wrong: `Screenshot 2026-09-29 220025.png` is the Scenario A launch command, not the baseline CloudWatch, and `BreakC.png` is CloudWatch, not psql.

---

## 7. Likely TA viva questions with model answers

### A. Monolith concepts and design

**Q1. What makes this application a monolith?**
One codebase and one deployable zip, run as one service (`monolith` systemd unit, uvicorn with 2 identical worker processes). All modules (products, orders, payment, shipping, health) share one process memory space, one SQLAlchemy engine and pool per process, and one PostgreSQL database. A bug, leak or slow query in one module can affect them all.

**Q2. Pros and cons of the monolith here?**
- Pros:
  - Simple local development (`uvicorn main:app`).
  - In-process function calls: the payment strategy is a method call, not an HTTP call.
  - One ACID transaction covers the order, its items and the stock decrement.
  - One artifact and one CodeDeploy pipeline.
  - Easy debugging with one log stream.
- Cons, all shown in the Break phase:
  - Shared connection pool and threadpool (A, C).
  - Per-process state that doesn't scale (B).
  - No crash isolation (D, E).
  - You can only scale the whole thing.
  - Every change redeploys everything.

**Q3. The instructor said the monolith is "simple in code, not simple in infrastructure." Defend or refute that with numbers.**
The stack had 49 CloudFormation resources (48 plus the stack itself): VPC, 4 subnets, 4 route tables, IGW, 3 SGs, ALB/listener/TG, EC2, RDS, Secrets Manager, S3, CodeDeploy, 3 alarms, SNS, dashboard, log group, 3 IAM roles and an auto-delete Lambda. All of that runs one Python service with three routes. The deploy took 475 s, plus about 2 minutes to destroy. Compare Week 2's Lambda + DynamoDB: no VPC, no pools, no servers. IaC is what makes 49 resources reproducible.

**Q4. Is the monolith a good design for this workload?**
For this load, yes, and it's over-provisioned. At 100 rps, EC2 CPU peaked at 27.7%, RDS connections sat at 21 of roughly 80-110 possible, p99 was 223.7 ms and there were zero 5xx. A smaller instance could work. Its weaknesses appear with scale (multiple instances), restarts, and fault isolation. The right path is a well-modularized monolith first (the Strategy seams), then extract services when you need independent scaling or isolation.

**Q5. How would you scale this monolith to 10x traffic?**
1. Put an Auto Scaling Group behind the existing ALB, with multiple AZs.
2. Make instances stateless: move the cache to ElastiCache/Redis and keep config in Secrets Manager/SSM, not on-disk .env.
3. Budget DB connections: N instances × 2 workers × (20 + 5) quickly exceeds a t3.micro's roughly 100 `max_connections`. Use RDS Proxy or pgbouncer, smaller per-process pools, and a bigger or Multi-AZ RDS.
4. Add read replicas for catalog reads.
5. Move the payment call out of the DB transaction.
6. Use async I/O or more workers per vCPU.
7. Run load tests from a distributed generator.

**Q6. What's a "modular monolith", and does this app qualify?**
It's a monolith with strong internal boundaries: clean interfaces between modules and no reaching into another module's internals. Partly yes. Payment and shipping sit behind Strategy interfaces with factories, and routes depend on `PaymentProcessor`, not on Stripe. But all models share one DB schema and session, and orders directly decrements `Product.stock_count`, so there's data coupling between the "inventory" and "orders" domains.

### B. Patterns in the code

**Q7. Walk me through the Strategy pattern in `services/payment/strategies.py`.**
- Strategy interface: `PaymentStrategy(ABC)` with abstract `process(amount, card_token, order_id) -> PaymentResult` and `provider_name`.
- Concrete strategies: `StripeStrategy` (real `stripe.Charge.create` with `idempotency_key=order_id`) and `StubStrategy` (50 ms sleep, configurable fail rate).
- Context: `PaymentProcessor`, which holds a strategy and calls `process()` with logging.
- Factory/registry: `PAYMENT_STRATEGIES` dict plus `get_payment_processor()`, selected by the `PAYMENT_PROVIDER` env var (default "stub") and injected with `Depends`.
- Open/Closed: a new provider is one class plus one dict entry. Shipping mirrors this: `ShippingStrategy` → FlatRate / WeightBased / Express, `ShippingCalculator`, `SHIPPING_STRATEGIES`, `get_shipping_calculator()`.

**Q8. Why is a strategy returning `PaymentResult(success=False)` better than raising?**
It makes failure an explicit, typed outcome. The route maps it to a clean 402 after `db.rollback()`. Nothing propagates as an unhandled exception, so it never becomes a 500, never trips the 5xx alarm and never risks the process. `StripeStrategy` catches all exceptions for the same reason. It's the "clean errors are isolated, crashes are not" lesson from D.

**Q9. What other patterns are present?**
- Repository / data-access layer: `repository/database.py` holds the engine, session factory, `get_db` and health helpers.
- Dependency Injection: FastAPI `Depends(get_db)` and `Depends(get_payment_processor)`.
- Cache-aside (lazy loading): the products routes.
- Factory / registry: the strategy dicts.
- Context manager: `lifespan`.
- Middleware (cross-cutting logging).
- Global exception handler.
- DTOs: the Pydantic request/response models.
- Health-check endpoint pattern (readiness).

**Q10. Is the cache cache-aside, read-through or write-through?**
Cache-aside. The application checks the cache, queries the DB on a miss and populates the cache. On writes, `create_order` invalidates `product:{id}` but doesn't update list entries.

**Q11. Where does the Strategy seam become a microservice boundary in Week 4?**
`PaymentProcessor` and `ShippingCalculator` only know the interface. In Week 4 the concrete strategy becomes a network client (HTTP to a payment or shipping service) with the same `process`/`calculate` signature, so routes don't change. New concerns then appear: timeouts, retries, idempotency (already `order_id`), circuit breakers, and the fact that "clean errors" now include network failures.

### C. Code-specific and gotchas

**Q12. What was the duplicate-index bug, and how did you fix it?**
`Order.user_id` and `Order.created_at` had `index=True` and also appeared in `__table_args__` (`ix_orders_user_status(user_id, status)`, `ix_orders_created_at(created_at)`). SQLAlchemy tried to create the same index twice, and `create_all` crashed. Fix: remove `index=True` from columns that are already in an explicit `Index` (orm.py lines 58 and 64, commented "Fix: removed duplicate index=True"). Strictly, `user_id`'s auto index would get a different name (`ix_orders_user_id`), so the hard clash was `created_at`. But the redundant single-column index on a composite's leading column is wasted anyway.

**Q13. What does `pool_size=20, max_overflow=5, pool_timeout=5, pool_pre_ping, pool_recycle=300` mean?**
- Each process keeps up to 20 persistent connections and may open 5 extra temporary overflow connections, so 25 per worker and 50 per instance with 2 workers.
- A request waiting for a connection gives up after 5 s with a TimeoutError (fail fast).
- `pre_ping` tests a connection before handing it out.
- Connections are recycled after 300 s to avoid stale or idle-killed connections.
- Connections are created lazily, so RDS showed 21 at baseline, not 50.

**Q14. Why does `/health` report `overflow: -19`?**
`QueuePool.overflow()` returns the current total connections minus pool_size. With 1 connection open: 1 - 20 = -19. It means 19 more connections can be opened before overflow starts.

**Q15. Why does /health use the same pool? Isn't that risky?**
It's deliberate, as a readiness check. If the pool is exhausted, the app really can't serve DB-backed traffic, so health should fail. Bypassing the pool gives false confidence. The risk: the ALB marks the only target unhealthy (3 × 30 s), and *everything* returns 503, including cache-only reads. It's also a deep health check that couples the app's availability to the DB's. Mitigations:
- A separate shallow liveness endpoint for the ALB, keeping a deep one for monitoring.
- A health-check grace period.
- More than one instance.

**Q16. Find a concurrency bug in `create_order`.**
The stock check and decrement are read-modify-write without locking (lines 84 and 133). Two concurrent orders for the last unit can both read stock = 1, both pass, and both decrement, which oversells (a lost update). Fixes:
- `SELECT ... FOR UPDATE` (`with_for_update()`).
- An atomic `UPDATE products SET stock_count = stock_count - :q WHERE id = :id AND stock_count >= :q`, checking the rowcount.
- Optimistic locking with a version column.
- A DB `CHECK (stock_count >= 0)` constraint.

**Q17. Another design flaw in `create_order`?**
It holds the DB connection and an open transaction across the payment call: `db.flush()`, then `payment.charge()` (50 ms sleep, or a real network call), then commit. Connection hold time therefore grows with payment latency, which is exactly what drives pool exhaustion. A slow payment provider would starve the pool for products too. Better: validate and reserve stock in a short transaction, commit, call payment outside any transaction with the idempotency key, then confirm. Or use an outbox/saga with async payment.

**Q18. Is the cache coherent after an order?**
No. `invalidate(f"product:{id}")` runs only in the worker that handled the order. The other worker keeps the stale product, and every `products:{cat}:{limit}:{offset}` list entry keeps the old stock_count until the 300 s TTL expires. With 2 workers and no shared cache, invalidation can't be global. Fixes: Redis with explicit invalidation or pub/sub, a shorter TTL, or don't cache volatile fields.

**Q19. What happens if a client sends `shipping_method: "drone"`?**
`get_shipping_calculator` raises ValueError, the global handler turns it into a 500 (a target 5xx, which counts toward the 5xx alarm). It should be validated (a Pydantic `Literal[...]`, or a 400/422). Similarly, a bad `PAYMENT_PROVIDER` makes every order 500, and `PAYMENT_PROVIDER=stripe` without `STRIPE_SECRET_KEY` raises EnvironmentError in the constructor.

**Q20. Why did you add the URL-scheme rewrite in `database.py` (lines 19-22)?**
To pin the driver explicitly to `postgresql+psycopg2://`. Requirements include both psycopg2-binary and psycopg3, so there's no ambiguity. It also accepts `postgres://`, which SQLAlchemy 1.4+ rejects. It's a defensive normalization, so the URL format from Secrets Manager or local config doesn't matter.

**Q21. Other code smells?**
- In the cache: `_timestamps` is never pruned on LRU eviction (a slow leak), and there's no stampede protection or TTL jitter.
- Logging duplicates: StreamHandler and FileHandler both write, and systemd also appends stdout to `app.log`.
- `create_all` instead of Alembic migrations.
- Deprecated `from_orm`, `declarative_base` import path and `datetime.utcnow`.
- List queries without ORDER BY.
- Password not URL-encoded in user-data (it is in `after_install.sh`).

### D. AWS infrastructure and deployment

**Q22. Describe the network design. Why is RDS in an isolated subnet?**
- One VPC with 2 AZs. Public subnets hold the ALB and EC2; `PRIVATE_ISOLATED` subnets hold RDS, with no route to the internet at all.
- `nat_gateways=0` for cost. That's also why EC2 is in a public subnet: it needs a path to S3, Secrets Manager, CodeDeploy, SSM and yum.
- SG chain: Internet → AlbSg (80) → Ec2Sg (8000 from AlbSg only) → RdsSg (5432 from Ec2Sg only).
- The database is never directly reachable, which is defense in depth. The RDS subnet group needs 2 AZs even for single-AZ RDS.

**Q23. Security weaknesses in this stack?**
- Ec2Sg allows **port 22 from 0.0.0.0/0** (unneeded with SSM).
- EC2 has a public IP in a public subnet.
- HTTP only (no ACM/HTTPS), although AlbSg opens 443.
- `AmazonS3ReadOnlyAccess` lets the instance read *every* bucket in the account, not least privilege.
- DB credentials sit in plaintext in `/opt/app/.env` and the process env.
- No secret rotation.
- Single-AZ RDS with 0-day backups and no deletion protection (fine for a lab, not for production).

Fixes:
- Remove 22.
- Put EC2 in private subnets with VPC endpoints or a NAT.
- Add HTTPS with ACM.
- Scope S3 to the artifact bucket.
- Have the app fetch secrets at runtime via the SDK, and turn on rotation.

**Q24. Why does the ALB return 503 vs 502 vs 504?**
- 503 (generated by the ALB): no registered or healthy targets. You saw this after the failed CodeDeploy left the instance deregistered.
- 502 Bad Gateway: the target closed the connection or sent a malformed response, e.g. during instance boot or app restart, or a keep-alive race. You got 4 in Scenario A.
- 504: the target didn't respond within the idle timeout (60 s).

All three are **ELB** 5xx (`HTTPCode_ELB_5XX_Count`), not **target** 5xx (`HTTPCode_Target_5XX_Count`). The dashboard plots only the latter, which is why your 502s didn't appear.

**Q25. Explain the CodeDeploy lifecycle and your appspec hooks.**
- In-place, ONE_AT_A_TIME, WITH_TRAFFIC_CONTROL. The sequence: BlockTraffic (deregister from the TG), ApplicationStop, DownloadBundle (from S3), BeforeInstall (stop the service), Install (copy to /opt/app), AfterInstall (pip install, fetch the secret, write .env and the systemd unit), ApplicationStart (start; check active after 10 s), ValidateService (curl /health until ok or degraded), AllowTraffic (re-register).
- Auto-rollback on failure. The agent polls CodeDeploy, so no SSH is needed.
- The EC2 tag filter `aws:cloudformation:stack-name` selects targets.

**Q26. What was the `.env` deployment bug and the proper fix?**
- `before_install.sh` copied whatever `.env` existed to `/tmp/.env.backup`, and `after_install.sh` restored it blindly. A once-broken `.env` (`@null:null/null`) was preserved forever. uvicorn crashed on import (`int('null')` while parsing the port), nothing listened on 8000, ValidateService timed out, and the deployment failed, leaving the instance deregistered, hence the ALB 503.
- Fix: treat Secrets Manager as the single source of truth. On every deploy, resolve `DbSecretArn` via `cloudformation describe-stacks`, `get-secret-value`, parse with `jq`, URL-encode the password, fail fast if any field is empty, and write `.env`.
- IAM: `grant_read` on the secret plus `cloudformation:DescribeStacks` scoped to the stack. Delete the backup logic.
- A fresh instance (ASG replacement) now works too.

**Q27. Why is `validate.sh` fragile?**
Its loop is 6 attempts × (up to 5 s curl + 5 s sleep), about 60 s worst case, but the appspec gives ValidateService a **30 s** timeout. On a slow cold start, CodeDeploy kills it and fails the deployment, which is the exact error the instructor hit. Fix: raise the hook timeout to about 90 s, or make the loop fit the budget.

**Q28. Why SSM instead of SSH?**
No inbound ports, no key pairs to manage, IAM-authenticated, sessions logged in CloudTrail, and it works through `AmazonSSMManagedInstanceCore`. SSM port forwarding (`AWS-StartPortForwardingSessionToRemoteHost`) also gives a temporary tunnel to the private RDS (laptop:5433 → EC2 → RDS:5432) without opening the RDS SG. That's how you seeded (PDF Figures 10-12).

**Q29. Why couldn't you seed from your laptop directly, and why not just open 5432?**
RDS is in an isolated private subnet with no public IP, and RdsSg allows 5432 only from Ec2Sg. Opening 5432 to your IP breaks the "databases are never directly exposed" rule: it's easy to forget and an attack surface. The tunnel is temporary and IAM-controlled.

**Q30. Why was BucketDeployment removed, and what replaced it?**
CDK 2.155.0's BucketDeployment Lambda runs Python 3.9, but its bundled AWS CLI's urllib3 uses Python 3.10 union syntax, so it throws a TypeError. Overriding the runtime through an escape hatch was unstable. Replacement: zip `app/` manually (Compress-Archive on Windows), `aws s3 cp` it to `s3://$BUCKET/app/app.zip`, then `aws deploy create-deployment`.

**Q31. Why does the artifact bucket need versioning and `auto_delete_objects`?**
CodeDeploy S3 revisions reference object versions/ETags, and the course notes say versioning is required. `auto_delete_objects=True` creates a custom-resource Lambda that empties the bucket on `cdk destroy`, because CloudFormation can't delete a non-empty bucket.

**Q32. What do the CloudWatch alarms watch, and would they have fired in your runs?**
- HighCPU: EC2 > 80% for 3 min. Peak was 36.2%, so no.
- 5xxErrors: target 5xx > 10/min for 2 periods. You had 0 target 5xx, so no.
- HighLatency: ALB TargetResponseTime p99 > 1 s for 3 consecutive minutes. In A, ALB p99 spiked but there's no evidence of 3 consecutive minutes; the dashboard axis maxed around 824 ms.

Lesson: the monolith failed in A while **no alarm fired**. You'd need alarms on ELB 5xx, client-side error rate (synthetics), pool `checked_out`, and DatabaseConnections.

**Q33. What do the RDS connection numbers tell you?**
- Baseline: 21, which is about 20 app connections (lazily created, roughly 10 per worker at peak concurrency) plus about one other session. Well under 50 configured and about 100 `max_connections`.
- Scenario A: about 13 = 2 workers × (pool 1 + overflow 5) = 12, plus about one.
- After each restart: about 2.

The pool size, not RDS capacity, was the cap in A.

### E. Load testing and metrics

**Q34. Explain your Artillery configuration.**
- Four phases: warm-up 60 s at 10/s, ramp 120 s 10 → 100, peak 300 s at 100, ramp-down 60 s 100 → 5. That's 40,350 virtual users, each making one request.
- Weighted scenarios: browse 70%, single product 10%, place order 18%, health 2%. Real IDs come from `payload.csv` (501 lines, 181 users, 188 products) generated from the seeded RDS.
- Thresholds `ensure: p99 300, maxErrorRate 1`.
- arrivalRate is an open model: new VUs per second regardless of response time.

**Q35. What were your baseline numbers, and did they pass?**
- From `baseline.out`: 40,350 requests, 0 failed VUs; 200 = 33,039, 201 = 7,125, 409 = 178, 404 = 8; 72 req/s.
- p50 40, p95 111.1, **p99 223.7**, max 1,549, mean 57 ms.
- p99 is under 300, so it passes. Error rate is 0% (0.46% even counting 4xx), under 1%, so it passes.
- CloudWatch: about 6K req/min, EC2 CPU peak 27.7%, RDS connections 21, ALB p99 spike to about 824 ms during the ramp, zero target 5xx.

**Q36. Why p99 and not average? Interpret your p50 vs p99.**
The average hides the tail. Your baseline p50 = 40 ms, p99 = 223.7 ms, about a 5.6× gap. 1% of users (about 400 requests in the run) waited more than 224 ms. In A, p50 rose about 3× but p99 rose about 6.4× (to 1,436.8). The tail grows faster than the median, which is the queueing signature. p95 (111.1 → 572.6) sits between them.

**Q37. Why is the Artillery p99 (223.7 ms) different from the CloudWatch ALB p99 spike (about 824 ms)?**
- Different measurement points: Artillery measures end-to-end from your laptop (internet RTT, TLS-free HTTP, client queueing). ALB `TargetResponseTime` measures only ALB → target → first response byte.
- Different aggregation: CloudWatch is a per-minute p99, so one bad minute shows as a spike. Artillery's is a whole-run aggregate.
- Different populations: per-minute vs all 40,350 requests.

**Q38. Why are 409s counted, and why did they grow across runs?**
409 is the app's "Insufficient stock" response (`orders.py` line 85), legitimate business behaviour, not a server failure. It grew from 178 → 1,280 → 1,932 → 2,515 because each run's successful orders (24,447 total) decrement stock on the same 188 payload products (seeded with 10-500 each), and you never re-seeded between runs. Inventory depletion makes runs not perfectly comparable. Ideally, re-seed or reset stock before each scenario.

**Q39. Your 300-request burst took about 2 s at 163 req/s. Was it really a stampede?**
Only mildly. A true stampede needs many concurrent misses on the same cold key before the first fill completes. Here, the first request per worker filled `products:None:20:0` within milliseconds, then everything was a hit (1 miss, 107 hits on the reporting worker). The DB query is a cheap 20-row scan. To see a real stampede: many distinct keys (random offsets/categories), an expensive query, true concurrency (e.g. `--count 1000` from multiple generators), or multiple instances. Fixes:
- Request coalescing / single-flight (lock per key).
- Stale-while-revalidate.
- Pre-warming after deploy.
- TTL jitter.
- A shared Redis cache.

### F. Failure scenarios, why and what-if

**Q40. Scenario A: why did latency rise while CPU stayed low?**
With effectively 6 connections per worker, DB-bound requests (orders hold a connection for about 100 ms including the 50 ms payment sleep) queue for connections. Threads in the 40-thread pool block waiting, and other requests queue behind them. CPU is idle while threads wait on I/O and locks, so CPU utilisation is the wrong signal for this bottleneck: the resource is connections and threads.

Little's Law check: concurrency = arrival rate × hold time. Orders at 18% of 200/s = 36/s × about 0.1 s ≈ 3.6 connections on average. That fits within 12, but bursts and the payment hold push the tail.

Then add the caveat: most hard failures were client EADDRINUSE, and pool and load were changed together (see 6.3).

**Q41. What if you set `DB_POOL_SIZE=1` AND `DB_POOL_MAX_OVERFLOW=0`?**
Only 2 connections per instance. Each order holds a connection for about 100 ms, so at 36 orders/s demand is about 3.6 concurrent connections against 2 available. The queue grows without bound, requests wait the full 5 s `pool_timeout`, and SQLAlchemy raises TimeoutError, which the global handler returns as a 500. You'd see **target 5xx**, the 5xx alarm firing, and /health failing too (same pool), so the ALB might mark the target unhealthy and serve 503s for everything. A cascading failure.

**Q42. Why did the instructor's run show ERR_SOCKET_TIMEOUT but yours showed EADDRINUSE?**
ERR_SOCKET_TIMEOUT means Artillery waited too long for a response from the server (server-side slowness). EADDRINUSE means your OS couldn't allocate a local port to open a new connection (client-side). He ran on macOS, which handles 200 conn/s differently; you ran on Windows, whose roughly 16K dynamic ports and 120 s TIME_WAIT run out at 200 new connections/s. Fixes:
- Generate load from an EC2 instance in the same region.
- Enable keep-alive / connection reuse.
- Widen the port range (`netsh int ipv4 set dynamicport`).
- Use Artillery distributed mode or Fargate.

**Q43. Scenario C: why didn't dropping `ix_orders_user_status` hurt, and when would it?**
No query in the app or load test filters orders by `user_id`/`status`. Orders are only inserted and fetched by PK, so the planner never used that index. Dropping it removes a maintenance cost on INSERT. It would hurt with:
- A real query like `GET /users/{id}/orders?status=pending`, or the notebook's JOIN run repeatedly.
- A table of millions of rows, where a seq scan takes hundreds of ms and burns RDS CPU.

Then slow queries hold pool connections longer, product requests wait for connections, and you get head-of-line blocking. The fix there: indexes, `EXPLAIN ANALYZE`, `statement_timeout`, a separate pool or replica for heavy reads, or service isolation.

**Q44. Scenario D: why is 21.0% close to the 20% you set?**
`random.random() < 0.2` gives each attempt an independent 20% chance. With n = 4,788, the standard deviation is sqrt(0.2 × 0.8 / 4788) ≈ 0.58%, so 21.0% is within about 2σ. Normal sampling noise. Only orders that pass the stock check reach payment, which is why the denominator is 4,788 (201 + 402), not 7,309.

**Q45. What if `StubStrategy` raised an exception or segfaulted instead of returning failure?**
- A raised exception is caught by `global_exception_handler`, so the request gets a 500. That's still contained to that request, but it shows as a target 5xx and fires the alarm.
- A hard crash (segfault, OOM, `os._exit`) or an infinite loop / blocked threads takes down or starves the whole worker process. All routes on that worker fail (systemd `Restart=always` brings it back after 5 s), and if both workers die, the ALB marks the target unhealthy and everything returns 503.

That's the monolith blast radius, and the argument for process isolation (microservices / separate containers).

**Q46. What if payment latency went from 50 ms to 2 s (a slow provider)?**
The order transaction holds a DB connection for 2 s. 36 orders/s × 2 s means about 72 connections needed against 50 (or 12 in A), so the pool exhausts and **product reads that miss the cache also stall**: head-of-line blocking caused by a third party. Mitigations:
- Timeouts plus a circuit breaker on the payment call.
- Move payment out of the transaction (async / outbox).
- Bulkheads: a separate pool or threadpool for payment work.
- Eventually a separate payment service.

You can test it with `PAYMENT_STUB_LATENCY_MS=2000` and no code change.

**Q47. What if you added a second EC2 instance behind the ALB?**
- Each instance has its own in-process cache (2 workers each, so 4 independent caches). Every cache warms separately and DB load from misses doesn't drop much.
- Invalidations stay local to one worker on one instance, so you get more staleness.
- DB connections double (up to 100 configured vs about 100 `max_connections` on t3.micro), so you could hit "too many clients".
- CodeDeploy ONE_AT_A_TIME gives a rolling deploy with no downtime.
- Fixes: ElastiCache, RDS Proxy, a bigger RDS.

**Q48. What happens to the cache on every deploy?**
CodeDeploy stops and restarts the service (BeforeInstall `systemctl stop`, ApplicationStart `start`), so every deploy produces a cold cache in both workers, and the first requests after deploy hit the DB. That's a deploy-induced stampede risk. Pre-warm in ValidateService or use a shared external cache.

**Q49. Scenario E: why wasn't it run, and what would you expect?**
- Python frees most objects immediately via reference counting (plus a cyclic GC), so you don't get JVM-style stop-the-world GC pauses. Simulating it with a 2 GB `bytearray` is contrived, and an OOM on 4 GB could hang the instance.
- Expected: memory climbs, the in-process LRU evicts (hit rate drops), swapping drives up latency, and then the OOM killer kills the uvicorn worker or the whole service. All endpoints fail together and the ALB returns 502/503 until systemd restarts it.
- Monitor `mem_used_percent` (already collected by the CloudWatch agent config under namespace Info7375/Week3).

**Q50. If you redid the lab, what would you change in your experiments?**
1. Change one variable at a time in A (pool only at 100 rps), and set max_overflow = 0.
2. Generate load from inside AWS, not Windows, to avoid EADDRINUSE.
3. Re-seed or reset stock between runs so the 409s are comparable.
4. In C, add a query that actually uses the index (or run the JOIN loop) and scale orders to millions.
5. In B, use many keys and higher concurrency.
6. Add dashboard widgets for ELB 5xx, 4xx, pool checked_out (custom metric) and memory.
7. Restore the index after C and document it.

### G. Quick-fire facts

| Fact | Value |
|---|---|
| Stack | Week3MonolithStack, 49 resources, us-east-1, account 189541947550 |
| Deploy time | 475.34 s (total 594.26 s); destroy about 2 min (10:47:53 to 10:49:56 pm) |
| Deployment id | d-UFUVFP0WL |
| EC2 | t3.medium (2 vCPU, 4 GB), AL2023, Python 3.11.16, systemd `monolith`, uvicorn `--workers 2`, port 8000 |
| RDS | PostgreSQL 15, db.t3.micro, 20 GB encrypted, single-AZ, DB `monolithdb`, user `appuser` |
| Pool | 20 + 5 overflow per worker, timeout 5 s, recycle 300 s, pre_ping |
| Cache | LRU 500 entries, TTL 300 s, per process |
| TG health check | /health, 200, every 30 s, healthy 2, unhealthy 3, timeout 5 s, deregistration delay 30 s |
| Alarms | CPU > 80% (3 min); target 5xx > 10 (2 min); p99 > 1 s (3 min), all to SNS "Info7375-Week3-Alerts" |
| Seed | 1,000 products (stock 10-500), 500 users, 5,000 orders |
| Payload | 501 lines; 181 users, 188 products |
| Baseline | 40,350 req; p50 40 / p95 111.1 / p99 223.7 / max 1,549; 0 failed; CPU 27.7%; RDS connections 21 |
| A | 70,350 req; p50 115.6 / p95 572.6 / p99 1,436.8 / max 6,698; failed 18,121 (EADDRINUSE 17,695, ETIMEDOUT 420, SOCKET_TIMEOUT 6); 502 ×4; CPU 36.2%; RDS connections about 13 |
| B | 300 × 200 at 163 rps; p50 49.9 / p95 64.7 / p99 106.7 / max 113; hits 107, misses 1, hit rate 0.991, size 1 |
| C | 40,350; p50 40 / p99 175.9 / max 1,067; 409 = 1,932; RDS connections 21; RDS CPU single digits |
| D | 402 = 1,006 / 4,788 = 21.0%; 201 = 3,782; 409 = 2,515; products 200 = 28,233; p99 172.5 |


---

<a id="week-4"></a>

# INFO7375 Week 4 — Microservices: Viva Prep Notes

Source folder: `C:\Users\Rutuja\Desktop\System-Designs\Week-4\`
Files read: `sd-microservices.ipynb` (35 markdown cells, no code cells/outputs), `sd-microservices-break-local.ipynb` (11 markdown cells), `README.md`, all of `cdk/`, `services/*`, `scripts/*`, `docker-compose.yml`, `load-test/load-test.yml`, the 22-page report PDF (text and all 25 embedded screenshots), the synthesized `cdk.out/Week4MicroservicesStack.template.json`, and git history. For the Week 3 comparison I also read the Week 3 report and `week3-monolith-4/.../load-test/baseline.out`.

Report author: Vasu Vinodbhai Bhut. Lecture: Dino Konstantopoulos, 29 Sep 2026 (main notebook) and 1 Oct 2026 (break notebook).

Legend: **[GOTCHA]** marks something the TA may probe, such as a mismatch between the report and the code, a subtle bug, or a number that needs explaining. **[INFERRED]** marks my analysis rather than something the report states.

---

## 1. Topic overview and learning objectives

**One-sentence thesis of the lecture:** "We replaced function calls with network calls." Every behaviour in the demo follows mechanically from that change.

The Week 3 FastAPI monolith (EC2 + RDS + ALB) is cut into three services along its **Strategy-pattern seams**:
- `PaymentStrategy.process()` becomes `PaymentService POST /charge` (port 8001).
- `ShippingStrategy.calculate()` becomes `ShippingService POST /quote` (port 8002).
- `OrderService` (port 8000) keeps products, orders and users plus orchestration.

"The interface stays identical, the failure model does not."

**Learning objectives (from the notebook, close to verbatim):**
1. Explain why a Strategy-pattern seam in a monolith is the *natural* place to cut a service boundary, and why "natural" doesn't mean "free".
2. Draw the request path for `POST /orders` across API Gateway → OrderService → PaymentService/ShippingService, and identify every point where a network call replaced a local method call.
3. Predict, *before seeing the demo*, what happens to OrderService and to unrelated endpoints when PaymentService crashes, when ShippingService is slow, and when a timeout is misconfigured.
4. Enumerate the operational costs microservices introduce that did not exist in the monolith, and argue honestly about whether distributed tracing actually reduces those costs or just makes them look better in a dashboard.

**Course arc:** Week 3 Monolith → **Week 4 Microservices** → Week 5 Event-Driven Architecture (queues are "the usual answer" to this week's failure modes) → Week 6 splits the data layer (database-per-service). Week 4 deliberately keeps a **shared database** as a "stepping stone".

**Core trade-off (prof's conclusion):** "microservices cost latency (two extra network hops per order) while buying isolation". The hallmark is **blast-radius containment (at a price)**.

---

## 2. Concepts taught in each notebook

### 2.1 `sd-microservices.ipynb` (main lecture)

**§1.1 Prehistory**
- **RPC/CORBA/RMI/DCOM (1980s–90s):** these made remote calls look local ("as if"). The mistake was that hiding the network made its failure modes *easy to forget, not easy to handle*. CORBA introduced an IDL. COM was Microsoft's object model (DDE → OLE → COM → .NET/WCF).
- **SOA (2000s):** WS-* stack (SOAP messaging, WSDL contracts, UDDI registry) and the **Enterprise Service Bus (ESB)**, a centralized middleware doing routing, transformation, orchestration and often business logic.

**SOA vs microservices table (interview question):**

| | SOA (ESB-centric) | Microservices |
|---|---|---|
| Integration logic | Centralized in the ESB ("smart pipes, dumb endpoints") | In each service ("smart endpoints, dumb pipes", Fowler) |
| Governance | Central committee owns contracts | Each team owns its contract |
| Protocol | SOAP/XML over HTTP or MQ | REST, gRPC, async messaging, with no single mandated protocol |
| Data | Shared enterprise data model | Each service owns its data |
| Unit of reuse | ESB orchestration | The service, via its API |

The ESB became both a single point of failure and a governance bottleneck. Modern analogies from the lecture: ESB/middleware ≈ Kubernetes and service mesh; microservices ≈ AI agents; the ESB idea reincarnated ≈ MCP (Model Context Protocol: hosts, clients and servers solving the N×M integration problem).

**§1.2 Naming moment**
- **Amazon's Bezos mandate (~2002):** all functionality must be exposed through service interfaces, with no other inter-process communication and no technology constraint. This was an *ownership and communication rule*, and it later enabled AWS.
- **Netflix migration (2009–2012):** monolith to AWS services, small teams owning services end to end. Open-sourced **Hystrix** (circuit breaker), **Eureka** (service discovery), **Zuul** (API gateway).
- **Lewis and Fowler, "Microservices" (2014):** componentization via services, organization around business capabilities, decentralized governance and data, infrastructure automation, design for failure, evolutionary design. Many items are organizational, not technical.

**§1.3 DDD and where to cut (Eric Evans, 2003)**
- **Bounded context:** a boundary within which a model and its terms have one consistent meaning. "Order" inside OrderService is an aggregate. ShippingService gets only a shipping-relevant *view* across the contract (`weight_kg`, `item_count`, `method`).
- The Strategy interfaces *were already bounded contexts*.
- Good boundaries are **discovered** by modelling the domain inside a monolith first. "Microservices from day one" on a greenfield project is often a mistake because you don't yet know the real seams.

**§1.4 Conway's Law (Melvin Conway, 1968)**
- "Organizations design systems that mirror their own communication structure." Four teams tend to produce a four-part system.
- **Inverse Conway Maneuver:** restructure teams first to get the architecture you want.
- **Amazon two-pizza teams:** a team small enough to feed with two pizzas, owning a service end to end ("you build it, you run it").
- Microservices at a 5-person startup are often called a mistake: you pay the technical cost without the organizational payoff.
- Side fact from the notebook: Conway is also known for coroutines (`yield`, cooperative multitasking).

**§1.5 Fallacies of Distributed Computing (Deutsch 1994, extended by Gosling)**
The network is reliable; latency is zero; bandwidth is infinite; the network is secure; topology doesn't change; there is one administrator; transport cost is zero; the network is homogeneous. The break scenarios dramatize **#1 (reliable)** and **#2 (zero latency)**.

**§1.6 Standards layer**
- **Communication:** REST/JSON over HTTP/1.1 or 2 (our `/charge`, `/quote`). gRPC uses HTTP/2 and Protobuf (binary, typed, lower latency, less debuggable). Async messaging (AMQP/RabbitMQ, Kafka) decouples in *time* and is next week's answer.
- **Contracts:** OpenAPI (formerly Swagger) for REST, AsyncAPI for events.
- **Packaging/orchestration:** OCI image and runtime standard. Kubernetes is the de facto orchestration API. ECS is AWS's own orchestrator (EKS is managed Kubernetes).
- **Sidecar pattern and service mesh** (Istio, Consul, Linkerd, App Mesh): the ESB's useful functions rebuilt in a decentralized way.
- **Observability:** OpenTelemetry (vendor-neutral traces, metrics and logs) and W3C Trace Context headers. X-Ray is AWS's proprietary equivalent.
- **Resilience vocabulary (Nygard, *Release It!*, 2007):** **circuit breaker** (stop calling a failing dependency), **bulkhead** (isolate resources per dependency), and **timeout** as a deliberate decision. Hystrix popularized these and is now in maintenance mode.

**§1.7 Recap:** microservices are an organizational and architectural response to a specific pressure, paid for with a known cost (the fallacies). The standards stack makes the cost manageable; it does not make it disappear.

**§2.1–2.2 Seams to contracts: guarantees lost**

| Guarantee | Method call | HTTP call |
|---|---|---|
| Callee exists? | Yes (import system) | Unknown, so it must be discovered or resolved |
| Call returns? | Yes, or the process crashes | Maybe never, so you need a timeout |
| Fast? | Microseconds | Milliseconds to seconds |
| Atomic with my transaction? | Often (same DB transaction) | No: two outcomes to reconcile |
| Fails halfway? | One failure domain | Partial failure: someone must find out which side succeeded |

"They were never actually guarantees, they were properties of running in one process." The new job is the code *around* the interface: timeouts, retries, circuit breakers, idempotency keys.

**§2.3 Architecture in the lecture:** API Gateway → OrderService (ECS Fargate) → Payment/Shipping. The lecture's table says PaymentService "reads shared DB for audit" and ShippingService is stateless. **[GOTCHA]** In the actual code both are stateless with no DB access (README: RDS "accessed ONLY by OrderService"), and no API Gateway is deployed (see §3). Key fact: **neither downstream service depends on OrderService**, so dependency arrows point one way. That is why `GET /products/` survives.

**§2.4 Anatomy of POST /orders:** the gateway forwards to OrderService, which validates and then makes two outbound HTTP calls (DNS/service discovery, TCP, optional TLS, request, response) and assembles the result. The lecture says the calls are "most likely called concurrently". **[GOTCHA]** In the code they are **sequential**: shipping first, then payment, because the charge amount includes the shipping cost. "Every arrow is a place where the monolith had a guarantee and the microservice has a *policy*."

**§3 New break scenarios:** a Week 3 payment crash took the whole process down. Now PaymentService is a separate task, so its failure arrives as an HTTP error, connection refused or timeout, and OrderService can return a deliberate error. A slow ShippingService raises OrderService p99 only on requests that touch shipping, so the problem is **spatially contained**.

**§4 Operational cost**

| | Monolith | Microservices |
|---|---|---|
| Deployments | 1 | 3 |
| CloudWatch log groups | 1 | 3 |
| Alarm sets | 1 | 3 (and they interact) |
| Places to fail | 1 process | 3 services × every hop |
| Tracing | stack trace | distributed tracing (X-Ray) |

"Caveat Emptor: a distributed tracing dashboard that looks impressive is often *harder* to debug than a single log stream was." You need correlation IDs, synchronized clocks and correct header propagation. The prof said "I kinda gave up on X-Ray" and used CloudWatch instead.

**§5 Demo checklist (homework predictions)**
- A: Does OrderService return a clean, specific error? Does `GET /products/` stay unaffected?
- B: Does OrderService p99 climb while its median stays deceptively normal? Is products latency flat?
- C: Does a too-low timeout cause false failures? Does a too-high one make requests pile up and degrade OrderService's own health?
- X-Ray: time how long it takes to find the failing hop compared with `grep` on one log.

**§6 Docker concepts**
- VMs bundle a full OS kernel (GBs, minutes to boot). **Containers share the host kernel** and isolate with Linux **namespaces** (process, network and filesystem views) and **cgroups** (resource limits). They start in milliseconds to seconds.
- **Image** = read-only layered template (a class or recipe). **Container** = running instance (an object). **Dockerfile** = recipe.
- Why containers suit microservices: isolation, portability, density, fast scale-out.
- **Compose** (local, `docker compose`, not `docker-compose`) vs **ECS** (cloud). The same image runs in both ("build once, run anywhere").
- **§7.1 Why a Dockerfile per service:** Fargate runs containers, not code, and has no persistent server. CDK builds each image during `cdk deploy`, pushes it to **ECR**, and ECS runs it. One Dockerfile per service is what gives **independent deployability**.
- **§7.3 Local changes:** an X-Ray optional guard (`AWS_XRAY_SDK_ENABLED=false`). Compose wires services by container name (`http://payment:8001`) through Docker DNS, the local equivalent of Cloud Map. `depends_on: condition: service_healthy` handles start order.
- **§7.4 Docker Desktop:** Engine, CLI, Compose, a Linux VM (WSL 2 on Windows) and a GUI. Free for education and for companies under 250 employees or $10M revenue.
- **§7.5 demos:** alpine shell (ephemeral FS), named containers keep state, namespace isolation via htop, nginx in one line, polyglot runtimes, a custom image, `--restart unless-stopped` self-healing (like ECS desired state), and a user-defined bridge network where **Docker's embedded DNS at 127.0.0.11** resolves container names (redis `PING`/`PONG`).
- **§7.6 startup problems:** order never started because payment was unhealthy, caused by **missing curl in the slim image** (the health check uses curl) and the DB connection string. The Dockerfiles now `apt-get install curl`.
- **§7.7 port clash:** native Postgres on 5432, so compose maps **5433:5432**. Inside the Docker network services still use `postgres:5432`. Option C is to seed from inside the order container (`docker cp` + `docker compose exec`).
- **FastAPI returns 200 by default.** `status_code=201` must be explicit on POST `/orders/`.
- **§7.8 `docker compose exec <service>`** resolves a service name within the project of the current directory. **`docker exec <container>`** uses the global container name.

**§8 AWS deployment (assignment instructions)**
- The prof says: "Here is where you can start using AI… find a way to seed the database from the Fargate container, run the artillery scripts, use CloudWatch/X-Ray to watch and report your p99s, draft your full report… **No collaboration, bad grade**." Include *all* evidence (screenshots, Artillery summaries, watch consoles). Inconsistent or made-up data gets a 0.
- Deploy: `cdk synth`, then `cdk deploy`. The notebook estimates 20–25 min; the student's took 604.69 s deploy and 717.87 s total.
- Cost: about $0.59/hr vs $0.10/hr in Week 3, because of the NAT Gateway and 3 Fargate tasks. There is no "stop" for Fargate, so `cdk destroy` after every session.
- **Apple Silicon:** the build must target `linux/amd64` because Fargate defaults to x86_64. **[GOTCHA]** The student's Dockerfiles have no `--platform`, which is fine because they were built on an x86_64 Windows machine.
- **Bug fix 8.4.1:** `name.lower().replace('-', '_')` turns `PaymentService` into `paymentservice` but the folder is `payment_service`. Fixed with a hard-coded `service_dirs` dict ("It's a hack").
- **Bug fix 8.4.2:** `add_listener` on non-standard ports (8001/8002) needs an explicit `protocol=elbv2.ApplicationProtocol.HTTP`. Only 80 and 443 are inferred.
- VPC/IGW limit (5 per region): delete the Week 3 stack. **Non-ASCII characters** (em-dashes, arrows) in CloudFormation descriptions break the deploy. The student's fix commit changed "Public ALB: internet → OrderService" to plain ASCII.
- CDK logical IDs: `PaymentServiceService` = construct id `PaymentService` + `Service`; the actual ECS service name is `paymentservice`.
- Debugging commands: `aws ecs describe-services/describe-tasks`, log groups `/info7375/week4/<svc>`.
- Seeding on AWS: `aws ecs execute-command … --container OrderService --command /bin/bash --interactive` (ECS Exec), then a Python script that reads the `DB_SECRET` env var. Generate a fresh `payload.csv` because the AWS UUIDs differ from local.
- Replenishing stock: `UPDATE products SET stock_count=500` through ECS Exec.
- Break on AWS: A = `aws ecs update-service --desired-count 0` during the **Peak phase (180–480 s)**. B = `SHIPPING_LATENCY_MS: "3000"` via `cdk deploy --hotswap` (about 2 min, updates only task definitions and services). C = timeout 0.1 s (quick watch version, no Artillery). D = `PAYMENT_STUB_FAIL_RATE: "0.2"`.
- Scenario D table: Week 3 crash = everything down; Week 4 crash = orders fail, products fine. A clean 20% reject behaves the same in Week 3 and Week 4 because Strategy isolation already handled clean errors. The **crash** case is what Week 4 uniquely fixes.
- Conclusion: "The load test is intentionally identical to Week 3… the only variable changing is the architecture." **[GOTCHA]** That isn't quite true; see §6.6.

### 2.2 `sd-microservices-break-local.ipynb`

- The three new Week 4 scenarios: payment down (A), shipping slow (B), timeout misconfiguration (C). Breaks are injected with **environment variables** (compose locally, `stack.py` on AWS) rather than code edits.
- **Local baseline** (the prof's numbers, *not* the student's): 97,126 requests, 200 = 89,918, 201 = 6,945, 404 = 23, 409 = 240, 190 req/s, mean 140.5 ms, median 62.2 ms, p95 528.6 ms, p99 871.5 ms, max 1,482 ms, vusers 40,350, failed 0. 409 = 3.33% of 7,200 orders (stock depletion). 4xx is slower than 2xx because of endpoint mix, not error-handling cost. Open question: was 190 req/s enough to stress the 20+5 pool? (SQLAlchemy defaults would be 5+10=15.)
- **409 Conflict** means a well-formed request that conflicts with resource state (insufficient stock). Different from 400, 404 and 500.
- **Scenario A local:** `docker compose stop payment` made `/health` show `degraded` and products return 200, but the order returned **HTTP 500** because `httpx.ConnectError` wasn't caught. "Bad design!" Fix: catch `httpx.ConnectError` and return **502** "PaymentService unreachable" at both call sites. Lesson: return the right status codes for all conditions; "your service should not crash (ever!)".
- **Scenario B local:** `SHIPPING_LATENCY_MS=3000`. Curl loops show products at about 0.005–0.02 s and orders at about 3 s, but **orders flip between 201 and 504. "How come? You tell me!"** (answer in §7). The prof's Artillery run under 3 s latency collapsed: **errors.ERR_SOCKET_TIMEOUT 40,224, ECONNRESET 9, only 403×200 and 2×201, 405 responses out of 40,635 requests, vusers.failed 40,233, p99 8,024.5 ms, 38 req/s.** **Homework: "Explain what is going on in your report. What design pattern might you apply here to remedy the situation (just suggest the pattern, do not implement)?"**
- **Scenario B2 (graceful degradation):** curl loops with about 500 ms latency show products around 20 ms and orders around 0.52 s, all 201. **Homework:** "Report what you see in Scenario B2 and explain why." **Homework:** "What do you need to modify in docker-compose.yml in order to witness the same graceful degradation showcased in our curl loop above? Provide artillery report and justify."
- Lesson A: "Microservices contain blast radii and isolate disasters, albeit at the price of increased complexity and a relative slowdown of interprocess communication." Lessons B and C are left as homework.
- **Prometheus + Grafana (§2.6):** Prometheus **pulls** (scrapes `/metrics` every 5 s, exposed by `prometheus-fastapi-instrumentator`). Metric types include the histogram `http_request_duration_seconds`. PromQL p99 = `histogram_quantile(0.99, sum(rate(http_request_duration_seconds_bucket[1m])) by (le, handler))`. Grafana is only the visualization layer. Mapping: CloudWatch Metrics ≈ Prometheus, CloudWatch Dashboard ≈ Grafana.
- **Scenario C local** (3 terminals): part 1 `SHIPPING_LATENCY_MS=500`, `SHIPPING_TIMEOUT_S=0.1` gives a fast 504 (~0.1 s), a **false failure**. Part 2 latency 5000, timeout 30 gives 201 after about 5 s, a **slow cascade** risk. The right timeout is the healthy p99 plus a buffer (for example p99 ≈ 520 ms → 1.5–2 s). "A good design is built on the unluckiest user's dynamics." Hint: "You may need to fix load configuration in load-test.yml… you only have a certain connection pool size."
- **§5 Predict questions:** status code for payment unreachable; graceful degradation vs "silently succeeding with a broken order"; average vs p99 for Scenario B and which metric to alarm on; how to tell a too-short from a too-long timeout. A too-short timeout can also leave payment completed on the server after the client was told it failed, which is a **data consistency** problem.

---

## 3. Architecture of the lab

### 3.1 AWS (what `stack.py` actually deploys: 85 CloudFormation resources)

```
                         Internet / Artillery (student laptop)
                                     |
                         Public ALB  (HTTP :80, internet-facing, public subnets)
                                     |   SG PublicAlbSg: 0.0.0.0/0 -> 80
                         Target group OrderTg (IP targets, /health, 30s, 2 healthy/3 unhealthy, dereg 30s)
                                     |
             +------------- OrderService (Fargate 0.5 vCPU / 1 GB, private subnet, :8000) -------------+
             |   uvicorn --workers 2; owns products/orders/users; LRU cache; SQLAlchemy pool 20+5     |
             |   sidecar: amazon/aws-xray-daemon (UDP 2000, non-essential)                             |
             +----------+------------------------------------------+-----------------------------------+
                        | SQL :5432                                 | HTTP via env vars:
                        v                                           |  PAYMENT_SERVICE_URL  = http://<internal-alb-dns>:8001
          RDS PostgreSQL 15, db.t3.micro, 20 GB,                    |  SHIPPING_SERVICE_URL = http://<internal-alb-dns>:8002
          single-AZ, encrypted, isolated subnets,                   v
          creds in Secrets Manager (DbSecret)          Internal ALB (internet_facing=False, private subnets)
                                                        SG: only OrderService SG -> 8001, 8002
                                                 Listener :8001 (HTTP)       Listener :8002 (HTTP)
                                                        |                            |
                                         PaymentTg (/health, dereg 10s)   ShippingTg (/health, dereg 10s)
                                                        |                            |
                                  PaymentService (0.25 vCPU/512MB, :8001)   ShippingService (0.25 vCPU/512MB, :8002)
                                  POST /charge, stateless, 1 worker          POST /quote, stateless, 1 worker

  Also: Cloud Map PrivateDnsNamespace "info7375.local" (services registered as paymentservice/shippingservice/orderservice)
        ECS cluster "info7375-week4" with Container Insights; ECS Exec enabled
        VPC: 2 AZs x {Public, Private-with-egress, Isolated} /24 subnets, 1 NAT GW, 1 IGW
        3 log groups /info7375/week4/{orderservice,paymentservice,shippingservice} (1-week retention)
        SNS topic + 5 alarms; CloudWatch dashboard "INFO7375-Week4-Microservices"
```

**Request flow for POST /orders/:** client → public ALB :80 → OrderService. Product lookup and stock check in the DB (404/409). Then `POST /quote` to the internal ALB on 8002 and ShippingService (timeout `SHIPPING_TIMEOUT_S`). Then `POST /charge` to the internal ALB on 8001 and PaymentService (timeout `PAYMENT_TIMEOUT_S`, default 5 s). Then one DB transaction inserts the order and items and decrements stock. Response 201.

**GET /products/:** client → public ALB → OrderService LRU cache → RDS. It never touches Payment or Shipping. That separation is the isolation claim.

**[GOTCHA] No API Gateway.** The stack docstring, notebook and lecture diagram all say "API Gateway (HTTP API)". `apigwv2` and `integrations` are imported but unused, and the synthesized template has **zero** API Gateway resources. The real front door is the **public ALB**, and the student's report diagram correctly shows the ALB.

**[GOTCHA] Cloud Map is created but not used for routing.** OrderService calls the **internal ALB DNS** (stack.py:356–357). Cloud Map registers DNS names like `paymentservice.info7375.local`; the stack comment at line 90 says "http://payment.local:8001", which is wrong. Why the ALB anyway? It provides health-checked load balancing across tasks, connection draining (deregistration delay), and **per-target-group metrics**. The dashboard's "Internal ALB – payment + shipping latency" panel is what isolated each fault in the report. The cost is an extra hop and about $16+/month for the second ALB. Cloud Map (DNS-based client-side discovery) would remove the hop but loses those metrics and LB behaviour unless you add a mesh.

**Why a NAT Gateway?** Tasks run in private subnets with `assign_public_ip=False`. They need outbound internet to pull from ECR and to reach Secrets Manager, CloudWatch Logs and the X-Ray image on Docker Hub. The alternative is VPC endpoints.

### 3.2 Local (docker-compose.yml)
```
host:8000 -> order (week4-order)  --http://payment:8001--> payment (week4-payment)
                                  --http://shipping:8002--> shipping (week4-shipping)
                                  --postgres:5432--------> postgres:15 (week4-postgres, host port 5433, volume week4-pgdata)
```
Docker's embedded DNS resolves service names (the local equivalent of Cloud Map or the internal ALB). `depends_on: service_healthy` delays order until postgres, payment and shipping are healthy. X-Ray is disabled. `DB_SECRET` is passed as inline JSON. The student added Prometheus and Grafana locally for the report ("Bonus Observability"); those additions are **not** in the repo's compose file.

### 3.3 CDK constructs used
`ec2.Vpc`, `ec2.SecurityGroup`, `sd.PrivateDnsNamespace`, `rds.DatabaseSecret`, `rds.DatabaseInstance`, `ecs.Cluster`, `elbv2.ApplicationLoadBalancer` (×2), `iam.Role` (task role with `AWSXRayDaemonWriteAccess` and `CloudWatchAgentServerPolicy`, plus `db_secret.grant_read`), `logs.LogGroup`, `ecs.FargateTaskDefinition`, `ecs.ContainerImage.from_asset` (builds the Dockerfile and pushes to the CDK ECR assets repo), `ecs.ContainerImage.from_registry("amazon/aws-xray-daemon")`, `ecs.Secret.from_secrets_manager`, `ecs.HealthCheck`, `ecs.FargateService` (with `cloud_map_options`, `enable_execute_command`), `elbv2.ApplicationTargetGroup` (`TargetType.IP`, required for awsvpc/Fargate), `add_listener`, `sns.Topic`, `cw.Alarm` + `cw_actions.SnsAction`, `cw.Dashboard` + `cw.GraphWidget`, `cdk.CfnOutput`. `ecs_patterns` is imported but unused.

---

## 4. Code walkthrough (file:line)

### 4.1 `cdk/app.py`
Creates `MicroservicesStack(app, "Week4MicroservicesStack")`, with region from context (default us-east-1) and account from context. `cdk.json` sets `"app": "python app.py"`. The fix commit changed `python3` to `python` for Windows.

### 4.2 `cdk/stack.py` (660 lines)
- **27–39 docstring:** separate connection pools per service; Payment and Shipping are stateless; **shared DB is the intentional stepping stone**, and Week 6 splits it.
- **66–87 VPC:** `max_azs=2`, `nat_gateways=1`, three subnet types, /24 each.
- **91–96 Cloud Map** namespace `info7375.local`.
- **99–103** RDS SG with `allow_all_outbound=False`. **105** `DatabaseSecret(username="appuser")`.
- **107–128 RDS:** Postgres 15, **`InstanceClass.T3, InstanceSize.MICRO` (db.t3.micro)**, isolated subnets, `multi_az=False`, 20 GB, encrypted, `deletion_protection=False`, `RemovalPolicy.DESTROY`, `backup_retention=0`. **[GOTCHA]** The report §3.1 says **db.t4g.micro**, but the code and synthesized template say **db.t3.micro**. Correct this if asked.
- **131–136** cluster `info7375-week4`, `container_insights=True`.
- **139–153** internal ALB (`internet_facing=False`, private subnets).
- **156–168** shared task role (all 3 services share one role, which is less least-privilege).
- **171–279 `make_service()` helper:** a small factory function that produces each service the same way.
  - 177: `environment: dict = {}` is a mutable default argument. It is harmless here because it is only spread (`**environment`), never mutated.
  - 179–184: log group `/info7375/week4/{name.lower()}`, 1-week retention.
  - 186–191: Fargate task definition (cpu and memory per service).
  - 194–206: **X-Ray daemon sidecar** (`essential=False`, UDP 2000, `memory_reservation_mib=32`). This is the sidecar pattern from the lecture.
  - **208–213 `service_dirs` dict (the fix):** maps `"PaymentService"` to `payment_service`, and so on.
  - 215–243: app container with env `PORT`, `AWS_XRAY_DAEMON_ADDRESS=127.0.0.1:2000`, `LOG_LEVEL` plus the extra env. **secret `DB_SECRET`** comes from Secrets Manager as the whole JSON (username, password, host, port, dbname). The **container health check** is `curl -f http://localhost:{port}/health` with interval 30 s, timeout 5 s, 3 retries and a 60 s start period, which is why curl is in each Dockerfile.
  - 245–255: per-service SG allowing ingress **from the internal ALB SG** on the service port.
  - 257–273: `FargateService` in private subnets, no public IP, `service_name=name.lower()`, Cloud Map registration, `enable_execute_command=True`.
  - **276–277: every service's SG is allowed into RDS :5432**, and every service gets `DB_SECRET` even though Payment and Shipping never use a DB. **[GOTCHA]** This violates least privilege; the comment says "shared by all services".
- **282–291 PaymentService:** 256 CPU / 512 MB, `PAYMENT_STUB_FAIL_RATE "0"`, `PAYMENT_STUB_LATENCY_MS "50"`.
- **294–307 PaymentTg:** HTTP 8001, IP targets, `/health`, 30 s interval, **deregistration delay 10 s**.
- **310–318 ShippingService:** `SHIPPING_LATENCY_MS "10"` (added in the fix commit; the notebook originally relied on the code default).
- **320–333 ShippingTg:** same settings as PaymentTg.
- **336–347 internal listeners :8001 and :8002 with explicit `protocol=HTTP`** (fix commit).
- **350–362 OrderService:** **512 CPU / 1024 MB**. `PAYMENT_SERVICE_URL=http://{internal_alb.load_balancer_dns_name}:8001`, `SHIPPING_SERVICE_URL=…:8002`, `SHIPPING_TIMEOUT_S "3.0"` (added in the fix), `DB_POOL_SIZE "20"`, `DB_POOL_MAX_OVERFLOW "5"`. `PAYMENT_TIMEOUT_S` is **not set**, so it defaults to 5.0 s in code.
- **365–369 [GOTCHA]** `order_sg` allows `Peer.any_ipv4()` on 8000. It should be `public_alb_sg`. The risk is mitigated because tasks have no public IP, but this is not defense in depth.
- **370–379** internal ALB SG ingress only from `order_sg` on 8001 and 8002, so only OrderService can call Payment and Shipping.
- **382–419** public ALB SG (0.0.0.0/0:80), internet-facing ALB, `OrderTg` (`/health`, healthy 2 / unhealthy 3, dereg 30 s), listener :80.
- **422–449 alarms [GOTCHA]:** the "per-service **error** rate alarms" `Week4-{svc}-Errors` actually watch **`AWS/ECS CPUUtilization` > 80% for 3×1 min**. They are misnamed CPU alarms.
- **452–466** `Week4-PublicAlb-5xx`: `HTTPCode_Target_5XX_Count` Sum > 10 per minute for 2 periods. **[GOTCHA]** This counts only *target* 5xx (from OrderService). ALB-generated 502/503/504 are `HTTPCode_ELB_5XX_Count`, which is not graphed.
- **468–482** `Week4-PublicAlb-p99Latency`: `TargetResponseTime` p99 > **2.0 s** for 3 periods. The comment says this is higher than Week 3 because network hops add latency.
- **485–635 dashboard (9 widgets):**
  - Row 1: Public ALB RequestCount (Sum/min), p50/p99 TargetResponseTime, Target 5xx.
  - Row 2: ECS CPU per service, ECS Memory per service.
  - Row 3: RDS CPU, **RDS DatabaseConnections** (titled "shared pool"), **Internal ALB TargetResponseTime p99 per target group** (payment vs shipping).
- **638–659 outputs:** PublicAlbDns, InternalAlbDns, ClusterName, DbSecretArn, DbEndpoint, DashboardUrl, XRayUrl.

### 4.3 `services/order_service/main.py` (411 lines)
- **47–50 X-Ray guard:** `patch_all()` and `xray_recorder.configure(service="OrderService")` unless `AWS_XRAY_SDK_ENABLED=false`. On AWS that variable is unset, so X-Ray **is** enabled. **[INFERRED]** No ASGI middleware ever opens a segment (the X-Ray SDK has no built-in FastAPI middleware), so patched calls have no parent segment. That is the likely reason X-Ray "didn't work" for the prof and the student, and it can also add log noise and CPU overhead. Fixing it means adding a middleware that calls `xray_recorder.begin_segment`/`end_segment`, or switching to an OpenTelemetry sidecar or ADOT. The prof offered extra credit for this.
- **53–60** JSON logging (`python-json-logger`) with a root handler.
- **63–69 config:** `POOL_SIZE` 20, `MAX_OVERFLOW` 5. `PAYMENT_SERVICE_URL` and `SHIPPING_SERVICE_URL` use **`os.environ[...]`**, so the service crashes with a KeyError at startup if they are missing (fail fast on config). `PAYMENT_TIMEOUT_S` defaults to "5.0" and `SHIPPING_TIMEOUT_S` to "3.0". The README calls these URLs "the only references to where the other services live — same principle as the strategy factory dict in Week 3".
- **72–78** parse `DB_SECRET` JSON into a `postgresql+psycopg2://` URL.
- **80–88 engine:** `pool_size`, `max_overflow`, `pool_pre_ping=True` (detects dead connections), `pool_timeout=5` (wait at most 5 s for a pooled connection, then error), `pool_recycle=300`.
- **89–90** `SessionLocal`, `Base`. **[GOTCHA]** `Base` has **no models**, so `create_all` in `lifespan` (136) is a no-op. Tables come from the seed script.
- **93–127 in-process cache:** `cachetools.LRUCache(maxsize=500)` plus a manual timestamp dict for a **300 s TTL**, guarded by a `threading.Lock`, with hit and miss counters. The limitation is the same as Week 3: it is **per process**. With `--workers 2`, each worker has its own cache and its own pool.
- **130–138** `lifespan` context manager (startup log, create_all).
- **147–157** `log_requests` middleware logs method, path, status and `duration_ms` (the prof used `docker logs … | grep duration_ms`).
- **160–165** `get_db` dependency (a Session that is never actually used by the routes).
- **168–216 `/health` (sync `def`, runs in the threadpool):** DB `SELECT 1` ping, then `httpx.get(PAYMENT/health, timeout=2.0)` and `httpx.get(SHIPPING/health, timeout=2.0)`. Overall status is `error` if the DB fails and **`degraded`** if a downstream fails. **It always returns HTTP 200** with pool stats (`pool.size()`, `checkedout()`, `overflow()`) and cache stats. This is **health aggregation**.
  - **[GOTCHA]** `"overflow": -18` or `-19` in screenshots is normal. SQLAlchemy's QueuePool overflow counter starts at −pool_size, so −18 means only 2 connections are open.
  - **[INFERRED]** It is good that `/health` returns 200 when degraded. If it returned 5xx, the public ALB would mark OrderService unhealthy when Payment dies and take products down too, which is a cascading failure through health checks. The risk remains that `/health` makes 2 downstream calls with up to 2 s each, and the ALB/ECS health-check timeout is 5 s. A slow downstream could therefore make OrderService look unhealthy. Shallow liveness checks vs deep readiness checks is the standard answer.
- **219–244 `GET /products/`:** sync `def`, `limit=20`, `offset`, `category`. Cache key `products:{category}:{limit}:{offset}`, parameterized SQL. Responses are about 2,746 bytes per page.
- **246–264 `GET /products/{id}`:** cache key `product:{id}`; returns 404 if not found.
- **267–406 `POST /orders/` — `async def create_order` (status_code=201):**
  - 279–286: parse JSON, default `shipping_method` `flat_rate`, `card_token` `tok_test`; 400 if `user_id` or `items` is missing.
  - 293–308: `with engine.connect()` loops over items: 404 if the product is missing, **409 if `stock_count < qty`**, then accumulates subtotal and weight. The connection **is returned to the pool before** the network calls.
  - 311–312: `import uuid` inside the function; `order_id = uuid4`.
  - **313–333 shipping call:** `httpx.post(f"{SHIPPING_SERVICE_URL}/quote", json={weight_kg, item_count, method}, timeout=SHIPPING_TIMEOUT_S)`, then `raise_for_status()`. **`TimeoutException` → 504 "ShippingService timeout - try again"**; **`ConnectError` → 502 "ShippingService unreachable"** (added in the fix); **`HTTPStatusError` → 502 "ShippingService error"**.
  - 335: `total_amount = subtotal + quote["cost"]`. Payment depends on shipping, which is why the two calls are sequential.
  - **338–357 payment call:** `httpx.post(PAYMENT/charge, json={amount, card_token, order_id}, timeout=PAYMENT_TIMEOUT_S)`. **`TimeoutException` → 504**; **`ConnectError` → 502 "PaymentService unreachable"** (fix); **402 is passed through as 402 "Payment failed"**; any other non-200 → 502 "PaymentService error". There is no `raise_for_status()` here; codes are checked manually.
  - 362–390: **one transaction** (`engine.begin()`) inserts the order (status `confirmed`) and the order_items, runs `UPDATE products SET stock_count = stock_count - :qty`, and calls `cache_invalidate("product:{id}")`.
  - 398–406: returns order_id, status, total_amount, shipping_cost, shipping_method, payment_provider, transaction_id.

**Code-level issues in `create_order` to know cold:**
1. **[GOTCHA, most important, INFERRED] `async def` with blocking I/O.** `create_order` is `async def` but calls **synchronous** `httpx.post` and sync SQLAlchemy. That blocks the uvicorn worker's **event loop** for the whole downstream wait. With `--workers 2`, two concurrent slow orders freeze both workers, and then even `GET /products/` (a sync route) can't be accepted or answered. So **within OrderService the event loop is a shared resource**, just as Week 3's connection pool was. Low-concurrency curl loops look isolated (the other worker serves products), but under Artillery the blast radius leaks. This explains the prof's Scenario B collapse (40,224 socket timeouts, products included). It probably also contributes to the AWS baseline's multi-second median for *all* routes. Fixes: `httpx.AsyncClient` + `await`; or make the route a plain `def` so it runs in the threadpool (about 40 threads by default); a semaphore bulkhead per dependency; a circuit breaker.
2. **New client per call.** Module-level `httpx.post`/`httpx.get` create and tear down a `Client` (and SSL context) on every call, so there is no keep-alive connection reuse. It costs CPU and latency. This is the report's improvement #1.
3. **httpx `timeout=3.0` is per phase (connect, read, write, pool each 3 s), not a total deadline.** A call can exceed 3 s end to end. Around 3,000 ms of injected latency the read timeout races the response, which explains the 201/504 flapping.
4. **Other `TransportError`s on the payment path** (for example `ReadError` or `RemoteProtocolError`) are not caught and become a 500. Shipping's `HTTPStatusError` is caught, but shipping `ReadError` is not either.
5. **TOCTOU stock race.** The check (line 303) and the decrement (387) are separate, and the `UPDATE` has no `WHERE stock_count >= :qty`. Concurrent orders can oversell or drive stock negative. The report's improvement #2 suggests the conditional update.
6. **Partial failure / no saga.** Payment is charged *before* the DB commit. If the insert fails, the customer is charged with no order. If the payment call times out client-side, the charge may still succeed server-side, so the customer is told "failed" but was charged. `order_id` is sent as an idempotency key, but **PaymentService does not dedupe on it** (its docstring claims "Idempotency via order_id"; nothing stores it). The cures are a saga or compensation (refund), an outbox, and a real idempotency store.
7. **Cache staleness.** Only `product:{id}` is invalidated. The list cache `products:…` keeps stale `stock_count` for up to 300 s, and each worker has its own cache.

### 4.4 `services/payment_service/main.py` (161 lines)
- 36–39 X-Ray guard. `boto3` is imported but unused. **No DB.**
- 52–54: `FAIL_RATE = PAYMENT_STUB_FAIL_RATE` (default 0), `LATENCY_MS = PAYMENT_STUB_LATENCY_MS` (default 50), `PORT` 8001.
- 86–93 `/health` returns `{status ok, service, fail_rate, latency_ms}`. Scenario D was verified by `grep fail_rate`.
- **96–155 `POST /charge` (`async def`):** reads amount, card_token and order_id; **`time.sleep(LATENCY_MS/1000)` (123), a blocking sleep inside async def**; `random.random() < FAIL_RATE` returns **402** JSON `{success False, error "Stub: injected failure"}`; otherwise returns `{success True, transaction_id "stub_<16 hex>", provider "stub", amount_charged, duration_ms}`.
- **[INFERRED]** With 1 worker and a blocking sleep, PaymentService processes charges **serially**, so its capacity is about 1/0.05 s ≈ 20 charges/s. The Artillery peak is about 18 orders/s, which is close to saturation. `asyncio.sleep` would fix it.
- This is the Week 3 `StubStrategy` turned into a service.

### 4.5 `services/shipping_service/main.py` (158 lines)
- 47: `LATENCY_MS = SHIPPING_LATENCY_MS` (default 10).
- **51–65 `STRATEGIES` dict (the Strategy pattern as a dispatch table of lambdas):**
  - `flat_rate`: cost 5.99, eta 5 days.
  - `weight_based`: 2.99 + 1.50 × weight, eta 3 days.
  - `express`: 19.99, eta 1 day.
- 98–105 `/health` returns `available_methods` and `injected_latency_ms` (this is how Scenario B was verified: `injected_latency_ms: 3000.0`).
- **108–152 `POST /quote` (`async def`):** returns 400 for an unknown method, then **`time.sleep(LATENCY_MS/1000)` (140, blocking)**, computes the result and returns `{cost, method, eta_days, duration_ms}`. Fully stateless and "trivially horizontally scalable".
- **[INFERRED, big]** With 3,000 ms latency, one worker and a blocking sleep, ShippingService serves **one quote at a time: about 0.33 quotes/s**. Under Artillery (~18 orders/s) a queue grows without bound, so OrderService times out (504) or waits. Its own `/health` is also delayed, which can make the OrderService health aggregator report it degraded or let ECS health checks fail. The 30 s max for Shipping `/quote` p99 in the student's Grafana panel is consistent with requests **queueing** behind each other in Scenario C part 2 (latency 5 s, timeout 30 s), not just the 5 s sleep.

### 4.6 Dockerfiles and requirements
- All three use `python:3.12-slim`, `apt-get install -y curl` (for health checks), `pip install --no-cache-dir -r requirements.txt`, `COPY main.py`, and `EXPOSE` the port.
- CMD: **Order `uvicorn … --workers 2`**; Payment and Shipping use **`--workers 1`**.
- Layer ordering copies requirements before code, so the dependency layer stays cached.
- Order requirements: fastapi, uvicorn[standard], sqlalchemy ≥2, psycopg2-binary, python-json-logger, aws-xray-sdk, boto3, httpx, cachetools, pydantic. Payment and Shipping have no DB libraries.

### 4.7 `docker-compose.yml`
- `version: "3.9"` is obsolete; Compose warned about it in the student's screenshots.
- postgres:15 with `POSTGRES_USER appuser`, `POSTGRES_PASSWORD localpassword`, `POSTGRES_DB microservicesdb`; ports **5433:5432**; volume `week4-pgdata` (this is why "where did the DB contents come from?" is answered by the named volume); `pg_isready` health check every 5 s.
- payment: env `FAIL_RATE 0` (comment: 0.2 for D), `LATENCY 50`, X-Ray off; curl health check every 10 s.
- shipping: `SHIPPING_LATENCY_MS "10"` (comment: 3000 for B).
- order: `DB_POOL_SIZE 20`, `MAX_OVERFLOW 5`, `PAYMENT_SERVICE_URL http://payment:8001`, `SHIPPING_SERVICE_URL http://shipping:8002`, **`PAYMENT_TIMEOUT_S 5.0`, `SHIPPING_TIMEOUT_S 3.0`**, inline `DB_SECRET` JSON with host `postgres`, port 5432; `depends_on` all three `service_healthy`; health check retries 5, start_period 30 s.

### 4.8 `load-test/load-test.yml`
- Target `http://PUBLIC_ALB_DNS_HERE`.
- Phases: **Warm-up 60 s @10/s → Ramp 120 s 10→100/s → Peak 300 s @100/s → Ramp-down 60 s 100→5/s** (540 s total, 9 min).
- Total VUs = 600 + 6,600 + 30,000 + 3,150 = **40,350**.
- Scenarios (weights):
  - **Browse 70** = 3 GETs: `/products/`, `?offset=20`, `?offset=40`.
  - **Get single 10** = `/products/{{product_id}}`.
  - **Place order 18** = POST `/orders/` qty 1 flat_rate.
  - **Health 2** = `/health`.
- Expected requests ≈ 0.7×40,350×3 + 0.3×40,350 ≈ **96.8 K**; the prof got 97,126. Peak ≈ 100 VU/s × 2.4 ≈ **240 req/s**, of which about 18 orders/s.
- **[GOTCHA] Not actually identical to Week 3's file.** Week 3 Browse made **one** request (`/products/?limit=20&offset={{ $randomNumber(0,45) }}`), so Week 3 had 40,350 requests total. Week 3 also had `expect` status checks, `ensure: p99 300 / maxErrorRate 1`, and **`skipHeader: true`**. Week 4 sends about 2.4× the requests and, with only 3 distinct pages, gets a far higher cache hit rate.
- **[GOTCHA]** Without `skipHeader`, the CSV header row `user_id,product_id` can be used as data, giving literal product_id "product_id" and a **404**. That likely explains the small number of 404s in the baseline runs (the prof's run had 23).

### 4.9 `scripts/break_scenarios.py`
A CLI helper with a `COMMANDS` dict dispatcher: `check_services` (GET `/health` through the public ALB), `inject_payment_failure` (only *prints* instructions: edit `stack.py`, then `cdk deploy --hotswap`), `inject_shipping_latency` (prints instructions and what to watch), `stop_payment_service` / `restore_payment_service` (real `boto3 ecs.update_service desired_count 0/1`), and `check_xray` (prints the console URL).

### 4.10 `scripts/seed_local.py`
Default URL `postgresql+psycopg2://appuser:localpassword@localhost:5433/microservicesdb`. Creates the 4 tables (`products`, `users`, `orders`, `order_items`), **TRUNCATEs them CASCADE**, then seeds 1,000 products (8 categories, price 5.99–299.99, stock 10–500, weight 0.1–10 kg), 500 users (`userNNNN@lab.example.com`) and 5,000 historical orders plus items, committing in batches.

### 4.11 Git history (Week 4)
- `a1fbd49` (29 Sep): initial Week 4 files (bundled into the "Complete Week 3 lab" commit).
- **`64729fc` (13 Oct): fixes**:
  - (1) `cdk.json` `python3` → `python`.
  - (2) `stack.py`: `service_dirs` mapping, explicit `protocol=HTTP` on both internal listeners, `SHIPPING_LATENCY_MS "10"` on Shipping, `SHIPPING_TIMEOUT_S "3.0"` on Order, ASCII-only SG description.
  - (3) `order_service/main.py`: added `except httpx.ConnectError` → 502 for **both** shipping and payment.
  - (4) added `sd-microservices-break-local.ipynb`.
- `7e4a530` (13 Oct 21:50): added the report PDF.
- **[GOTCHA, timeline]** The local Scenario A screenshot is dated **2026-10-06**, before the ConnectError fix, which is why the report shows **500s** locally. The repo code now returns 502. If the TA asks "your code catches ConnectError, so why 500?", the answer is that the local test ran before the fix was committed on 13 Oct.

---

## 5. Homework and assignment questions, with the student's answers

| # | Question (verbatim or close) | Where | What the report says (or a gap) |
|---|---|---|---|
| 1 | Predict the HTTP status and body OrderService should return when PaymentService is unreachable. Graceful degradation vs "silently succeeding with a broken order"? | main §3, break §5 | Report: the local run gave a generic 500 after about 3.2 s; recommends catching `ConnectError` and returning **503** with a short connect timeout. (The code returns **502**; both are defensible, see Q&A.) AWS: about 93 target 5xx with the catalog still 200. |
| 2 | Scenario B: does p99 climb while the median stays normal? If you only watch the *average*, would you notice? Which metric should you alarm on? | main §5, break §5 | Not answered explicitly. Use p99 (the tail). The stack alarms on ALB p99 > 2 s. |
| 3 | Scenario C: too low gives false failures, too high gives pile-ups. How do you tell them apart in logs, metrics or traces? | break §5 | Report: 0.1 s gave fast 504s (false failure); 30 s held requests about 5 s (slow cascade risk). It does not explicitly answer how to distinguish them. Answer: compare the wait time on the failing hop with the configured timeout and with the downstream's own `duration_ms` and latency metric. |
| 4 | Time how long it takes to find the failing hop in X-Ray compared with grepping one log. | main §5 | Report: no X-Ray traces; CloudWatch was used; each service would need instrumentation. |
| 5 | Local Scenario B (pre-Artillery): orders flip between 201 and 504. "How come? You tell me!" | break §2.3 | Not addressed explicitly. Answer: 3,000 ms latency against a 3.0 s read timeout is a race at the boundary. |
| 6 | "Explain what is going on in your report. What design pattern might you apply here to remedy the situation (just suggest the pattern, do not implement)?" (the prof's collapsed Artillery run under 3 s latency) | break §2.3 | Report §5 recommends a **circuit breaker** plus right-sized timeouts, connection reuse and not holding DB connections. It mentions **bulkhead** in Scenario D. Model answer in §7. |
| 7 | "Report what you see in Scenario B2 and explain why." | break §2.4 | Report §2.4: orders about 3.1–3.2 s; products about 8–66 ms; Grafana Products p99 18.8 ms vs Order p99 4.97 s. |
| 8 | "What do you need to modify in docker-compose.yml in order to witness the same graceful degradation showcased in our curl loop above? Provide artillery report and justify." Hint: fix load in load-test.yml given the pool size. | break §2.4, §3.5 | **Gap:** no explicit answer. The Figure 12 Artillery summary is a short run (see §6.3). Model answer: set `SHIPPING_LATENCY_MS` to about 500, keep `SHIPPING_TIMEOUT_S` above the shipping p99 (for example 1.5–2 s), give shipping more capacity (a compose `command:` override with `--workers N`, or async sleep), and lower the Artillery arrival rate so concurrency stays within pool and worker capacity. |
| 9 | Lessons learned B and C (homework placeholders) | break §2.5 | Report conclusion: timeouts trade false failures against hangs; observability pinpoints faults; zero-cost tuning. |
| 10 | AWS: seed from the Fargate container, generate payload, run the Artillery baseline, run A–D with CloudWatch/X-Ray, **explain what stack.py does**, compare the W3 vs W4 `POST /orders` p99, include all evidence. | main §8 | Report §3 (all of A–D) and §4 (comparison table). §3.1 explains the stack briefly. |
| 11 | Extra credit: fix X-Ray. | main §8.12 | Not done; the report explains why it relied on CloudWatch. |
| 12 | **"Without any additional expenditures on AWS (no scaling up, no scaling out, no extra VMs/Fargate tasks), and without changing the architecture for Week 4, is there anything you can do to improve the design to improve your load test results?"** | report §5 | **Yes.** (1) A shared `httpx.AsyncClient` with keep-alive (`max_keepalive_connections=50, max_connections=100`). (2) Don't hold a DB connection across downstream calls: validate, release, call, then a short transaction with conditional `UPDATE … WHERE stock_count >= :qty`. (3) Stale-while-revalidate catalog cache plus cached serialized JSON. (4) Right-sized timeouts (internal p99 about 142 ms, so about 1–2 s), a short connect timeout, and an in-memory **circuit breaker** (open after 5 failures for 15 s, return 503). (5) Lower per-request CPU (ORJSONResponse, less logging, small pages); be careful with 2 workers on 0.5 vCPU because each worker has its own pool and cache. **Rejected:** `asyncio.gather` for shipping and payment, because the charge includes shipping (106.70 + 5.99 = 112.69). |
| 13 | In-class questions: where do the periodic health checks come from? Are we using the right port? Where did the DB contents come from? Will hotswap give a new ALB? Why a Dockerfile per service? Why 201? | notebooks | See Q&A §7. |

---

## 6. Report summary: every number and claim

### 6.1 Executive summary and architecture (pp. 1–2)
Three services: OrderService :8000 (catalog, orders, DB, orchestration), PaymentService :8001 (`/charge`), ShippingService :8002 (`/quote`). Tested on local Docker Compose with Prometheus and Grafana, and on AWS (ECS Fargate, ALBs, RDS, CloudWatch). **Figure 1:** Client/Artillery → Public ALB → OrderService (SQL to RDS); HTTP to Internal ALB :8001 → Payment and :8002 → Shipping. Core trade-off: "two extra network round trips per order" in exchange for blast-radius isolation and independent scalability.

### 6.2 Local setup (pp. 2–6)
- **Figs 2–7:** all 4 containers healthy. Seeded 1,000 products, 500 users and 5,000 orders. Order `/health` ok. Shipping health shows 10 ms injected latency. Payment health shows `fail_rate 0.0`, latency 50 ms. Products list. End-to-end order **confirmed, total 112.69 = 106.70 + 5.99 flat rate**.
- **§2.2 local baseline (Figs 8–10):** watcher loops (catalog and orders; the student used a `scripts/watch_orders.py` that is not in the repo). The catalog returned all 200s at about **14–30 ms**, with occasional spikes up to about 260 ms. Orders were confirmed but interleaved with **"Insufficient stock" 4xx (409)** because the same product was reused; that is business validation, not failure. **Grafana:** Order p99 and Products p99 both **about 99 ms**, total about 2.53 req/s, **error rate 19.4%** (the tile counts 4xx plus 5xx, so it includes the stock rejections).
  - **[GOTCHA, INFERRED]** "Exactly 99 ms for both" is a **histogram bucket artifact**. When every observation falls under the 0.1 s bucket bound, `histogram_quantile(0.99)` interpolates to 0.99 × 100 ms. Likewise Order p99 **4.97 s** in Scenario B is about 2.5 + 0.99 × (5 − 2.5) s inside the (2.5 s, 5 s] bucket, even though orders really took about 3.1–3.2 s. Shipping `/health` 4.95 ms and `/metrics` 9.89 ms follow the same 0.99 × bucket-bound pattern.
- **§2.3 local Scenario A (Fig 11, 2026-10-06):** `docker compose stop payment`. Orders returned **500 after about 3.2–3.6 s** (one at 0.061 s), then 201 again within seconds of `start`. The report explains the delay as a **failed DNS lookup** of the stopped container (`[Errno -2] Name or service not known` in `/health`). `/health` showed `degraded` (payment error, db and shipping ok; cache hits 3,216, misses 70, hit_rate 0.979; pool_size 20, overflow −18). Catalog stayed 200 at about 8–35 ms. Lesson: blast-radius containment.
- **§2.4 local Scenario B (Figs 12–13):** `SHIPPING_LATENCY_MS=3000`. Orders went from about 0.15 s to **about 3.1–3.2 s** (all 201). A few errors ("Remote end closed connection", WinError 10054) were from the container restart. Catalog about 8–66 ms.
  - **Fig 12 Artillery summary (small run):** vusers.created **1,215**, completed 1,215, failed **0**, http.responses **2,937**. By scenario: Browse 861, Get single 114, Health 23, Place order 217. response_time max 3,233, mean 237.6, median 6, **p95/p99 3,134.5 ms**. Session length median 26.3 ms, max 3,238.1 ms. **[GOTCHA, INFERRED]** 1,215 VUs means the run covered only about the first 90 s (600 warm-up VUs plus about 30 s of ramp), so it was stopped early or a reduced profile was used. Be ready to explain.
  - **Fig 13 Grafana:** Order p99 **4.97 s** vs Products p99 **18.8 ms**, error rate **0%**, 3.78 req/s. Shipping `/quote` p99 mean **3.26 s**, max **30 s** (the report attributes the 30 s peak to the Scenario C long-timeout run).
- **§2.5 local Scenario C (Figs 14–15):** timeout 0.1 s gave **fast 504s in about 0.13–0.23 s**. Timeout 30 s with latency 5,000 ms gave **201 after about 5.1–5.2 s**. Brief catalog errors coincided with `docker compose up -d order shipping` recreating containers, which are "restart artefacts, not blast-radius leakage".

### 6.3 AWS (pp. 11–19)
- **§3.1 deployment:**
  - VPC: 2 AZs, NAT and IGW.
  - RDS: "**db.t4g.micro**" **[GOTCHA: the code and template say db.t3.micro]**.
  - Compute: cluster `info7375-week4`, Order 0.5 vCPU / 1 GB, Payment and Shipping 0.25 vCPU / 512 MB.
  - **Fig 16:** **85/85 resources CREATE_COMPLETE, deployment 604.69 s, total 717.87 s.** Outputs: PublicAlb `Week4M-Publi-CEZYGKcAZEfK-1551347771.us-east-1.elb.amazonaws.com`, internal ALB `internal-Week4M-Inter-7IAGE0tLJONz-…`. RDS finished at 11:01:21 pm, ECS Order service at 11:05:44 pm.
  - **Fig 17:** `/health` ok, **DB ping 4.1 ms**, payment and shipping ok, cache cold, overflow −19.
- **§3.2 AWS baseline (Fig 18):**
  - **Total requests 54,523**; 2xx = **20,802 × 200 + 2,005 × 201**; **5xx = 0**; response time **min 26 ms, median 3,197 ms, p95 5,826 ms, p99 6,976 ms**.
  - Dashboard: request count peak about **9.32 K per period** (per 1-minute period); **Public ALB 5xx: no data**; **OrderService CPU 99.9%**; Payment and Shipping under about 10%; internal ALB payment and shipping p99 **peaked at about 142 ms**; RDS CPU single digits after a seeding spike of about 48.95%; **RDS connections peaked about 36**; Public ALB p99 axis up to about 7.7 s; OrderService memory up to about 39.5%.
  - Conclusion: the multi-second median comes from **OrderService CPU saturation**, not downstream services or the DB.
  - **[GOTCHA]** 20,802 + 2,005 = **22,807 successes out of 54,523**, so about **31.7 K requests did not return 2xx and are not 5xx**. They are probably 4xx (409 stock, 404 header row) and/or **client-side Artillery errors (ETIMEDOUT/ECONNRESET)**, which never appear in ALB metrics. Also 54,523 is only about 56% of the roughly 97 K requests this profile normally generates, which **[INFERRED]** suggests many Browse VUs aborted mid-flow after a failed request. Check the raw Artillery output before the viva.
  - **[INFERRED]** Additional root causes beyond CPU: the blocking event loop (async route plus sync I/O on 2 workers), a new httpx client per call, possible X-Ray patching overhead, and a 4× smaller compute budget than Week 3 (t3.medium 2 vCPU vs 0.5 vCPU Fargate).
- **§3.3 AWS Scenario A (Fig 19):** `aws ecs update-service … --desired-count 0` "during active load". **About 93 target 5xx burst at about 03:30** (the dashboard axis reads 92–94 with one point). Internal ALB payment latency fell to zero as the task deregistered. Catalog 200 OK. **[GOTCHA, INFERRED]** In Fig 19 the request count drops to about 0 around 03:27–03:29 and rises again at 03:30, so the 5xx point coincides with a *new* burst after the main baseline traffic ended. Be honest about the timing if asked. **[INFERRED] Mechanism on AWS:** with zero registered targets, the internal ALB itself answers **503**. OrderService has no `ConnectError` here (the ALB is reachable), so line 356–357 maps the non-200 to **502 "PaymentService error"**, which counts as a *target* 5xx on the public ALB. It fails fast, with no timeout wait. `/health` shows payment error because the ALB's 503 body is HTML and `r.json()` raises.
- **§3.4 AWS Scenario B (Figs 20–22):**
  - `cdk deploy --hotswap` with **`SHIPPING_LATENCY_MS "3000"` and `SHIPPING_TIMEOUT_S "10.0"`**. Hotswap updated the Order and Shipping task definitions and services in **145.69 s** (total 246.2 s). Health shows `injected_latency_ms 3000.0`. CDK warned the next full deploy should use `--revert-drift` (hotswap creates drift).
  - Single request timing via PowerShell `Measure-Command`: **products 366.08 ms (200), order 3,412.44 ms (201)**.
  - Fig 22: **internal ALB shipping p99 about 3.1 s, payment p99 about 2 ms flat**; **RDS connections about 2 → 12**; OrderService CPU up to 75.67%; request count up to 4.33 K; public p99 up to 7.6 s. No 5xx in the window.
  - The report says the connection rise is "consistent with each in-flight order holding a DB connection while it waits". **[GOTCHA, INFERRED]** In the code the connection is released before the network calls (lines 293–308) and the injected Session is never used. RDS `DatabaseConnections` counts **open** connections, including idle pooled ones, across 2 workers × (20+5). It rises with concurrency peaks and pooled connections stay open. The report hedges ("appears"), but know the accurate answer.
- **§3.5 AWS Scenario C (Fig 23, redeployed stack `…jf1gD0TwVZrS…`):** shipping 500 ms, timeout 0.1 s. Result: **HTTP/1.1 504, `{"detail":"ShippingService timeout - try again"}`, `server: uvicorn`** (so it came from OrderService, not the ALB, whose header would be `awselb/2.0`), Content-Length 48, 01:21:01 GMT. Products **200 at 01:21:05**, Content-Length 2,746. curl `-i` printed no timing; local was 0.13–0.23 s. The 504 appears on the Public ALB 5xx widget at 01:21. **[GOTCHA]** The report says the 100 ms limit is applied via "`httpx.AsyncClient(timeout=0.1)`", but **the code uses sync `httpx.post(..., timeout=SHIPPING_TIMEOUT_S)`**, not AsyncClient. Correct this if probed. **[GOTCHA]** The report says the stack "was redeployed" (a different ALB name). Hotswap does **not** change the ALB, so a new name means a full destroy and redeploy.
- **§3.6 AWS Scenario D (Fig 24):** `PAYMENT_STUB_FAIL_RATE "0.2"`, 402 in about 50 ms, loops every 500 ms. The visible window showed **22 order responses: 20 confirmed and 2 "Payment failed" (about 9%)**. The student correctly notes the sample is small, so 20% is the configured rate rather than a measured one, and the loops didn't print status codes. Catalog loop uninterrupted. Business-level error 402 (not 5xx); bulkhead behaviour between the read and write paths. Order total in the capture was 159.87 with shipping 5.99. **[INFERRED]** With n = 22 and p = 0.2, P(≤2 declines) ≈ 15.5%, so 2 of 22 is unremarkable. Week 3 measured 21.0% (1,006 of 4,788).
- **§3.7 dashboard (Fig 25, 3 h window):** request count peak **143/period**; public p99 peak **354.5 ms**; **two isolated 5xx points of 1 each (about 00:50 and 01:21)**, the 01:21 one being the Scenario C 504 and the earlier one unexplained; ECS CPU **OrderService peak 74.18% at about 00:30** (seeding); ECS memory Order about 25% (axis max 28.81%), Payment and Shipping about 19%, no leak; RDS CPU 48.42% at start then about 4–5%; **RDS connections 0 → 2**; internal shipping p99 spike **310.3 ms at about 01:21**, payment low. **[GOTCHA, INFERRED]** Why 310 ms when latency was 500 ms? OrderService aborted at 100 ms, so the ALB may record client-closed requests differently, and with very few samples a 1-minute p99 can mix in fast `/health` passthrough calls. Answer honestly that it is a low-sample metric. X-Ray: an output link exists, but there are no traces.
- **§4 Week 3 vs Week 4 table:**
  - Order p99: W3 "lower (~80–150 ms)", W4 "higher (~350–500 ms baseline)".
  - Inter-service: in-process call (sub-microsecond) vs HTTP over the internal ALB (~10–30 ms per hop).
  - Blast radius: shared process, event loop and DB pool vs isolated.
  - Slow dependency: holds the shared loop and connections vs contained to checkout.
  - Scalability: scale the whole monolith vs scale OrderService (for example to 4 tasks) separately.
  - Deployment: redeploy everything vs independent deploys (hotswap).
  - **[GOTCHA]** The W4 "~350–500 ms baseline" doesn't match the measured AWS baseline **p99 of 6,976 ms** (median 3,197 ms). The Week 3 data the student has: Week 3 `baseline.out` p50 40 ms / p99 223.7 ms / 0 failed over 40,350 requests, and the Week 3 report baseline about 6 K requests/min, EC2 CPU 27.7%, RDS connections 21, no 5xx. Neither gives "80–150 ms". Be prepared to say these were light-load per-order estimates, or correct them. Also note the comparison is confounded by compute (Week 3 t3.medium, 2 vCPU, 4 GB vs Week 4 OrderService 0.5 vCPU) and the load profile (about 2.4× more requests).
- **§5 zero-cost improvements:** see table row 12 in §5.
- **§6 teardown (Fig 26):** `cdk destroy --force` printed "Week4MicroservicesStack: destroyed". About $0.59/hr (README estimate).
- **§7 conclusion:** method calls became network boundaries, adding latency but buying resilience. Blast radius was contained across A–D locally and on AWS; CloudWatch and Grafana pinpointed the bottleneck (OrderService CPU) and the faulty dependency; timeouts are the lever between false failures and hangs; zero-cost tuning helps.
- **Evidence table:** A: Fig 19, about 93 5xx, catalog 200. B: Figs 20–22, 3,412 ms vs 366 ms, shipping p99 about 3.1 s, payment about 2 ms. C: Figs 23/25, 504 timeout, catalog 200. D: Fig 24, confirmed orders interleaved with "Payment failed".

### 6.4 Week 3 reference numbers (for comparison questions)
- Week 3 baseline: about 6 K requests/min, EC2 CPU 27.7%, RDS connections 21, no target 5xx; `baseline.out`: 40,350 requests, 200 = 33,039, 201 = 7,125, 404 = 8, 409 = 178, mean 57 ms, p50 40 ms, p95 111.1 ms, p99 223.7 ms, max 1,549 ms, 72 req/s.
- W3 Scenario A (pool size 1): 18,121 failed VUs, p99 1,436.8 ms.
- W3 Scenario C (missing index): p50 40 ms, p99 175.9 ms.
- W3 Scenario D: 1,006 × 402 of 4,788 (21.0%), 28,233 product browses OK.
- Week 3 EC2 was **t3.medium** with `uvicorn --workers 2`; RDS t3.micro.

### 6.5 Discrepancy checklist (fix or explain before the viva)
1. RDS **db.t4g.micro** (report) vs **db.t3.micro** (code and template).
2. "`httpx.AsyncClient(timeout=0.1)`" (report §3.5) vs sync `httpx.post(timeout=...)` (code).
3. W4 order p99 "~350–500 ms" vs measured p99 6,976 ms; W3 "~80–150 ms" vs W3 p99 223.7 ms.
4. Local Scenario A returned 500 (pre-fix, 6 Oct) vs code that now returns 502; the report recommends 503.
5. "Order holds DB connection during downstream calls" vs code that releases it.
6. 22,807 of 54,523 baseline requests were 2xx with "0 5xx": what were the other ~31.7 K?
7. "Load test identical to Week 3": the flows, thresholds and `skipHeader` differ.
8. Scenario A 5xx timing (03:30, after the traffic dip) vs "during active load".
9. The lecture and stack docstring say API Gateway; none is deployed.
10. Alarms named "Errors" are CPU alarms.

---

## 7. Likely TA viva questions with model answers

### A. Concepts

**Q1. What is a microservice, and how is it different from SOA?**
An independently deployable service organized around a business capability, owning its data, communicating over lightweight protocols (Fowler and Lewis, 2014). SOA centralized integration in an ESB ("smart pipes, dumb endpoints") with central governance and a shared data model. Microservices use "smart endpoints, dumb pipes", decentralized governance and data per service. The ESB became a single point of failure and a governance bottleneck.

**Q2. State Conway's Law. How does it relate to microservices?**
Organizations design systems that copy their communication structure (Conway, 1968). Microservices are often a deliberate **Inverse Conway Maneuver**: shape small, autonomous teams (Amazon's two-pizza teams, "you build it, you run it") so the architecture follows. Without multiple teams, a 5-person startup pays the technical cost of microservices with none of the organizational benefit.

**Q3. What is a two-pizza team, and why does it matter here?**
A team small enough to be fed by two pizzas (about 6–10 people) that owns a service end to end. Small teams keep coordination costs low. Service boundaries become team boundaries, so teams can deploy independently, which is the payoff that justifies network costs.

**Q4. How did you decide where to cut services?**
Along the existing Strategy-pattern seams (`PaymentStrategy`, `ShippingStrategy`), which were already bounded contexts in DDD terms with explicit contracts. Good boundaries are discovered by modelling the domain in a monolith first, and ours already existed. ShippingService receives only a shipping-relevant view (`weight_kg`, `item_count`, `method`), not the whole Order aggregate.

**Q5. What did you lose when the method call became an HTTP call?**
Guaranteed existence (now needs discovery), guaranteed return (now needs a timeout), microsecond latency (now milliseconds to seconds), transactional atomicity (now two outcomes to reconcile), and a single failure domain (now partial failure). The interface stayed identical; the failure model changed. New code is needed around the interface: timeouts, retries, circuit breakers, idempotency keys.

**Q6. Name the fallacies of distributed computing. Which ones did the lab dramatize?**
Reliable network, zero latency, infinite bandwidth, secure network, unchanging topology, one administrator, zero transport cost, homogeneous network. Scenario A shows #1 (reliable) and Scenario B shows #2 (zero latency). Scenario C (timeouts) is how you cope with both.

**Q7. Is this lab truly database-per-service?**
No. It uses a **shared database** as an intentional stepping stone; Week 6 splits it. OrderService owns all tables. Payment and Shipping are stateless with no DB, although the stack still injects `DB_SECRET` into them and opens RDS to their security groups, which violates least privilege. Database-per-service gives data autonomy and independent schema evolution, at the cost of cross-service queries and consistency needing sagas or events.

**Q8. What is synchronous coupling, and how would you reduce it?**
OrderService blocks on two synchronous HTTP calls, so its availability is roughly the product of all three services' availability, and its latency is the sum. That is temporal coupling. Reduce it with timeouts, circuit breakers and bulkheads, or decouple in time with async messaging (a queue absorbs a slow or down consumer). That is next week's event-driven architecture: for example, emit `OrderPlaced` and process payment asynchronously, with an order status of PENDING until confirmed.

**Q9. Explain circuit breaker, bulkhead and timeout.**
- **Timeout:** bound how long you wait for a dependency.
- **Circuit breaker:** after N failures, "open" and fail fast without calling the dependency. After a cool-down, go "half-open" and probe with a trial request; on success, "close". It prevents retry storms and resource exhaustion (Nygard; Netflix Hystrix).
- **Bulkhead:** partition resources (thread pools, connection pools, semaphores, even processes or tasks) per dependency or route, so one slow dependency can't consume capacity needed by others.
- The lab code has **only timeouts**; no breaker, no retries, no bulkhead beyond the service split itself.

**Q10. Containers vs VMs? Image vs container?**
VMs virtualize hardware and each runs a full guest kernel (heavy, slow boot). Containers share the host kernel and isolate with namespaces (process, network, filesystem views) and cgroups (resource limits), so they start in milliseconds to seconds. An image is a read-only layered template (a class); a container is a running instance with its own writable layer (an object). On Windows and Mac, Docker Desktop runs a Linux VM (WSL 2) underneath.

**Q11. How do services find each other locally vs on AWS?**
Locally, Docker Compose's user-defined network has an embedded DNS server at 127.0.0.11 that resolves service names (`http://payment:8001`). On AWS, OrderService uses env vars pointing to the **internal ALB DNS name** on ports 8001 and 8002 (stack.py:356–357). A Cloud Map private DNS namespace `info7375.local` also exists with each service registered, but it isn't used for these calls.

**Q12. ECS vs Kubernetes, and what is Fargate?**
ECS is AWS's own orchestrator (task definitions, services, desired count). EKS is managed Kubernetes, the de facto standard API. **Fargate** is serverless compute for ECS/EKS: you specify CPU and memory per task and AWS runs it with no EC2 instances to manage. That's why there's no "stop", only scaling to 0 or destroying.

### B. Architecture and AWS specifics

**Q13. Walk me through `POST /orders` on AWS.**
Client → public ALB :80 → OrderTg → OrderService task (private subnet). It looks up products and checks stock in RDS (404/409), then POSTs `/quote` to the internal ALB on 8002 (ShippingTg, ShippingService), computes the total including shipping, POSTs `/charge` to the internal ALB on 8001 (PaymentService), then runs one DB transaction to insert the order and items and decrement stock, and returns 201. There are two extra network hops, each actually two legs (Order → ALB → task).

**Q14. Why two ALBs? Why not use Cloud Map directly?**
The public ALB is the internet entry point. The internal ALB (`internet_facing=False`) gives the downstream services health-checked load balancing, connection draining (10 s deregistration delay), and **per-target-group TargetResponseTime metrics**, which is how the dashboard isolated each fault. Cloud Map DNS would save a hop and an ALB's cost but loses those features unless you add client-side logic or a mesh.

**Q15. Where is the API Gateway?**
There isn't one. The lecture diagram and the stack docstring mention API Gateway, and `apigwv2` is imported, but the stack only creates a public ALB; the synthesized template has zero API Gateway resources. The report's diagram correctly shows the ALB.

**Q16. Why is there a NAT Gateway, and what does it cost?**
Tasks run in private subnets without public IPs. They need egress to pull images from ECR, read Secrets Manager, ship logs to CloudWatch, and pull the X-Ray daemon image. The NAT Gateway is a major part of the roughly $0.59/hr README estimate. Alternatives are VPC endpoints (also cost money) or public subnets with public IPs (less secure).

**Q17. Explain the security groups.**
- Public ALB SG: 0.0.0.0/0 → 80.
- OrderService SG: 8000 from any IPv4 (it should be restricted to the public ALB SG; the risk is mitigated by private subnets and no public IP).
- Internal ALB SG: only from OrderService SG on 8001 and 8002.
- Payment and Shipping SGs: only from the internal ALB SG.
- RDS SG: 5432 from all three service SGs, with no outbound.
- RDS sits in **isolated** subnets with no internet route.

**Q18. How do services get DB credentials?**
`rds.DatabaseSecret` creates a Secrets Manager secret. `ecs.Secret.from_secrets_manager(db_secret)` injects the whole JSON as env var `DB_SECRET` at task start, and the task role has `grant_read`. OrderService parses it into a SQLAlchemy URL (main.py:72–78). Locally, compose passes the same JSON inline.

**Q19. What health checks exist, and why does `/health` return 200 when degraded?**
Three layers:
1. **Container health check** (curl `localhost/health`, 30 s interval, 5 s timeout, 3 retries, 60 s start period). That's why curl is in each Dockerfile.
2. **ALB target group health checks** (`/health`, 30 s; Order also has 2 healthy / 3 unhealthy thresholds).
3. **OrderService `/health` aggregates** the DB and downstream health.

It returns 200 with `status: degraded` so a downstream outage doesn't make the ALB deregister a healthy OrderService, which would take products down too (a health-check-driven cascade). The risk is that this is a "deep" check making 2 downstream calls (2 s timeout each); a better design splits liveness (shallow) from readiness (deep).

**Q20. What is ECS Exec, and how did you seed RDS?**
`enable_execute_command=True` lets you run `aws ecs execute-command --cluster … --task … --container OrderService --command /bin/bash --interactive`, which uses SSM Session Manager with no SSH and no open ports. Inside the container `DB_SECRET` is already set, so the seed Python script connects to RDS (which is only reachable from inside the VPC).

**Q21. What does `cdk deploy --hotswap` do, and what are its risks?**
It bypasses a full CloudFormation update and directly updates the ECS task definitions and services (Scenario B took 145.69 s). The risk is **drift** between the template and real resources; CDK told the student the next full deploy should use `--revert-drift`. It's for development only, not production. It does not create a new ALB.

**Q22. What alarms did you have, and are they correct?**
SNS topic plus:
- `Week4-{Order,Payment,Shipping}Service-Errors`: these are actually **ECS CPU > 80% for 3 minutes** (misnamed).
- `Week4-PublicAlb-5xx`: target 5xx > 10 per minute for 2 periods.
- `Week4-PublicAlb-p99Latency`: p99 > 2 s for 3 periods.

Gaps: no ELB-generated 5xx (`HTTPCode_ELB_5XX_Count`), no per-route latency, no real error-rate metric from logs (a metric filter would be needed). It's worth admitting.

**Q23. Why didn't X-Ray work?**
**[INFERRED]** The services call `patch_all()` and run a daemon sidecar, but nothing creates a segment per incoming request. The X-Ray SDK has middleware for Flask, Django and aiohttp, not FastAPI, so patched outbound calls have no parent segment. You'd need a custom ASGI middleware (`begin_segment`/`end_segment` plus trace-header propagation) or OpenTelemetry/ADOT. The prof also "gave up on X-Ray", and CloudWatch per-target-group metrics were enough to attribute faults.

### C. Code-specific

**Q24. Show me how a downstream failure is mapped to HTTP codes.**
`order_service/main.py`:
- Shipping (313–333): `httpx.TimeoutException` → **504**, `httpx.ConnectError` → **502** "unreachable", `httpx.HTTPStatusError` (via `raise_for_status`) → **502** "ShippingService error".
- Payment (338–357): timeout → **504**, ConnectError → **502**, 402 passed through as **402** "Payment failed", any other non-200 → **502**.

Business errors stay 4xx (400, 404, 409, 402); infrastructure errors become 5xx (502/504).

**Q25. 502 vs 503 vs 504? Your report recommends 503 but the code returns 502. Which is right?**
- **502 Bad Gateway:** I'm acting as a gateway and got an invalid response or none.
- **503 Service Unavailable:** temporarily can't serve; pair it with `Retry-After`.
- **504 Gateway Timeout:** the upstream didn't answer in time.

For "PaymentService unreachable", 502 (the course's choice) and 503 are both defensible. 503 better signals "temporary, retry later", which suits a circuit-breaker open state. The key point is a deliberate, specific code instead of a generic 500.

**Q26. Why did local Scenario A return 500 and take about 3.2 s?**
That run (6 Oct) happened before the fix commit (13 Oct). `httpx.ConnectError` (DNS failure "Name or service not known" for the stopped container) wasn't caught, so FastAPI returned a 500. The roughly 3 s was spent on the failed name resolution. After adding `except httpx.ConnectError` the code returns 502 "PaymentService unreachable". A short connect timeout plus a circuit breaker would make it fail in milliseconds.

**Q27. On AWS, with payment at 0 tasks, which branch runs?**
**[INFERRED]** The internal ALB still exists and has no healthy targets, so it immediately returns **503**. There is no ConnectError or timeout. OrderService hits `if pay_resp.status_code != 200` → **502 "PaymentService error"**, which the public ALB counts as a target 5xx (the burst of about 93). The ALB masks the dead service, and this also makes the failure fast.

**Q28. Why are shipping and payment called sequentially and not with `asyncio.gather`?**
The charge amount = subtotal + `quote["cost"]` (line 335), so payment depends on shipping's result. Running them in parallel would mean charging before knowing the total, or authorizing first and capturing later. The report considered and rejected `gather` for that reason.

**Q29. Is there a problem with `async def create_order`?**
**[INFERRED]** Yes, a major one. It is `async def` but performs blocking I/O (`httpx.post` and SQLAlchemy sync calls), so each worker's event loop is frozen for the duration of the shipping and payment waits. OrderService runs only 2 uvicorn workers, so under concurrency both freeze and even `GET /products/` can't be served. The event loop becomes a shared resource, the microservices version of Week 3's shared pool. That's why curl-loop tests looked isolated but the Artillery run in the break notebook collapsed (40,224 socket timeouts). Fix: `httpx.AsyncClient` with `await`, or a plain `def` route (threadpool), plus bulkheads.

**Q30. Same question for PaymentService and ShippingService?**
Both use `async def` with `time.sleep(...)` on a single worker, so they process requests **one at a time**. Payment at 50 ms tops out at about 20 charges/s. Shipping at 3,000 ms tops out at about 0.33 quotes/s, so under load the queue grows, OrderService times out, and even shipping's `/health` stalls. `await asyncio.sleep(...)` or a `def` handler fixes it. So the "slow service" in Scenario B was also a *capacity-collapsed* service.

**Q31. What does `timeout=SHIPPING_TIMEOUT_S` mean in httpx?**
A float sets connect, read, write and pool-acquire timeouts to that value **each**. It is not an end-to-end deadline. With 3,000 ms injected latency and a 3.0 s read timeout, the response arrives right at the boundary, so orders flip between 201 and 504. That's the answer to the notebook's "How come?". It's also why AWS Scenario B used `SHIPPING_TIMEOUT_S=10.0`.

**Q32. Does OrderService hold a DB connection while waiting on shipping?**
In this code, no. The product lookup uses `with engine.connect()` and releases the connection before the HTTP calls (293–308). The injected `Session` is never used, so it never checks one out. The write uses a short `engine.begin()` transaction. The RDS `DatabaseConnections` rise (about 2 → 12 in Scenario B, about 36 in the baseline) reflects **open pooled connections** across 2 workers × (20 + 5 overflow) growing with concurrency, not connections held during waits. The report hedged ("appears"); this is the precise answer.

**Q33. What correctness bugs exist in order creation?**
1. A TOCTOU stock race: check then decrement without `WHERE stock_count >= qty`, so overselling or negative stock is possible.
2. Payment is captured before the DB commit with no compensation, so a failed commit means charged with no order.
3. A client-side timeout on `/charge` may leave the charge succeeded server-side ("false failure" plus inconsistency).
4. `order_id` is sent as an idempotency key, but PaymentService doesn't dedupe, so retries could double-charge.
5. Other transport errors (`ReadError`) become 500.
6. The product list cache isn't invalidated, so stock in the list is stale for up to 300 s.

**Q34. Explain the cache.**
`cachetools.LRUCache(maxsize=500)` plus a timestamp dict implementing a 300 s TTL, guarded by a `threading.Lock` because sync routes run in threadpool threads. It is per process, so the 2 workers have 2 caches; there's no cross-task coherence; and it is cold after every deploy (a cache-stampede risk, as in Week 3 Scenario B). Locally the hit rate reached 0.979. Week 4's load test only requests 3 list pages, which inflates the hit rate compared with Week 3's random offsets.

**Q35. What are the two `make_service` fixes, and why were they needed?**
1. `f"../services/{name.lower().replace('-', '_')}"` turned `PaymentService` into `paymentservice`, but the folder is `payment_service`. The replace only handles hyphens, not camelCase. The fix is the `service_dirs` dict (stack.py:208–213).
2. `add_listener(port=8001/8002)` needs `protocol=elbv2.ApplicationProtocol.HTTP` because CDK can only infer the protocol for 80 and 443 (336–347).

Also: `cdk.json` `python3` → `python` for Windows, and the ASCII-only SG description (CloudFormation rejects non-ASCII such as "→").

**Q36. What is the Strategy pattern doing in ShippingService now?**
`STRATEGIES` is a dict of name → calculate lambda (`flat_rate` 5.99 / 5 days; `weight_based` 2.99 + 1.50·kg / 3 days; `express` 19.99 / 1 day), selected by `method`, with 400 for unknown methods. It's the same pattern as Week 3, now behind an HTTP contract. In OrderService, the env-var URLs play the role of the Week 3 strategy factory dict.

### D. Results and numbers (the TA will probe these)

**Q37. Your AWS baseline median was 3.2 s and p99 7 s. Why so slow?**
The report's evidence: OrderService CPU pinned at 99.9% on 0.5 vCPU while Payment and Shipping were under 10%, internal hops p99 about 142 ms, RDS CPU single digits with about 36 connections. So OrderService was the bottleneck. **[INFERRED]** Contributing causes: the blocking event loop (`async def` with sync I/O on 2 workers), a new httpx client and SSL context per downstream call, possible X-Ray patching overhead, and a 4× smaller compute budget than Week 3's t3.medium. The fix is the report's §5 list (connection reuse, async I/O, less CPU per request), and/or scaling OrderService independently, which is a microservices benefit.

**Q38. Only 22,807 of 54,523 requests were 2xx and there were 0 5xx. Where did the rest go?**
Answer from your raw Artillery output if you have it. Likely 4xx (409 insufficient stock from depleted products; 404 if the CSV header row was read because `skipHeader` is missing) and **client-side errors (ETIMEDOUT/ECONNRESET)**, which never reach ALB metrics. The total is also only about 56% of the roughly 97 K requests this profile generates, consistent with VUs aborting their Browse flow after a failed request. ALB "no 5xx" doesn't mean "no errors".

**Q39. In Scenario A, why only about 93 5xx, and was the load actually running?**
Each failed order returns fast (ALB 503 → OrderService 502), so 5xx count equals the number of order attempts in that minute (about 1.5/s). In Fig 19 the main baseline traffic had dropped to about 0 around 03:27–03:29 and a new burst started at 03:30, so the outage overlapped with lighter traffic, not the 100 VU/s peak. Products kept returning 200.

**Q40. Scenario B: products 366 ms vs orders 3,412 ms. Is 366 ms "unaffected"?**
366 ms was a single PowerShell `Measure-Command` from a laptop over the internet, which includes client overhead and RTT, so it isn't comparable to server-side latency. The isolation evidence is the internal ALB panel: shipping p99 about 3.1 s while payment p99 stayed about 2 ms flat, plus products returning 200. Under heavier concurrency, products *could* degrade because of the event-loop issue in Q29.

**Q41. Why does Grafana show Order p99 4.97 s when orders took about 3.1–3.2 s, and both p99s exactly 99 ms in the baseline?**
`histogram_quantile` estimates percentiles by **linear interpolation inside histogram buckets**. If all orders fall in the (2.5 s, 5 s] bucket, the p99 estimate is about 2.5 + 0.99 × 2.5 ≈ 4.97 s. If everything is under 100 ms, the estimate is 0.99 × 100 ms = 99 ms. Accuracy depends on bucket boundaries, so trust the direction, not the exact value.

**Q42. Scenario C: how do you know the 504 came from OrderService and not the ALB?**
The response header said `server: uvicorn` and the body was the app's JSON `{"detail":"ShippingService timeout - try again"}`. An ALB-generated 504 would have `server: awselb/2.0` and an HTML body. The public ALB also counted it as a *target* 5xx (the 01:21 point).

**Q43. What's the right timeout value?**
Base it on the dependency's healthy tail latency plus a buffer: timeout ≈ p99 (or p99.9) × 2–3, while still failing fast enough to protect the caller. Internal p99 was about 142 ms under load, so about 1–2 s, with a short connect timeout (about 100–300 ms). 0.1 s produced false failures; 30 s produced slow cascades. Also consider a total deadline budget across hops, and alarm on p99, not the average (the average hides tail problems; the median can look "deceptively normal").

**Q44. Scenario D showed 2 of 22 declines (9%) with 20% configured. Is something wrong?**
No. It's a small sample: with n = 22 and p = 0.2, the probability of 2 or fewer declines is about 15%. Week 3 measured 21.0% over 4,788 attempts. The key point is that 402 is a fast business error (about 50 ms), so it causes no timeout accumulation, no pool pressure, and no effect on browsing. The prof noted that clean errors were already isolated in Week 3; the *crash* case is what Week 4 adds.

**Q45. How do Week 3 and Week 4 compare, fairly?**
Week 3 baseline: p50 40 ms / p99 223.7 ms, about 6 K requests/min, EC2 (t3.medium, 2 vCPU) CPU 27.7%, RDS connections 21, no 5xx. Week 4 AWS baseline: median 3,197 ms / p99 6,976 ms. But the comparison is confounded:
1. Compute: OrderService has 0.5 vCPU vs 2 vCPU.
2. The Week 4 load file sends about 2.4× the requests (3 GETs per Browse VU) and lacks `skipHeader` and `ensure`.
3. Two extra network hops per order.

The qualitative lesson holds: Week 4 pays latency and operational cost for blast-radius containment and independent scaling and deploys. To isolate the architecture variable, rerun with an identical load file and comparable CPU. **Be ready to correct the "~80–150 ms vs ~350–500 ms" table entry.**

### E. "What happens if" and design trade-offs

**Q46. What if ShippingService is down rather than slow?**
On AWS the internal ALB returns 503, `raise_for_status` raises `HTTPStatusError`, and the client gets 502 "ShippingService error" immediately. Locally (no ALB) you get a ConnectError and 502 "unreachable". Products are unaffected. Payment is never called, so nobody is charged, which is a good property of calling shipping first.

**Q47. What if RDS goes down?**
Everything in OrderService fails: products and orders return 500 (unhandled `OperationalError`, or `pool_timeout=5` errors), and `/health` reports `status: error` but still returns 200. Payment and Shipping stay healthy but are useless. The shared DB is the remaining single point of failure and shared failure domain; database-per-service (Week 6), Multi-AZ RDS, or read replicas plus cache serving would mitigate it.

**Q48. How would you scale this?**
Independently: raise OrderService `desired_count` (CPU-bound) and keep Payment and Shipping at 1, or use ECS Service Auto Scaling on CPU or ALB `RequestCountPerTarget`. Because Payment and Shipping are stateless, scaling them is trivial. Remember that each extra OrderService task adds 2 workers × 25 connections against a db.t3.micro's connection limit, so consider RDS Proxy or smaller pools.

**Q49. Add retries?**
Only with care: retries on non-idempotent `POST /charge` risk double charges unless PaymentService dedupes on an idempotency key (`order_id`). Use bounded retries with exponential backoff and jitter, only on idempotent or timeout-safe operations, inside an overall deadline, and behind a circuit breaker to avoid retry storms that amplify an outage.

**Q50. Does distributed tracing reduce the operational cost?**
Partially. It shows which hop is slow, but it requires instrumentation in every service, trace-context propagation, synchronized clocks and correlation across 3 log groups. The prof's point is that a fancy dashboard can be harder to use than one linear log; tracing is "a consolation prize" for the cost of distribution. In this lab, simple per-target-group CloudWatch metrics attributed every fault without traces.

**Q51. If you had one hour to improve results at zero cost, what would you change first?**
1. Make downstream calls truly async with a shared, keep-alive `httpx.AsyncClient` (fixes event-loop blocking and per-call client CPU).
2. Make the stubs use `asyncio.sleep`.
3. Set timeouts from measured p99 with a short connect timeout and add a circuit breaker.
4. Use a conditional stock UPDATE in one short transaction.
5. Cache serialized catalog pages.
6. Rerun the identical load test and compare.


---

<a id="week-5"></a>

# INFO 7375 - Week 5 Viva Prep Notes: Event-Driven Architecture (SNS fan-out to SQS to Lambda)

Sources analyzed: `Week-5/` (README, REPORT.md, Week5_EDA_Lab_Report.pdf [19 pages, the submitted version], 6 notebooks, cdk/, lambdas/, load-test/, scripts/, SS/ screenshots, cdk.out/ synthesized template and asset history), `W5L2/sd-event-driven.ipynb`, `W5L3/sd-event-driven.ipynb`, `W5L3/sd-week5-producer-demo.ipynb`, plus the Week-4 report PDF for comparison.

Convention: FACT = verified in code/screenshots/results.json. HYPOTHESIS = my best inference, label it as such if you say it in the viva.

---

## 0. TL;DR - the 12 things most likely to decide the viva

1. **Architecture in one breath:** `POST /orders` -> API Gateway (REST, stage `prod`, 500 rps / 1000 burst) -> `week5-order-producer` Lambda validates, writes `week5-orders` (DynamoDB, conditional put), publishes ONE `OrderPlaced` to SNS `week5-order-events` with MessageAttribute `event_type`, returns **201 "pending"** -> SNS fans out to 3 SQS queues (inventory + notification filtered to `OrderPlaced`/`OrderStatusUpdate`; analytics unfiltered) -> each queue has its own DLQ (maxReceiveCount 3, VT 180 s) -> 3 consumer Lambdas with batch sizes **10 / 1 / 25** -> DynamoDB inventory (+ processed ledger), DynamoDB sent-notifications + SES stub, Kinesis `week5-analytics` (1 shard).
2. **Patterns:** SNS topic = Observer *Subject*, the 3 subscriptions = *Observers*, `publish()` = `notify()`. Each SQS message = a serialized **Command** waiting for a decoupled executor. EIP vocabulary: Publish-Subscribe Channel (SNS), Point-to-Point Channel + Competing Consumers (SQS), Dead Letter Channel (DLQ), Message Filter (subscription filter policy), Envelope Wrapper (SNS envelope), Idempotent Receiver (processed tables). **The report never explicitly answers "what GoF patterns appear at infrastructure scale" - the instructor called this the first question every week. Have it ready.**
3. **Three consumers, three delivery guarantees:** Inventory = act-then-record (can double-decrement on crash, never silently skips); Notification = record-then-act / write-before-act (can miss an email, never sends two); Analytics = no dedup (duplicates are rounding error).
4. **Load test (FACT):** 20,250 requests; 17,449 x 201, 994 x 200 (health), **1,807 x 500 (8.9% of all, 9.4% of order requests)**; mean 79.9 ms, median 77.5, p95 115.6, p99 179.5, max 1022 ms; vusers.failed 0. The 500s are NOT counted as failures because `expect:` needs the Artillery expect plugin, which is not enabled.
5. **"50 arrivals/s = 500 orders/min" is an arithmetic error** (copied from the load-test.yml comment). 50/s = 3,000 req/min (~2,850 orders/min). The API GW dashboard confirms ~3.01K/min.
6. **Biggest hidden finding (FACT from screenshots):** `inventory-dlq` reached **17,450** messages = 17,449 load-test orders + 1 Workflow-A order. Every order used `product_id: "prod-widget-1"`, which is **not a seeded product** (seed uses `uuid4()` IDs). The conditional decrement fails -> `stock_out` branch -> `sns.publish(StockOut)` -> `record_processing_failed`. The InventoryConsumer IAM role has **no `sns:Publish`** (stack.py never calls `order_topic.grant_publish(inventory_fn)`; confirmed in the synthesized template) -> most likely AuthorizationError -> retry x3 -> DLQ.
7. **DLQ "0" checks were premature.** With VT 180 s and maxReceiveCount 3, a failing message needs ~9 min to reach a DLQ. Workflow A DLQ checks were taken at ~2 and ~5 min after the order. The LoadA dashboard already shows inventory-dlq = 1 at 01:28 UTC (before the load test), i.e., the Workflow A order did dead-letter.
8. **Lambda Errors = 0 while 17,450 messages failed.** Handlers catch every exception and return `batchItemFailures`, so the function never "errors". The `*-Errors` alarms are blind to record failures; only DLQ depth sees them - which is exactly why DLQ depth is "the primary instrument".
9. **Notification queue backlog ~7.14K visible during the load test** (LoadA) and oldest-message age ~3 min - the report does not discuss it. batch_size=1 + limited concurrency could not keep up with ~43 orders/s.
10. **Scenario B as executed did not test the intended bug:** the `_simulate_crash` check was placed *before* the decrement (deployed asset `97f7...`, after the idempotency check), and the order was sent through the API, whose `event_payload` (order_producer/handler.py:139-146) drops unknown fields - so the flag never reached the consumer. The `record_processing_failed` lines in Fig 5.2 are the prod-widget-1 / StockOut-publish failure. Instructor's version: `_simulate_crash_after_decrement`, after the decrement, only on `ApproximateReceiveCount == 1`, published directly to SNS; expected proof = stock drops by 2 for a qty-1 order (e.g., 90 -> 88).
11. **Dual-write problem in the producer:** DynamoDB put then SNS publish is not atomic. Fix = Transactional Outbox / DynamoDB Streams (CDC) -> SNS/EventBridge Pipes.
12. **Week 4 vs Week 5:** Week 4 AWS baseline median 3,197 ms / p99 6,976 ms (OrderService CPU 99.9%, sync HTTP chain) vs Week 5 median 77.5 ms / p99 179.5 ms - but Week 5 only measures *acceptance*; the work is deferred, failures become silent, and end-to-end completion time is not measured.

---

## 1. Topic overview and learning objectives

- **EDA definition (notebook):** decoupled applications communicate asynchronously by publishing, capturing, processing and reacting to events. Week 4 was decoupled in *space* (microservices) and partly in *time* (async calls) but still request-response; Week 5 lets services "announce when something happens and instantly move on".
- **Event:** a meaningful, *immutable* change in state / business occurrence (cart add, sensor spike, payment cleared).
- **Three roles:** Producer (doesn't know or care who consumes) -> Broker/Event Bus (Kafka, RabbitMQ, EventBridge, SNS) -> Consumers.
- **Learning objectives:**
  1. Fan-out with SNS -> SQS -> Lambda (why the queue sits in the middle).
  2. At-least-once delivery forces idempotency; *ordering* of the idempotency write is a design decision per consumer.
  3. DLQ-based failure handling; DLQ depth at threshold 0 as the primary alarm, because EDA fails **silently** (API still returns 201).
  4. Partial batch responses (`ReportBatchItemFailures`).
  5. Streaming sink (Kinesis) vs queue vs pub/sub.
  6. Mocking AWS locally with `moto` before deploying.
  7. Break phase: poison pill, mid-processing crash, consumer lag, ordering, DLQ expiry (+ surprise F).
- **Key instructor quote to paraphrase:** EDA is "the ultimate decoupler" but splits processing into longer-running decoupled transactions, creating lag between start and end of processing; lag reduces visibility and makes success/failure opaque - that's where the Break scenarios live.
- **Lab rhythm (README):** Architect (note 3 batch sizes and 3 guarantees) -> Build (deploy, seed, verify, baseline load test) -> Break (5 scenarios in RUNBOOK.md - RUNBOOK.md is NOT in the repo) -> Defend ("answer the 7 interview questions"; the report explicitly answers only Q1 and Q2).

---

## 2. Concepts taught in each notebook

### 2.1 `sd-observer.ipynb` (GoF Observer, Refactoring Guru material)
- Observer = Event-Subscriber = Listener: a subscription mechanism so many objects are notified about events on the object they observe. Analogy: customer vs store; newspaper subscription; zookeepers.
- Code: `Subject(ABC)` with `attach/detach/notify`; `ConcreteSubject` holds `_state` and `_observers`; `some_business_logic()` sets `_state = randrange(0,10)` then `notify()`; `Observer.update(subject)`; `ConcreteObserverA` reacts if `state < 3`, `ConcreteObserverB` if `state == 0 or state >= 2`.
- Executed output: state 8 -> only B; state 3 -> only B; after `detach(observer_a)`, state 1 -> nobody reacts.
- Relations: Chain of Responsibility (sequential chain), Command (unidirectional sender->receiver), Mediator (removes direct links via a mediator), Observer (dynamic subscribe/unsubscribe). Mediator vs Observer distinction: Mediator eliminates mutual dependencies; Observer sets up dynamic one-way connections. A Mediator is often implemented with Observer.
- **Gotchas to know:**
  - `_observers: List[Observer] = []` is a *class attribute* - shared by every `ConcreteSubject` instance (mutable-default-at-class-level bug).
  - GoF Observer is synchronous and in-process: `notify()` loops over observers; if one `update()` raises, later observers never get notified - no blast-radius containment. SNS+SQS fixes this: each subscriber has its own durable queue.
  - In GoF the *observer* filters (the `if` inside `update`); in AWS the *subject side* filters (SNS subscription filter policy) so non-matching events are never delivered.
  - GoF here uses a *pull* model (observer reads `subject._state`); SNS uses a *push* model (payload in the message).

### 2.2 `sd-command.ipynb` (GoF Command)
- Turns a request into a stand-alone object containing all info - enables passing as argument, delaying/queuing, remote execution, logging, undo.
- Text-editor/toolbar example; separation of concerns between GUI and business layers.
- Code: `Command.execute()`; `SimpleCommand(payload)`; `ComplexCommand(receiver, a, b)` delegates to `Receiver.do_something/do_something_else`; `Invoker` with `set_on_start/set_on_finish` and `do_something_important()`.
- Output: Invoker asks before -> `SimpleCommand ... (Say Hi!)` -> doing important work -> after -> ComplexCommand -> Receiver works on "Send email", "Save report".
- Applicability: parameterize objects with operations; queue/schedule/remote execution (commands are serializable); reversible operations (history stack + Memento; or inverse operations).
- Related: Command + Memento for undo; Command vs Strategy (Command = turn any op into object; Strategy = different ways of doing the same thing); Prototype for copying commands; Visitor as a powerful Command.
- **Mapping to Week 5:** each SQS message = serialized Command ("decrement this stock for this order"); queue = deferred-execution store; ESM poller = Invoker; consumer handler = Command executor / Receiver logic; DLQ = parked failed commands; DLQ redrive = re-execution; "undo" in distributed form = compensating transactions (Saga, Week 11).
- **Nuance a TA may push:** `OrderPlaced` is strictly an *event* (a past-tense fact, broadcast, producer doesn't know consumers), not a *command* (imperative, addressed to one receiver). The per-consumer queue gives it command-like semantics (one unit of work, executed once by whoever is free).

### 2.3 `sd-event-driven.ipynb` (Week-5 version, dated 6 Oct) - the main lecture
1. **Intro:** Uber (Kafka backbone, pricing/matching) and Netflix (billions of events; RENO uses SQS priority queues). Request-response vs EDA table: coupling (tight vs loose), timing (sync vs async), blast radius (high vs low - broker buffers), scalability.
2. **1.5 Context:** SNS fans out to 3 SQS queues; Inventory (idempotent decrement, batch 10), Notification (write-before-act, SES stub, batch 1), Analytics (Kinesis, duplicates tolerable, batch 25). "Observer pattern at infrastructure scale"; adding a consumer needs zero producer changes (like adding a Strategy). Failure mode is **silence**: 201, queue accepts, customer never gets email; DLQ depth at threshold 0 is the primary instrument.
3. **Five Break scenarios** A poison pill, B mid-processing crash (after decrement, before marking processed), C consumer lag, D ordering, E surprise.
4. **Kinesis:** fully managed real-time streaming; DynamoDB = ledger (permanent, random access by key, scales by storage/RCUs/WCUs) vs Kinesis = turnstile (transient 24 h-365 d, sequential, scales by shards; 1 shard = 1 MB/s in). DynamoDB Streams pairing. Family: Data Streams, Data Firehose (ETL into S3/Redshift/OpenSearch/Splunk), Managed Service for Apache Flink (Kinesis Data Analytics for SQL discontinued early 2026), Video Streams. Kinesis vs Kafka: managed vs self-managed.
5. **Lambda review:** FaaS, Firecracker microVMs, pay per ms, 15-min limit, cold starts, stateless.
6. **EIP / MOM:** Kinesis (stream/log, pull, replayable) vs SNS (pub/sub, push, ephemeral) vs SQS (point-to-point, pull, kept until deleted, up to 14 d). SNS = megaphone, SQS = mailboxes. Kinesis shard blocks on a failing record (strict order); SQS lets #5 go to DLQ while #6-8 proceed. Producer-Consumer is not GoF (OS bounded-buffer); EIP terms: Point-to-Point Channel, Competing Consumers, Publish-Subscribe Channel. SNS multiplies one event into N copies; SQS divides messages among workers. Rule of thumb: Kinesis for replay/chronology, SNS for broadcast, SQS for reliable worker pools.
7. **DLQ:** containment of poison messages, triggered after max retries, for analysis/replay.
8. **6.3 "What it's not": SNS -> Lambda direct.** SNS invokes Lambda asynchronously (one hop); Lambda async retries **2 times** by default, then on-failure destination if configured, else the event is **dropped forever**; no queryable buffer. Week 5 uses SNS -> SQS -> Lambda (two hops) so the message is durable, has a visibility timeout, has a receive count, and lands in a queryable DLQ.
9. **6.4 "What it is":** (1) SNS evaluates each subscription's filter policy against **MessageAttributes**; (2) SNS wraps payload in an envelope (`Type`, `MessageId`, `TopicArn`, `Message` as a string, `Timestamp`, signature, `MessageAttributes`) - hence `json.loads(json.loads(record["body"])["Message"])`; (3) message sits in SQS until the **Event Source Mapping** poller (AWS-managed, "Dr. Frankenstein") long-polls and `Invoke`s your function; three actors: ESM poller, Lambda placement service (cold start, `INIT_START`), your code; "poll-based" describes hop 1 only - hop 2 is always a push; (4) AnalyticsConsumer builds a list then ONE `put_records` (up to 500 records) - batching for throughput (Week 2 lesson); (5) Kinesis routes by hashing `PartitionKey` (1 shard here); (6) Kinesis record stays for retention, reading doesn't delete - a non-racing proof check.
10. **6.7 CDK env auto-discovery:** `account=try_get_context("account") or CDK_DEFAULT_ACCOUNT` (cdk/app.py:25-28); passing `account=None` gives environment-agnostic synth.
11. **7. Deploy:** no VPC/NAT/Aurora -> fast deploy (instructor < 3 min; student 104.45 s deploy, 184.12 s total, 65/65 resources). Check filter policies with `aws sns get-subscription-attributes` (two show `{"event_type":["OrderPlaced","OrderStatusUpdate"]}`, one `None`).
12. **8. Verifying:** Workflow A (real order through API; success = order row, stock decreased, sent-notification row, Kinesis record, both DLQs 0) and Workflow B (synthetic StockOut straight to SNS; success = DLQs 0 + AnalyticsConsumer log). `order_id` is generated server-side (`uuid4`), so the conditional put only guards against UUID collision, not client retries (unlike Week 11's idempotency key). Log-reading rules: watch live with `tail --follow`; `--since` is relative to now; use `describe-log-streams` + `get-log-events`; **single-quote** stream names (`$LATEST`); corroborate logs with data; check CLI region.
13. **Cross-talk bug (8.2):** originally all three queues subscribed with no filter AND `StockOut` publish had no `MessageAttributes` -> StockOut looped back into inventory queue (KeyError `items`, DLQ on every stock-out) and into notification queue (could claim the idempotency slot and skip the real email). Fix = filter policy + MessageAttributes on every publish (filters never look in the body by default).
14. **9. Fan-out value:** latency (one publish, return fast), zero-downtime extensibility (add a queue), blast-radius containment (queue buffers while consumer is down). **10. Massive-traffic patterns:** LB + horizontal scaling, caching (CDN/Redis), Competing Consumers (spike absorber); fan-out comes after ingestion.

### 2.4 `W5L2/sd-event-driven.ipynb` (8 Oct) - differences vs Week-5 version
- Many `<mark>` highlights; extra "Microservices approach" bullet (Week 4 timeouts contain blast radius, async helps further, but a **shared DB is the Achilles' heel -> connection-pool collapse**). Event-driven: "If the queues grow real fast, we add more workers."
- Firecracker note (KVM microVMs + Jailer, VM-level isolation with container-like speed).
- SQS producer-consumer called the "**asynchronous queuing pattern**".
- Note: Week 5 anticipates Week 6's fix of Week 4's shared database (database-per-role).
- **New 4.5 Amazon EventBridge:** serverless event bus; producers/event sources, buses (default + custom), rules & targets. SNS vs EventBridge table (SNS: pub/sub, attribute filtering, sub-second; EventBridge: full-JSON-body filtering, SaaS integrations, 20+ targets + API destinations, slightly higher latency). 4.6: EventBridge often replaces SNS at ingestion but best practice still keeps **an SQS queue in front of each consumer** as a buffer. Fan-out history: logic-gate fan-out (hardware), Teknekron Information Bus (late 1980s, trading floors), IBM MQSeries/JMS, Amazon SNS->SQS, Twitter timeline fan-out.
- **Homework (end):** "No Break scenarios yet, just a working system, document the workflow, add the evidence. First, go through the mock and document what you see. Then, document an Artillery load test on a Week 5 deployment on AWS."

### 2.5 `W5L3/sd-event-driven.ipynb` (13 Oct) - differences vs W5L2
- Adds "To note" after the architecture images: **Parallel vs sequential** (steps 1-3 sequential, client gets 201 at step 2 before any consumer runs; steps 4-6 parallel; "a DLQ stands in for the HTTP error code you'd get in a synchronous design"); **Filtering** (step 7 = the StockOut loop that caused the cross-talk bug); **four DynamoDB tables** (orders, inventory + the two idempotency ledgers `week5-inventory-processed`, `week5-sent-notifications`), DLQs and alarms omitted from the image.
- Adds "Evolution of Enterprise Software Design": WebSphere/JBoss (heavy Java EE middleware, WAR/EAR, slow startup, vertical scaling, "GoF designs for efficiency") vs Spring Boot/Quarkus + containers + Kubernetes ("Cloud components simulated on laptop because that's where your design breaks"). Top-3 traffic patterns now: LB, caching, **Fan-Out**.
- Same homework cell.

### 2.6 `sd-week5-producer-demo.ipynb` (Week-5 = 8 Oct; W5L3 = 13 Oct) - local `moto` mock
- Philosophy: local code shape matters less than choosing the right cloud building blocks; "your design breaks on the Cloud, not your laptop".
- `moto` (pure-Python boto3 mock, no Docker) chosen over LocalStack/DynamoDB Local because it reproduces ConditionExpression guards and the float rejection. Env vars must be set **before importing** handlers (clients created at import time).
- Creates 4 tables + Kinesis stream; `load_handler()` uses `importlib.util.spec_from_file_location` with unique names to avoid the `sys.modules["handler"]` collision (four files named handler.py).
- SNS publish stubbed: `producer.sns_client.publish = capture_publish` and same on `inventory` (captures `Message`, `Subject`). Notification needs no stub (`FROM_EMAIL=stub@example.com`).
- Part 1: `validate_order({"user_id":"","items":[]})` -> "items must be a non-empty list", "user_id must be a non-empty string". Happy path with `total: 49.99` float -> 201; stored `total` is `Decimal('49.99')`. Bug repro: raw `put_item(total=49.99)` -> `TypeError: Float types are not supported. Use Decimal types instead.` Idempotency guard: force same UUID -> first 201, second **409** + log `duplicate_order_id`.
- **W5L3 change:** the plain monkeypatch `producer.uuid.uuid4 = lambda: ...` leaks process-wide (it's the shared global `uuid` module, also used by moto/boto3) -> replaced with `with patch.object(uuid, "uuid4", return_value=UUID(fixed_id))`; restore with `importlib.reload(uuid)` if needed. Lesson: "patch where the name is used", undo patches (with-block restores even on exception).
- Section 2/3 theory: SNS push vs SQS pull; SQS 256 KB payloads, multi-AZ storage, hides retrieved message (visibility timeout). High-scale SQS config: standard queues (FIFO only if ordering critical, lower throughput), **visibility timeout ~6x processing time**, long polling `ReceiveMessageWaitTimeSeconds=20`, DLQ after 3-5 receives, reserved concurrency to protect RDS, scale ECS on backlog-per-instance not CPU. Two-lane persistence (fast DynamoDB lane vs controlled RDS lane with ESM **Maximum Concurrency** ~15-20 + RDS Proxy); notes: hot partition ~1,000 writes/s, on-demand takes time to scale; "SQS doesn't limit the rate, it buffers - throttle comes from consumer concurrency". SNS message filtering with `DataType` attributes. Example Postgres consumer returning batchItemFailures.
- Part 2 (end-to-end in-process): `wrap_as_sqs_event()` builds `{"Records":[{"messageId", "body": json.dumps({"Message":..., "Subject":...})}]}`. W5L3 run: seed `prod-widget-22` stock 10, order 3 -> stock **7**; notification record written True; Kinesis had 2 records. "One order. Three independent outcomes, from one published event."
- Part 3 (break elements locally): 6.1 redelivery idempotency; 6.2 stock-out is a business event (batchItemFailures []); 6.3 StockOut-shaped message fed directly to InventoryConsumer -> KeyError `items` -> batchItemFailures non-empty (the filter is infrastructure, only exists on AWS); 6.4 partial batch: `good-1` + `bad-1` -> only `bad-1` returned. 6.5 only-on-AWS: concurrent scaling, queue/DLQ metrics, ordering, filter policy.
- **Flaws in the saved outputs you should be able to explain:**
  - 6.1 uses `prod-widget-33` which was never seeded -> `stock_out`, and the test compares **whole `get_item` responses** (including different `ResponseMetadata.RequestId`) -> `AssertionError: IDEMPOTENCY FAILED` is a false alarm; it never tested a decrement. Should compare `["Item"]["stock_count"]` of a seeded product.
  - 6.4 uses `prod-widget-44` (not seeded): `get_item` returns no `Item`, the log shows `stock_out` for good-1 -> "the good message's effect landed" is not shown by the data; it does prove the partial-batch semantics (only bad-1 reported).
  - In moto, SNS publish was stubbed, so the missing `sns:Publish` IAM permission could never surface locally (moto doesn't enforce IAM).
  - The local screenshots in the report (Figs 2.1-2.4) carry the same RequestIds / UUIDs / dates (8 and 13 Oct) as the instructor's saved outputs in `W5L3/sd-week5-producer-demo.ipynb` (e.g., RequestId `oO7ONOMNHAmx...`, order `11111111-...-116`, Dino's macOS paths). In the W5L3 file, cell 2 shows the path assertion failing on this machine. If asked "did you run the mock yourself?", be ready: re-run it locally before the viva so you can talk about your own run.

### 2.7 `sd-event-driven-break.ipynb` (13 Oct) - Break phase
- Consumer roles in detail; synopsis paragraph (good to memorize): producer validates, saves pending, publishes one OrderPlaced, 201 before downstream work; SNS fans out to 3 queues each with DLQ after 3 failures; each consumer's guarantee chosen by what a failure would cost; **failure shows up as a message in a DLQ, not an HTTP error**.
- Notes: stack.py comment says filter is "OrderPlaced only" but code allows `OrderPlaced` and `OrderStatusUpdate` (comment out of date; Scenario D uses OrderStatusUpdate). Analytics batching window (30 s) causes 20-24 s spikes on Oldest-message-age - batching, not lag. No reader of the Kinesis stream exists in the repo. Inventory never changes order status (stays `pending`), can't refund/cancel -> Week 11 Saga.
- **Scenario A (poison pill):** `order_id: null, user_id: 12345, items: "not-a-list", total: "NaN"`, tagged `OrderPlaced` so it passes the filter. Expect `get_item(Key={"order_id": None})` rejection -> batch item failure; VT 180 s x 3 receives -> **~9 min** to DLQ (moves on the 4th receive). Early signal: `ApproximateNumberOfMessagesNotVisible` = 1. Inspect DLQ with `receive-message --visibility-timeout 0` (DLQs have no ESM, so peeking is safe). Envelope layers: SQS (MessageId, ReceiptHandle, MD5OfBody, Body) -> SNS (Type Notification, MessageId, TopicArn, Timestamp, Signature, SigningCertURL, UnsubscribeURL, MessageAttributes) -> payload string. Conclusion: "we didn't really break anything; the design worked". Instructor didn't know analytics behavior - "check analytics-dlq too".
- **hotswap side note:** `cdk deploy --hotswap` calls `UpdateFunctionCode` directly, skips CloudFormation -> **drift**; not for production; prefer `--hotswap-fallback`; hotswap covers Lambda code, tags, description and env vars; NOT timeouts, memory, ESM settings, queue properties, IAM, alarms, new resources. Table: A/B/C/D code fixes hotswap OK; E (queue retention) needs full deploy.
- **Idempotency record:** `processed_table` rows `{order_id, processed_at}`; "idempotency" = property, table = mechanism (like mutex concept vs lock object).
- **Scenario B (mid-processing crash):** Question: idempotency written before or after decrement? Before (write-before-act) -> crash between = retry sees "processed", skips -> silent missed reservation. After (act-before-write) -> crash between = retry re-decrements -> double decrement. Instructor's "PBD": the commented random crash (handler.py:103-110) sits *before* the decrement - contradicts its own comment and can't show double decrement; random 50%. Fix: `_simulate_crash_after_decrement` placed right before the processed-table write, fires only when `ApproximateReceiveCount == 1`; publish directly to SNS with the flag; wait ~180-200 s; stock should drop by **2** for a qty-1 order (inventory text: "90 to 88"). Questions: act-before-write or write-before-act and why, price, what would you do, contrast with Notification. "To fix this design issue, we need to wait till Week 11."
- **Scenario C (consumer lag):** numeric `_artificial_delay_seconds` at the top of `_process_record` (before idempotency check); every burst message carries it; **batching multiplies delay**: batch 10 x delay must stay < 29 s timeout -> use **2 s** (10 x 2 = 20 s). Burst script: 50 SNS publishes in background (`&` + `wait`), distinct order_ids `scenario-c-i`, real seeded product with >= 50 stock (else stock-out noise). Expected: Duration p99 ~20.5 s, Oldest-message-age spikes ~37 s, invocations toward 50; **visible queue depth did NOT light up - explain why** (homework). Bash note: variables must be `export`ed for child scripts.
- **Scenario D (ordering):** `ordering_test()` sends 6 `OrderStatusUpdate` (docstring says 10) for one order_id, 0.1 s apart; all share order_id so the idempotency guard would hide order -> log `ordering_test_received` *before* the idempotency check; make product_id a parameter (default `test-product` causes StockOut noise); grep sequence values; non-deterministic - run 2-3 times.
- **Scenario E (DLQ expiry):** override analytics DLQ retention to 60 s (SQS min; max 14 d) via `dlq_retention` param in `make_queue`; full deploy; poison pill; ~9 min; DLQ = 1; wait 70 s; DLQ = 0 - gone silently. "The system had proof of a real business problem and quietly threw the proof away." Fix: alarm on DLQ `ApproximateAgeOfOldestMessage` well below retention (e.g., 10 of 14 days). Current dashboard lacks it. (Notebook wrongly says DLQ retention defaults to 4 days in make_queue - 4 days is the *main queue* retention; DLQs are 14 days.)
- **Scenario F:** "A surprise".
- **Conclusion Q:** "Does SNS exist only so spikes don't hit servers? Doesn't the spike land in SQS anyway?" -> No and yes. SNS = fan-out + decoupling + routing, no waiting room; without SNS the producer would call each queue (3 calls, must know every consumer). Spike absorbers: API GW (429 throttling), producer Lambda (scales to concurrency quota), SNS (copies, no buffer), **SQS (the buffer)**, consumers (drain at own pace). Instructor's baseline: 1,520 orders at ~100/s, queue depths ~0. Caveat: SQS does nothing for the front door.

### 2.8 `sd-microservices-async-hint.ipynb` (Week 4 follow-up: "Asynchronous APIs postpone but do not fix connection pool collapse")
- TAs suggested replacing sync `httpx.post()` in `OrderService.create_order()` with `async with httpx.AsyncClient(): await client.post(...)` for Shipping and Payment. `health()` doesn't need to change (2% of traffic).
- `time.sleep()` in ShippingService (3,000 ms) and PaymentService (50 ms) is **intentional failure injection**, not a bug.
- Params: `PAYMENT_STUB_FAIL_RATE=0`, `SHIPPING_LATENCY_MS=3000`, `SHIPPING_TIMEOUT_S=10.0`, DB pool 20 + overflow 5; containment test at 20 arrivals/s (70% browse, 10% single product, 18% orders, 2% health). Math: 20 x 18% = 3.6 orders/s x 3 s = ~11 concurrent connections < pool 20.
- Two hypotheses: event-loop blocking (async fix works: products ~20 ms, orders ~3 s, ~0 ERR_SOCKET_TIMEOUT vs 40,000+ before) vs connection-pool exhaustion (still collapses).
- **Caveat Emptor:** third-party SDKs (Stripe, FedEx) are often synchronous. "Use async where you control both sides. Accept synchronous where you don't." For blocking SDKs use `loop.run_in_executor(None, fn, args)`. `time.sleep` in ShippingService is a more accurate simulation of a sync third-party SDK; correct fix there is `run_in_executor`, not `asyncio.sleep`.
- Link to Week 5: async calls only postpone the problem (the caller still holds a request + DB connection while waiting); EDA removes the wait from the request path entirely (return 201, do the work later from a queue).

---

## 3. Architecture of the lab

```
Client --POST /orders--> API Gateway REST "week5-orders-api", stage prod
                          throttling rate 500 rps, burst 1000, logging INFO, metrics on
                          GET /health = MockIntegration (no Lambda), returns {"status":"ok"}
                                |
                                v  (Lambda proxy integration, 29 s timeout)
             Lambda week5-order-producer (py3.12, 256 MB, 29 s)
               1 validate_order()  -> 400 on bad JSON / schema
               2 put_item week5-orders, ConditionExpression attribute_not_exists(order_id) -> 409 on dup
               3 sns.publish(OrderPlaced, MessageAttributes event_type=OrderPlaced)
                    on ClientError: update status=publish_failed, return 500
               4 return 201 {"order_id", "status":"pending", "message":"...asynchronous."}
                                |
                                v
             SNS topic week5-order-events (standard)
         filter {"event_type":["OrderPlaced","OrderStatusUpdate"]}    no filter
                 |                        |                              |
                 v                        v                              v
     SQS week5-inventory       SQS week5-notification         SQS week5-analytics
     VT 180 s, retention 4 d   VT 180 s, retention 4 d        VT 180 s, retention 4 d
     redrive maxReceive 3      redrive maxReceive 3           redrive maxReceive 3
      -> week5-inventory-dlq    -> week5-notification-dlq      -> week5-analytics-dlq
         (retention 14 d)          (14 d)                         (14 d)
                 |                        |                              |
       ESM batch 10, RBIF       ESM batch 1, RBIF              ESM batch 25, window 30 s, RBIF
                 v                        v                              v
     week5-inventory-consumer  week5-notification-consumer    week5-analytics-consumer
     256 MB, 29 s              128 MB, 29 s, FROM_EMAIL stub  128 MB, 29 s
       get processed row         get sent row                   build records -> ONE put_records
       conditional decrement     conditional put (claim)        PartitionKey user_id (or order_id)
       stock_out -> publish      then SES send / stub log       per-record failure -> RBIF
       StockOut (attr StockOut)
       put processed row (TTL 7d)
                 v                        v                              v
     DynamoDB week5-inventory  DynamoDB week5-sent-notifications  Kinesis week5-analytics
     + week5-inventory-processed  (TTL attr "ttl", 7 d)          1 shard, 24 h, RemovalPolicy DESTROY
       (TTL "ttl")

StockOut (from inventory) -> SNS -> ONLY analytics queue (filtered out of the other two)

CloudWatch: AlertTopic (SNS, NO subscribers), DLQ-depth alarms (Inventory >0, Notification >0,
Analytics >10; 1-min Maximum, 1 eval period), queue age alarms (300 s, 300 s, 600 s; 3 periods),
Lambda error alarms (Sum > 5 per 5 min, 2 periods; description says ">1%"),
Dashboard "Info7375-Week5-EventDriven": queue depths (visible), DLQ depths, invocations, errors,
duration p99, oldest message age, API GW count, API GW p99 IntegrationLatency, Kinesis PutRecords.Records
```

**Config values (cdk/stack.py):**
| Item | Value | Line |
|---|---|---|
| Tables | `week5-orders` (pk order_id), `week5-inventory` (pk product_id), `week5-sent-notifications` (pk order_id, TTL `ttl`), `week5-inventory-processed` (pk order_id, TTL `ttl`); all PAY_PER_REQUEST, RemovalPolicy DESTROY | 49-93 |
| Kinesis | `week5-analytics`, 1 shard (1 MB/s / 1,000 rec/s write), 24 h, DESTROY (CDK default is RETAIN which would collide on redeploy) | 96-108 |
| SNS | `week5-order-events` | 111-115 |
| `make_queue(name, visibility_timeout_s=180, max_receive_count=3, retention_days=4)` | DLQ retention 14 d; main queue retention 4 d | 118-137 |
| Queues | all `make_queue(..., 180, 3)`; comment "VT = 6 x Lambda timeout (29 s)" (6 x 29 = 174, rounded to 180) | 139-142 |
| Filter | `sns.SubscriptionFilter.string_filter(allowlist=["OrderPlaced","OrderStatusUpdate"])` on inventory + notification; analytics unfiltered | 163-175 |
| common_env | ORDERS_TABLE, INVENTORY_TABLE, SENT_NOTIFICATIONS_TABLE, INVENTORY_PROCESSED_TABLE, ANALYTICS_STREAM, ORDER_TOPIC_ARN, AWS_REGION_NAME, LOG_LEVEL | 178-187 |
| Producer | py3.12, 29 s, 256 MB; `orders_table.grant_write_data`, `order_topic.grant_publish` | 194-206 |
| Inventory | 29 s, 256 MB; `SqsEventSource(batch_size=10, report_batch_item_failures=True)`; grants R/W on inventory + processed tables; **no SNS publish grant** | 209-230 |
| Notification | 29 s, **128 MB**, `FROM_EMAIL=stub@example.com`; batch 1, RBIF; R/W sent table; `ses:SendEmail/SendRawEmail` on `*` | 233-261 |
| Analytics | 29 s, 128 MB; batch 25, `max_batching_window=30 s` (required by CDK when batch > 10), RBIF; `analytics_stream.grant_write` | 264-293 |
| API GW | `RestApi week5-orders-api`, stage prod, throttle 500/1000, data trace off | 296-318 |
| Health | MockIntegration | 321-332 |
| Alarms | dlq_alarm, queue_age_alarm, error alarms | 334-403 |
| Dashboard | 9 widgets | 406-505 |
| Outputs | ApiEndpoint, tables, OrderTopicArn, InventoryQueueUrl, InventoryDlqUrl, NotificationDlqUrl, AnalyticsStreamName, DashboardUrl (no Notification/Analytics queue URL, no Analytics DLQ URL) | 508-538 |

**Synthesized template facts (cdk.out):** ESMs: inventory BatchSize 10 / no window, notification 1, analytics 25 / MaximumBatchingWindowInSeconds 30; all `FunctionResponseTypes: ["ReportBatchItemFailures"]`. Subscriptions: inventory and notification FilterPolicy `{"event_type":["OrderPlaced","OrderStatusUpdate"]}`; `RawMessageDelivery` not set (so the SNS envelope is present). Queue policies auto-added by CDK for SNS -> SQS SendMessage; **no SNS TopicPolicy**. IAM: InventoryConsumer role = SQS consume + DynamoDB R/W only.

**IAM summary:** least privilege via CDK `grant_*` helpers. Producer: DynamoDB write + `sns:Publish`. Consumers: SQS Receive/Delete/ChangeMessageVisibility/GetQueueAttributes (added by `add_event_source`) + their sinks. Gap: inventory lacks `sns:Publish` for StockOut. SES permission is `Resource: *`.

**Cost (README):** idle ~$0.37/day, Kinesis shard ~$0.36/day (only thing billing idle) - `cdk destroy` after every session.

**cdk/app.py:** stack id `Week5EventDrivenStack`; env account from `-c account=` context or `CDK_DEFAULT_ACCOUNT`, region default `us-east-1`; hardcoded account commented out.

---

## 4. Code walkthrough

### 4.1 `lambdas/order_producer/handler.py`
- Module-level clients/tables (reuse across warm invocations; also why env vars must exist before import in moto).
- `_to_dynamodb_safe(obj)` (43-67): recursive float -> `Decimal(str(obj))` for lists/dicts. `str()` avoids binary float artifacts (`Decimal(49.99)` would be 49.9899999...). Only used for the DynamoDB write; the SNS JSON keeps the client's types because `json.dumps` can't serialize Decimal.
- `validate_order(body)` (70-91): required `{"user_id","items"}` (early return if missing); items non-empty list; each item has `product_id`, `quantity` positive int; `user_id` non-empty string. Prevents poison pills *from the API path only*.
- `lambda_handler` (94-183): parse body (400 on bad JSON); validate (400 with details); build order with server-side `uuid4`, status `pending`, `total` default 0; conditional put (125-136): `ConditionalCheckFailedException` -> 409, other errors -> 500; publish OrderPlaced with `Subject` and `MessageAttributes.event_type` (139-158); on publish ClientError (159-173) -> log `sns_publish_failed`, set `status = publish_failed`, return 500 "Order saved but event publish failed"; else log `order_produced` with duration and return 201.
- **Weaknesses/gotchas:**
  - **Dual write:** DB then SNS isn't atomic. If the Lambda times out/crashes between, the order stays `pending` forever with no event (the `publish_failed` marker only runs on a caught ClientError). If the `update_item` itself fails, the handler raises -> API GW 502. Fix: Transactional Outbox (write order + outbox row in one DynamoDB transaction, relay publishes) or DynamoDB Streams -> Lambda/EventBridge Pipes -> SNS (CDC); then the API only writes DynamoDB.
  - Producer idempotency is only against UUID collisions; a client retry after a timeout creates a second order. Real fix: client `Idempotency-Key` header used as (or mapped to) the conditional key.
  - `event_payload` (139-146) forwards only `event_type, order_id, user_id, items, total, occurred_at` - any test flag in the request body (e.g., `_simulate_crash`, `_artificial_delay_seconds`) is dropped. Break flags must be published directly to SNS.
  - Validation gaps: `item.keys()` assumes a dict (a string item -> AttributeError -> unhandled -> 502); `True` passes `isinstance(x, int)`; no max quantity; `total` unvalidated (Artillery sends it as a string `"68.99"`); product existence not checked (why `prod-widget-1` sailed through).
  - Logging uses `extra=` - the default Lambda Python log format prints only the message text, so CloudWatch shows `order_produced` without order_id/duration (visible in all screenshots). Use Lambda JSON log format or Powertools Logger.

### 4.2 `lambdas/inventory_consumer/handler.py` (current file = asset `fa4a...`, deployed 22:18 for Scenario D)
- `lambda_handler` (44-61): loops records, `_process_record` in try/except Exception, appends `{"itemIdentifier": messageId}` on failure, returns `{"batchItemFailures": [...]}`.
- `_process_record` (64-187): unwrap SQS body -> SNS `Message` (66-67); `order_id = message["order_id"]`, `items = message["items"]` (KeyError for StockOut - the cross-talk crash); **Scenario C** delay `int(message.get("_artificial_delay_seconds", 0))` + `time.sleep` (75-77); **Scenario D** log `ordering_test_received` if `"sequence" in message` (82-86), before idempotency check; idempotency check `processed_table.get_item` -> `idempotency_hit` and return (91-101), ClientError -> raise; commented random crash block (103-110); decrement loop (113-144) per item: `update_item SET stock_count = stock_count - :qty, updated_at = :ts` with `ConditionExpression="stock_count >= :qty"` (atomic check-and-decrement, no negative stock); `ConditionalCheckFailedException` -> log `stock_out`, append, **don't raise** (business event); other errors -> raise; if stock_outs -> `sns.publish(StockOut, MessageAttributes event_type=StockOut)` (147-172); then **write processed row AFTER** (177-182, TTL 7 days); log `inventory_processed`.
- **Asset history (cdk/cdk.out):** `302f...` (original, 11:58) -> `97f7...` (22:04, Scenario B: `if message.get("_simulate_crash"): raise RuntimeError` inserted right after the idempotency check, i.e., BEFORE the decrement) -> `51cf...` (22:13, Scenario C delay, crash removed) -> `fa4a...` (22:18, C + D) = current file.
- **Gotchas:**
  - Non-existent product -> condition on a missing item fails -> treated as `stock_out` (can't distinguish "unknown product" from "out of stock").
  - Missing `sns:Publish` -> the StockOut publish raises -> record fails -> retried with **no idempotency record written** -> for a multi-item order the in-stock items are decremented again on each retry (up to 3x) -> overselling. Fix: `order_topic.grant_publish(inventory_fn)`; also wrap the publish so a notification failure can't re-run the decrement (or write the processed row before publishing; or use an outbox).
  - Check-then-act idempotency isn't atomic: two concurrent deliveries of the same message (standard SQS can deliver duplicates concurrently) can both pass `get_item` and both decrement. Notification uses a conditional put to close this; inventory uses a plain `put_item`. Strong fix: one `TransactWriteItems` containing (a) `Put` into processed table with `attribute_not_exists(order_id)` and (b) the conditional decrement(s) - all-or-nothing, which also fixes Scenario B's crash window and multi-item partial decrements.
  - Multi-item orders aren't atomic across items (partial reservation, no compensation; order status never updated) -> Saga.
  - Scenario C delay per message x batch 10 vs 29 s timeout. A timeout fails the **whole** batch (no partial response is returned), all 10 get retried.
  - Lambda "Errors" metric stays 0 for record failures (handled + RBIF).

### 4.3 `lambdas/notification_consumer/handler.py`
- Docstring explains batch_size=1 (duplicate confirmations are the worst UX after a wrong charge) and write-before-act.
- `_process_record` (69-163): unwrap; `order_id = message["order_id"]`, tolerant `.get()` for user_id/items/total; idempotency check `sent_table.get_item` -> `notification_already_sent` (79-89); **write record BEFORE sending** with `ConditionExpression="attribute_not_exists(order_id)"` (96-113) -> `notification_race_condition_prevented` on conflict (closes the concurrent-duplicate race); `total_display` tolerates string totals (Artillery sends `"347.99"` strings) (124-127); stub mode logs `email_stub_sent` (136-140); real mode `ses.send_email` to `{user_id}@example.com`; on SES ClientError logs `ses_send_failed` and raises - but the record already exists so the retry will skip: **one SES failure = permanent miss** (comment suggests deleting the record on SES failure in production).
- Gotchas: "at-most-once to the user" relies on the record; a crash after write and before send = silent miss. Better: status field (`claimed` -> `sent`) plus a reconciliation job, or SES idempotency via a deterministic message key; delete/expire the claim on send failure. The `.get()` tolerance is exactly why a StockOut (same order_id) could have claimed the slot before the real OrderPlaced -> real email skipped (cross-talk bug part 2). Poison pill: `get_item(Key={"order_id": None})` raises -> retry -> DLQ.

### 4.4 `lambdas/analytics_consumer/handler.py`
- `lambda_handler` (44-115): build analytics record per message (`event_type` default OrderPlaced, `order_id` required, `user_id` default unknown, `items_count`, `total`, `occurred_at`, `ingested_at`); `PartitionKey = message.get("user_id", message["order_id"])` (StockOut has no user_id -> order_id); parse failures (`KeyError`, `JSONDecodeError`) -> batch item failure; ONE `put_records` (max 500 records/call); `FailedRecordCount` -> map index -> messageId -> RBIF; full ClientError -> fail all.
- No idempotency - duplicates inflate counts slightly; acceptable because aggregated.
- **Gotchas:**
  - Only `KeyError/JSONDecodeError` are caught per record. Scenario A's poison pill has `user_id: 12345` (an int) -> `PartitionKey` int -> botocore `ParamValidationError` (not a ClientError) is raised by `put_records` -> unhandled -> the whole invocation fails -> **the entire batch (up to 25, including good messages) is retried** and after 3 receives all of them dead-letter. One poison pill can drag 24 neighbors into the DLQ (HYPOTHESIS from code; not observed - analytics DLQ URL was never exported, `check_dlqs` printed "URL not set").
  - `items_count = len("not-a-list") = 10` for the poison pill if it got through - garbage in analytics.
  - Batching window 30 s adds latency (Oldest-age spikes ~20-24 s per instructor), and VT 180 s is below AWS guidance of `6 x timeout + batching window` = 204 s for this queue.

### 4.5 `scripts/break_scenarios.py`
- Env: `ORDER_TOPIC_ARN`, `INVENTORY_DLQ_URL`, `NOTIFICATION_DLQ_URL`, `ANALYTICS_DLQ_URL`, `API_ENDPOINT`, `INVENTORY_TABLE`.
- `poison_pill()` (34-74): publishes malformed payload with attribute `OrderPlaced` (required, otherwise the allowlist filter silently drops it). Prints "All 3 DLQ depths will climb to 1 after ~9 min".
- `send_orders(n)` (78-129): POSTs n valid orders via API with **real** product IDs from `_get_product_ids` (scan `stock_count > 5`, Limit 3 - note Scan Limit applies before the filter), 10 threads, counts 201s.
- `check_dlqs()` (133-153): visible + in-flight per DLQ; "ACTION REQUIRED" if visible > 0.
- `inspect_dlq(q)` (157-203): `receive_message(VisibilityTimeout=0)` peek; prints ApproximateReceiveCount, Sent, First received, Age, SNS Subject, payload.
- `drain_dlq(q)` (207-226): only prints instructions for console "Start DLQ redrive".
- `ordering_test()` (230-272): 6 statuses (created, payment_confirmed, warehouse_picked, shipped, out_for_delivery, delivered), `sequence` 0-5, same order_id, `items: test-product` (non-existent -> stock_out noise), attribute `OrderStatusUpdate`, 0.1 s sleep; docstring says 10. Suggested Logs Insights filter `{ $.order_id = ... }` only works on JSON logs.

### 4.6 `scripts/seed_inventory.py`
- 10 named products + 40 random (`Product 000-039`, random category/price, stock 5-300) = 50; `product_id = str(uuid.uuid4())`; `price` stored as a **string**; `stock_count` int; `batch_writer()`; prints 5 sample IDs from a scan. **IDs are random UUIDs - there is no `prod-widget-1`.** Reseeding adds 50 new products (doesn't clear old ones).

### 4.7 `load-test/load-test.yml`
- Target `https://v8rm1w2kil.execute-api.us-east-1.amazonaws.com/prod`; phases: Baseline 60 s @ 5/s; Ramp 120 s 5 -> 50; Peak 300 s @ 50; Cool down 60 s 50 -> 5 (total 540 s; expected arrivals 300 + 3,300 + 15,000 + 1,650 = **20,250** - matches exactly).
- `ensure: p99: 500, maxErrorRate: 1`.
- Scenarios: "Place order" weight 95 (`user_id loadtest-user-{{ $randomNumber(1,500) }}`, item `prod-widget-1` qty 1, `total: "{{ $randomNumber(10,500) }}.99"` -> string), expect 201; "Health" weight 5, expect 200.
- **Gotchas:** `PRODUCT_ID_HERE` was never replaced with a seeded UUID; `expect` requires the `artillery-plugin-expect` plugin (`config.plugins.expect: {}`), not configured -> expectations ignored; comment "50/s ~ 500 orders/min" is wrong (3,000/min).

### 4.8 `cdk/app.py`, `cdk.json`, `requirements.txt` - see section 3.

---

## 5. Homework / assignment questions and the student's answers

| # | Question (source) | Student's answer (PDF) | Assessment / what to add |
|---|---|---|---|
| H1 | "First and foremost, as usual for every Week, what GoF patterns appear at infrastructure scale in Week 5?" (sd-event-driven 8.1) | **Not answered explicitly.** | Observer (SNS Subject, subscriptions Observers, publish = notify; filter policy = observer interest at subject side); Command (SQS messages = queued commands, ESM = invoker, DLQ/redrive = parked/replayed commands); Strategy-like per-consumer delivery guarantee; Mediator-like broker; plus EIP patterns (pub-sub channel, point-to-point, competing consumers, dead letter channel, message filter, envelope wrapper, idempotent receiver, fan-out). Also `make_queue()`/`dlq_alarm()` are factory helpers. |
| H2 | Workflow A: "What does this prove about your end-to-end workflow?" + must-haves: POST status + order_id, ORDERS get-item (`{"N":"49.99"}`), INVENTORY stock math, SENT_NOTIFICATIONS presence, notification log line, both DLQ checks, wait time, verbatim empty/error output. "Order within available stock." | Order `0d947c02-b180-4262-8398-afe06697ed1c`, status pending; inventory + notification logs (`email_stub_sent`); DLQs 0 "at the time of the check"; analysis: async decoupling, 201 after DB write + publish, each consumer independent. | No get-item evidence for orders/inventory/sent tables, no Kinesis read-back. Used `prod-widget-1` (not seeded) contrary to instruction -> inventory log shows `stock_out` then `record_processing_failed` (Fig 3.4) - i.e., the happy path actually failed in inventory and dead-lettered ~9 min later. Wait time: 10 s before logs. |
| H3 | Workflow B: "What would have happened here before the fix, and why was analytics_queue expected to receive this message while the other two weren't?" | Before the fix: StockOut fans into inventory queue -> KeyError 'items' -> 3 retries -> inventory DLQ; in notification it could claim the idempotency record first and the real confirmation gets dropped. Analytics unfiltered on purpose (warehouse/stream analytics need all domain events). | Correct. Add: filter reads MessageAttributes, not body; also the publish needed `MessageAttributes` (companion fix). Weak evidence: DLQ=0 a minute after publish can't distinguish "filtered" from "still retrying" (needs ~9 min); the analytics log shown (01:18:54Z) predates the StockOut publish (~01:22Z) and is most likely the Workflow A batch (order +~40 s = 30 s batching window + cold start). Better proof: SNS `NumberOfNotificationsFilteredOut` metric, inventory queue `NumberOfMessagesSent`, or Kinesis get-records for order_id `workflow-b-test`. |
| H4 | Workflow B Part C: read each dashboard panel. | Not covered separately. | Be ready to narrate. |
| H5 | Homework (W5L2/L3): document mock walkthrough + Artillery load test on AWS. | Section 2 (mock) + Section 4 (load test). | See the caveats in 2.6 and 6.3. |
| H6 | Scenario A: explain log content; inspect DLQ; check analytics DLQ. | Poison pill published, 5/5 valid orders succeeded, `check_dlqs` ACTION REQUIRED, inspect_dlq peek. Takeaway: no head-of-line blocking, maxReceiveCount 3 diverts. | The 17,450 messages in inventory-dlq were **load-test orders** (the peeked message is `loadtest-user-284`, `prod-widget-1`, total "68.99", ReceiveCount 4, sent 21:38:48, age 19.2 min). `check_dlqs` ran immediately, so the poison pill had not landed yet (needs ~9 min); notification-dlq 0; analytics DLQ URL not set. The "5 succeeded" proves the API path (front door) is unaffected - it does not by itself prove consumer-side non-blocking. |
| H7 | Scenario B: before/after? act-before-write or write-before-act, why, price, what would you do; contrast Notification. Expected stock drop of 2. | Correct conceptual answer (inventory writes after; notification writes before; duplicate email worse than dropped email). | Implementation tested a crash before the decrement, sent through the API (flag stripped); Fig 5.2 shows `stock_out` -> `record_processing_failed`, not `simulated_mid_processing_crash`; no stock before/after numbers. "What would you do?" not answered -> TransactWriteItems / conditional claim / Week 11 Saga. |
| H8 | Scenario C: "Queue depths (visible) didn't light up - explain why"; dashboard snapshot and explain all data. | 15 orders with `_artificial_delay_seconds: 5`; invocations spike to 14; visible depth flat; explanation: 1-minute metric, ESM long-polls and moves messages to in-flight; leading indicators = ApproximateAgeOfOldestMessage and Duration p99. | Explanation is right (Visible excludes NotVisible/in-flight; ESM receives almost immediately; per-minute Maximum sampling). Issues: instructor said delay <= 2 s (10 x 5 s = 50 s > 29 s timeout risk); duration/age panels not shown; if orders went through the API the delay field was stripped; the dashboard also shows inventory-dlq at 17.45K (should be mentioned). Contrast: in the load test the notification queue DID show 7.14K visible because it genuinely fell behind. |
| H9 | Scenario D: run ordering_test, compare sequence values, run 2-3 times. | 6 events sent; logs show `ordering_test_received` in separate invocations; takeaway: standard SQS no FIFO guarantee; FIFO + MessageGroupId or sequence numbers. | Logs don't show the sequence numbers (extra fields not rendered), so out-of-order was not actually demonstrated; each message also hit `stock_out` -> `record_processing_failed` (test-product) and would retry/dead-letter. Ran once. |
| H10 | Scenario E: DLQ expiry demo (60 s retention). | Analytical only: silent permanent deletion, false sense of health, alarm on DLQ ApproximateAgeOfOldestMessage below retention (7 of 14 days). | Not executed. Fine as analysis; note SQS default retention is 4 days (14 d is this stack's DLQ setting and the max). |
| H11 | Conclusion Q: SNS vs what absorbs a spike. | Q1 answer: SNS = decoupling + fan-out + attribute filtering, no buffer; spike absorbers API GW (429), producer Lambda scaling, SQS "true shock absorber ... up to 14 days". | Good. Correction: main queues here retain **4 days**. Also mention consumer concurrency is the actual throttle. |
| H12 | Why does the same OrderPlaced get handled three ways? (README) | Q2 answer: correctness requirements differ: inventory (overselling intolerable, conditional atomic updates, batch 10), notification (duplicate emails, batch 1, write-before-act), analytics (duplicates negligible, batch 25, Kinesis). | Good. |
| H13 | "Defend: answer the 7 interview questions" (README; RUNBOOK.md absent) | Only Q1/Q2 explicit. | Prepare the Q&A in section 7. |

---

## 6. Report summary - every key number, screenshot and claim

### 6.1 Metadata
Author Rutuja; Oct 20, 2026; stack `Week5EventDrivenStack`; us-east-1; account `189541947550` (visible in screenshots); API `https://v8rm1w2kil.execute-api.us-east-1.amazonaws.com/prod/`. PDF (19 pages, ReportLab-generated, 23:04) supersedes REPORT.md (22:54) - the PDF corrected several claims (adds 1,807 HTTP 500s, removes "201 in 184 ms", hedges DLQ checks "at the time of the check", regroups figure captions correctly).

### 6.2 Session timeline (EDT, from screenshots/logs)
- 21:12:45-21:13:04 deploy complete (65/65 resources, deployment 104.45 s, total 184.12 s) [AWSdeploy.png].
- ~21:16-21:17 seed 50 products [seedAWSA/B; sample IDs e.g., `ee93a831-...` Product 017].
- 21:18:14 Workflow A order `0d947c02-...` [WFA.png]; inventory invocation 01:18:15Z: INIT 516.78 ms, duration 294.05 ms, `stock_out` -> `record_processing_failed` [211929]; notification 01:18:15Z `email_stub_sent`, duration 340.58 ms, init 527.82 ms [212007]; analytics 01:18:54Z `analytics_batch_written`, 301.24 ms, init 382.72 ms [212249].
- 21:21 DLQ check 0/0 [212120]; ~21:22 StockOut publish (MessageId `eab0c499-...`), sleep 20, analytics log [212249]; 21:23 DLQ 0/0 [212331].
- 21:38:45-21:47:46 Artillery load test (9 min 3 s) [215122, LoadA/B].
- ~21:58-22:03 Scenario A [breakA.png].
- 22:04 Scenario B code (asset 97f7) hotswapped; 22:09:53 and 22:10:02 inventory logs `stock_out` -> `record_processing_failed`; API order `c6fe227f-...` [BreakB.png].
- 22:13 Scenario C code (asset 51cf); dashboard 02:02-02:14 UTC [BreakC.png].
- 22:18 Scenario D code (asset fa4a); 22:26:08 ordering test order `cdd7281c-...` [BreakCB.png, BreakD.png].
- 22:39 `cdk destroy --force` [223901].
- 22:48-22:51 local mock screenshots [224831, 224932, 225026, 225151].

### 6.3 Load test (results.json aggregate, FACT)
| Metric | Value |
|---|---|
| vusers created / completed / failed | 20,250 / 20,250 / 0 |
| Place order vusers / Health vusers | 19,256 / 994 |
| http 201 / 200 / 500 | 17,449 / 994 / **1,807** |
| Error share | 8.9% of all requests, 9.4% of order requests |
| Mean request rate | 38/s (peak ~50/s; ~500 per 10-s window) |
| Response time all | min 29, mean 79.9, median 77.5, p75 85.6, p90 98.5, p95 115.6, **p99 179.5**, p999 267.8, max 1,022 ms |
| 2xx only | mean 82.5, median 77.5, p95 117.9, p99 183.1 |
| 5xx only | mean **52.7**, median 48.9, p95 71.5, p99 125.2, max 253 (failures are *faster* than successes) |
| /orders endpoint | p99 183.1; /health p99 117.9 (mean 44.7) |
| session length | mean 140.1, p99 257.3 ms |
| Downloaded | 2,365,781 bytes |
| First 10 s | p99 982.6 / max 1,022 ms (cold starts) |
| 500 timeline | first 500s at 01:40:50Z (~125 s in, ~30 arrivals/s during ramp); ~5-14% per 10 s during peak; worst window 101/500 (20%) at 01:45:30Z |

Dashboard during load (LoadA/LoadB): API GW count ~3.01K/min; producer invocations ~2.6K/min; inventory and notification invocations ~1.3-1.9K/min; analytics small; Lambda errors **0** for all; **notification queue visible depth climbed to ~7.14K** by 01:46 (inventory small rise); inventory-dlq line = 1 (Workflow A message) throughout; Duration p99: inventory up to ~627 ms, analytics ~250-350 ms, producer/notification ~90 ms; Oldest message age: **inventory up to 7.6 min** (failing messages re-received every 180 s - age counts from original send), notification ~3 min (genuine backlog), analytics ~0; API GW p99 IntegrationLatency settles ~121.8 ms after an initial ~942 ms spike; Kinesis PutRecords.Records ~2.6K/min.

Report table claims: "Total 20,250 vs SLA 20,000+ exceeded", "Orders 17,449 healthy", "Health 994 100% available", "HTTP 500 1,807 (8.9%) needs investigation" (PDF only), "VU failed 0 met (<1%)", "mean 79.9 (<200)", "median 77.5 (<150)", "p95 115.6 (<300)", "p99 179.5 (<500) excellent". Fig 4.1 caption: invocations up to ~2.6K per interval; Fig 4.2: API GW p99 settling near ~120 ms. The SLA targets other than Artillery's `ensure` (p99 500, maxErrorRate 1) were chosen by the student.

**HYPOTHESIS for the 1,807 500s (say "I didn't verify, here's how I would"):** fast 500s (~49 ms median) that start at ~30/s and persist through peak point to Lambda **throttling** of the producer (API Gateway returns 5xx when the Lambda invoke is throttled) rather than handler-generated 500s (those would run the DynamoDB write first and be slower). Plausible cause: the account-level Lambda concurrency pool is shared by producer + 3 consumers; inventory was re-processing every message up to 3 times (StockOut publish failures) and notification needed one invocation per message, so consumers could eat the pool (new accounts may have a low concurrency quota). The notification backlog (~7.14K) fits the same story. Verify with: `aws lambda get-account-settings` (ConcurrentExecutions quota), CloudWatch `Throttles` and `ConcurrentExecutions`, API GW `5XXError`, producer logs for `dynamodb_write_failed`/`sns_publish_failed`, API GW execution logs (INFO logging is on). Fixes: reserved concurrency for the producer, ESM `maximum_concurrency` caps for consumers, quota increase, fix the inventory failure loop.

### 6.4 Break scenarios as reported vs as observed
- **A:** report: poison pill (null order_id, wrong types), 5/5 valid orders 201 immediately, DLQ after 3 retries, `inspect_dlq` examined payload. Observed: `inventory-dlq 17450 visible` twice, notification 0, analytics URL not set; peeked message is a load-test order (ReceiveCount 4, age 19.2 min). Poison pill MessageId `5878b7ed-...`.
- **B:** report: `_simulate_crash` added; hotswap; order with flag; log `record_processing_failed`; design analysis (inventory after, notification before). Observed: see section 0 item 10.
- **C:** report: delay at top of `_process_record`, hotswap, 15 orders with delay 5; dashboard invocations to 14, visible depth flat; explanation via 1-min aggregation and in-flight; leading indicators age + duration p99. Observed BreakC (02:02-02:14 UTC, 15-min custom range): queue depths 0, DLQ panel inventory ~17.45K flat, inventory invocations jump to 14 at ~02:14, errors ~0-1.
- **D:** report: 6 sequential updates, logs show concurrent handling in separate execution environments; takeaway FIFO + MessageGroupId or sequence numbers. Observed: two `ordering_test_received` lines from different RequestIds; first followed by `stock_out` -> `record_processing_failed`; no sequence values visible; INIT duration 429.75 ms, duration 315.35 ms.
- **E:** analysis only (14-day default claim, min 60 s, alarm at 7 of 14 days on DLQ ApproximateAgeOfOldestMessage).

### 6.5 Other report claims to double-check before you defend them
- "Visibility timeout of 180 s (roughly six times the 29 s Lambda timeout)" - 6 x 29 = 174; AWS guidance is at least 6 x function timeout **plus MaximumBatchingWindow** -> analytics needs >= 204 s.
- "SQS buffers spikes ... up to 14 days" - main queues here keep messages **4 days**; 14 d is the DLQ setting and the SQS max.
- "SNS has no storage buffer and cannot absorb traffic spikes" - mostly right for our purpose, but SNS does durably accept and retry deliveries to SQS for a long time and supports subscription DLQs; it just isn't a consumer-paced buffer.
- "Workflow A ... (~150 ms)" (REPORT.md) - the producer path was ~80 ms median in the load test; Invoke-RestMethod doesn't show status code or timing.
- "Batch size 10 balances throughput and lock contention" - DynamoDB has no locks; better: amortizes invocation overhead while keeping the per-batch time well under the 29 s timeout and limiting the blast radius of a timed-out batch.
- "Notification batch 1 minimizes duplicate risk" - batch 1 bounds the redo set to one email when an invocation fails/times out (with batch > 1, a timeout would resend everything already sent in that batch); the real dedupe is the conditional idempotency record.
- "Standard SQS out of order due to concurrent pollers and distributed storage partitions" - correct; also retries (a failed message comes back 180 s later) reorder messages.
- "Conclusion: sub-180 ms p99 ingress latency while isolating downstream failures" - the inventory failures did not reach the client, but the shared concurrency pool hypothesis means isolation was not complete; also end-to-end processing latency was minutes for notification.

### 6.6 Comparison with Week 4 (sync microservices)
| | Week 4 | Week 5 |
|---|---|---|
| Interaction | OrderService (FastAPI on Fargate) calls Payment and Shipping synchronously over an internal ALB (later async httpx) | Producer publishes one event; consumers react asynchronously |
| Data | Shared RDS/Aurora Postgres + connection pool (Achilles' heel) | Database-per-role: 4 DynamoDB tables + Kinesis; no VPC |
| Failure surfacing | HTTP errors to the client (500 when payment down, ~3.2 s; 504 fail-fast with 0.1 s timeout; slow orders ~3.4 s with 3 s shipping latency) | Client always gets 201; failure = message in DLQ (silent) |
| Baseline AWS load | 54,523 requests; median **3,197 ms**, p95 5,826, p99 **6,976 ms**; OrderService CPU 99.9% (0.5 vCPU); 0 ALB 5xx | 20,250 requests; median **77.5 ms**, p99 **179.5 ms**; 1,807 x 500 |
| Deploy | VPC/NAT/RDS/Fargate - many minutes | 104 s deploy (all managed, "config not compute") |
| Blast radius | Timeouts/circuit breakers needed; slow dependency holds connections | Queue per consumer buffers; consumer down does not affect checkout |
| Consistency | Request completes everything (strong-ish, synchronous) | Eventual: order stays `pending`, stock/email/analytics later |
| Caveat | Numbers are not apples-to-apples: Week 4 mixed read/write at 100 arrivals/s measured full work; Week 5 producer-only at 50/s measures only acceptance |

---

## 7. Likely TA viva questions with model answers

### A. Concepts
1. **What is an event-driven architecture and how is it different from Week 4?**
   Services communicate by publishing immutable events to a broker; producers don't know consumers and don't wait. Week 4 was request-response: OrderService called Payment/Shipping and waited, so a slow dependency held threads and DB connections and errors propagated to the client. In Week 5 the producer persists the order, publishes `OrderPlaced`, returns 201 in ~80 ms, and each consumer does its work later from its own queue.

2. **Event vs command vs message?**
   Event = past-tense fact (`OrderPlaced`), broadcast, zero-or-many consumers, producer doesn't care what happens. Command = imperative request to a specific receiver (`ReserveStock`), expects it to be done. Message = the transport envelope for either. Our SNS publishes an event; each SQS queue turns that copy into a unit of work for one consumer, which is why the instructor maps queue messages to the Command pattern.

3. **Pub/sub vs point-to-point (competing consumers)?**
   Pub/sub (SNS): one message -> every matching subscriber gets its own copy (multiplies). Point-to-point (SQS): each message is processed by exactly one of possibly many concurrent consumers (divides). Fan-out = SNS to N SQS queues: pub/sub across consumers, competing consumers within each consumer's Lambda concurrency.

4. **Why SNS + SQS instead of SNS -> Lambda directly?**
   SNS -> Lambda is an async invoke: 2 retries by default, then an on-failure destination if configured, else the event is dropped; there's no queryable backlog. With SQS in between, the message is durable (4 days here), has a visibility timeout and receive count, lands in a DLQ after 3 receives, can be inspected and redriven, consumers pull at their own pace (batching, concurrency caps), and queue depth / age give observability.

5. **Why SNS at all - why not have the producer send to three queues?**
   Decoupling and extensibility: producer publishes once and doesn't know consumers; adding a fourth consumer is a new subscription (Open/Closed). SNS also does routing via filter policies. Without it the producer makes 3 calls per order, must handle partial failures among them, and changes with every new consumer.

6. **What absorbs a traffic spike?**
   API Gateway throttles (500 rps / 1000 burst here, 429 above). Producer Lambda scales up to the concurrency quota. SNS copies immediately (no waiting room). SQS is the buffer between a fast producer and slower consumers. Consumers drain at their configured concurrency/batch size; the throttle is consumer concurrency (ESM maximum concurrency/reserved concurrency), not SQS itself. SQS does nothing for the front door.

7. **What is at-least-once delivery and why does it force idempotency?**
   SNS->SQS and SQS->Lambda may deliver a message more than once: a consumer can finish work but crash/time out before the delete, a visibility timeout can expire mid-processing, or standard SQS can occasionally deliver a duplicate. So every side effect must be safe to repeat: processing twice must equal processing once - implemented with the processed/sent tables keyed by order_id and conditional writes.

8. **Exactly-once - does SQS FIFO give it?**
   FIFO gives exactly-once *enqueue* (5-minute dedup window by MessageDeduplicationId) and ordered delivery per MessageGroupId, but processing can still repeat if the consumer fails after side effects. End-to-end "exactly-once effect" always needs idempotent consumers (or a transaction that couples the side effect with the dedupe record).

9. **Eventual consistency in this design?**
   The 201 means "accepted", not "done". Stock, the email and analytics converge later (seconds normally, minutes under backlog - notification oldest age reached ~3 min). Order status stays `pending` forever because no consumer updates it; a real system would publish `StockReserved`/`StockOut` and update the order (Saga).

10. **Choreography vs orchestration - which is this?**
    Choreography: no central coordinator; each consumer reacts to `OrderPlaced` independently and may emit events (StockOut). Orchestration: a coordinator (Step Functions / Saga orchestrator) calls steps and handles compensation. Choreography is loosely coupled and extensible but the end-to-end flow is implicit and harder to observe/compensate; orchestration is explicit but adds a central dependency. Week 11's Saga addresses compensation (refund/cancel on stock-out).

11. **What is the Transactional Outbox and why would we need it here?**
    The producer does a dual write (DynamoDB then SNS). A crash between them = order saved, no event (consumers never see it). Outbox: write the order and an outbox record atomically (same DynamoDB transaction or just the order row), then a relay (DynamoDB Streams -> Lambda / EventBridge Pipes) publishes the event at-least-once. The current code only handles the case where `publish` returns a ClientError (marks `publish_failed`, returns 500).

12. **Kinesis vs SQS vs SNS vs EventBridge?**
    Kinesis = ordered, replayable log per shard, multiple independent readers, reading doesn't delete (analytics sink). SQS = work queue, delete-on-success, DLQ, no ordering (standard). SNS = push fan-out with attribute (or body) filtering, low latency. EventBridge = event bus with rich content filtering on the JSON body, SaaS sources, many targets, schema registry, archive/replay, slightly higher latency. Best practice even with EventBridge: still an SQS queue per consumer as a buffer.

13. **Observer pattern mapping?**
    `order_topic` = ConcreteSubject; `add_subscription(SqsSubscription(queue))` = `attach()`; unsubscribe = `detach()`; `sns.publish()` = `notify()`; consumer `lambda_handler` = `update()`. Differences: SNS is distributed, asynchronous and durable via queues; GoF notify is a synchronous loop where one observer's exception stops the rest. Filtering moved from inside `update()` (GoF `if subject._state < 3`) to the subject side (filter policy).

14. **Command pattern mapping?**
    Each queued message is a serialized command holding all data needed ("decrement product X by 1 for order Y"); queuing/deferred execution is a canonical Command use case. ESM poller = Invoker; consumer = executes it against receivers (DynamoDB/SES/Kinesis); DLQ = parked failed commands; redrive = re-execute; undo = compensating action (Saga). Queue depth growing in Scenario C = backlog of unexecuted commands, none lost.

### B. Design decisions ("why X?")
15. **Why three batch sizes (10/1/25)?**
    Batch size trades throughput for blast radius of a failed/timeout invocation. Inventory 10: amortizes invocation cost while keeping per-batch time well inside 29 s. Notification 1: a failure/timeout can only re-attempt one email, and each email is isolated. Analytics 25: maximize the single `put_records` call (up to 500 allowed); duplicates are tolerable. For batch > 10 Lambda requires a batching window (30 s here) - CDK refuses to synth otherwise.

16. **Why does inventory write the idempotency record AFTER the decrement but notification BEFORE the send?**
    Each picks the failure it can live with. Inventory: if it recorded first and crashed, a retry would skip a real reservation (silent stock error); recording last means a crash can double-decrement (detectable, correctable). Notification: if it sent first and crashed, the retry sends a second email; recording first means a crash can lose an email (silent miss), judged less bad than a duplicate.

17. **What would you do to make inventory crash-safe without either failure?**
    Make the dedupe record and the decrement one atomic DynamoDB `TransactWriteItems`: `Put processed(order_id)` with `attribute_not_exists(order_id)` + `Update inventory` with `stock_count >= :qty` for each item. Either all commit or none; a retry finds the record and skips. It also fixes concurrent duplicates and multi-item partial decrements. Alternatively store per-message applied markers on the item (e.g., a set of applied order_ids) inside the same conditional update.

18. **Why is a stock-out not an exception?**
    Retrying won't create stock; raising would retry 3 times and dead-letter a normal business event, polluting the threshold-0 "something is broken" alarm. So it logs `stock_out`, publishes a `StockOut` event, records the order as processed and returns success.

19. **Why does the inventory/notification filter allow `OrderStatusUpdate` and why is analytics unfiltered?**
    Those two consumers only understand order-shaped payloads; `OrderStatusUpdate` is what the Scenario D ordering test publishes. Analytics is written with tolerant `.get()` and wants every domain event (StockOut is useful data). The stack comment saying "OrderPlaced only" is outdated.

20. **Why does the filter need MessageAttributes? Could SNS filter on the body?**
    By default a filter policy evaluates MessageAttributes only; a message lacking the attribute doesn't match an allowlist and is dropped (that's why poison_pill/ordering_test had to add it). SNS now also supports payload-based filtering (`FilterPolicyScope = MessageBody`, CDK `filter_policy_with_message_body`); EventBridge filters on the body natively.

21. **Why visibility timeout 180 s?**
    Must be >= function timeout so a message isn't redelivered while still being processed; AWS recommends ~6x the function timeout (6 x 29 = 174 -> 180), plus the batching window for analytics (should be >= 204 s). Too short -> duplicate concurrent processing; too long -> slow retries (each failed attempt waits 180 s; DLQ after ~9 min).

22. **Why maxReceiveCount 3?**
    Enough to ride out transient errors (throttling, brief outages) but bounded so poison messages leave the queue in ~9 min instead of looping until retention expires. Too low risks dead-lettering transient failures; too high delays detection and burns invocations.

23. **Why `report_batch_item_failures=True`?**
    Without it, any failure in a batch makes the whole batch return to the queue, re-processing (duplicating) the successful messages. With it, the handler returns `{"batchItemFailures":[{"itemIdentifier": messageId}]}` and only those are retried; successes are deleted. Caveat: an unhandled exception or a timeout still fails the whole batch.

24. **Why DynamoDB and not RDS here?**
    Serverless, no VPC/connection pool, on-demand scaling, single-digit-ms key lookups and atomic conditional updates - exactly the inventory/idempotency access pattern; avoids Week 4's connection-pool exhaustion when Lambda scales out. Caveats: hot keys (~1,000 WCU per partition), no joins, Decimal types.

25. **Why the `_to_dynamodb_safe` float fix and why `Decimal(str(x))`?**
    boto3's DynamoDB resource rejects Python floats ("Float types are not supported. Use Decimal types instead.") to avoid binary rounding; `str()` first keeps 49.99 exactly (Decimal(49.99) would carry float noise). Only applied to the DynamoDB write because `json.dumps` can't serialize Decimal and the SNS payload doesn't need it.

26. **Why `user_id` as the Kinesis partition key?**
    Same user's events go to the same shard in order, so per-user timelines are ordered; StockOut (no user_id) falls back to order_id. With 1 shard it doesn't matter yet; with more shards, a hot user could create a hot shard.

### C. "What happens if..."
27. **...the SNS publish fails after the DynamoDB write?**
    The handler catches ClientError, sets `status=publish_failed`, returns 500 with the order_id. Consumers never see the order. If the Lambda crashes instead, the order stays `pending` with no marker. A client retry creates a new order (new UUID). Fix: outbox/CDC, client idempotency key, a sweeper that republishes `pending`/`publish_failed` orders.

28. **...a poison pill is published directly to SNS?**
    Producer validation is bypassed. Tagged `OrderPlaced`, it reaches all three queues. Inventory/notification `get_item(Key={"order_id": None})` is rejected -> batch item failure -> retried at 180 s intervals -> moved to DLQ on the 4th receive (~9 min) -> DLQ alarm (threshold 0) fires. Other messages keep flowing (no head-of-line blocking in standard SQS). In analytics, the int `user_id` partition key would raise a ParamValidationError outside the per-record handling, failing the whole batch of up to 25 (my reading of the code; I didn't capture analytics DLQ).

29. **...the inventory consumer is down for an hour?**
    Messages accumulate in `week5-inventory` (retained 4 days); checkout, notification and analytics are unaffected; `ApproximateAgeOfOldestMessage` crosses 300 s and the age alarm fires after 3 periods; on recovery the ESM drains the backlog (at the cost of a burst of concurrency).

30. **...the same message is delivered twice concurrently to two inventory Lambdas?**
    Both can pass the `get_item` check before either writes the processed row -> double decrement (check-then-act race). Notification is protected by its conditional put. Fix: conditional claim or TransactWriteItems (Q17).

31. **...the delay is 5 s per message with batch size 10?**
    Up to 50 s per invocation > 29 s timeout -> the invocation times out, no partial response, the whole batch becomes visible again after 180 s, work already done in that batch may be repeated (idempotency matters), and repeated timeouts can dead-letter the batch. The instructor chose 2 s (20 s max).

32. **...a DLQ message sits for 14 days?**
    SQS deletes it silently at retention expiry; the depth alarm returns to OK - looks healthy, data lost. Alarm on DLQ `ApproximateAgeOfOldestMessage` well below retention, have a redrive runbook, keep DLQ retention longer than the source queue's (the original enqueue timestamp is kept when a message moves to a standard DLQ).

33. **...events must be processed in order (created -> ... -> delivered)?**
    Standard SQS is best-effort ordering; concurrency and retries reorder. Options: SNS FIFO topic -> SQS FIFO queue with `MessageGroupId = order_id` (ordered per order, parallel across orders, lower throughput, dedup window); or keep standard queues and make the consumer order-aware (sequence numbers/version per entity, reject or buffer stale updates, last-writer-wins on a version attribute).

34. **...API Gateway receives more than 500 rps?**
    Stage throttling returns 429 above 500 rps steady/1000 burst (also account-level limits). Those requests never reach Lambda/SQS - clients must retry with backoff. SQS only protects the consumer side.

35. **...Kinesis rejects some records (ProvisionedThroughputExceeded)?**
    `FailedRecordCount > 0`; the handler maps failed record indices back to SQS messageIds and returns only those as batchItemFailures; successful records aren't rewritten. Whole-call ClientError -> all messages retried (duplicates in analytics are tolerated). 1 shard = 1 MB/s or 1,000 records/s writes.

36. **...SES fails in real (non-stub) mode?**
    The handler raises, SQS retries, but the sent record already exists -> the retry logs `notification_already_sent` and skips: one SES failure = permanent miss. Fix: delete the claim (or mark `failed`) on send failure, or use a `claimed`/`sent` status with a reconciliation job.

### D. AWS specifics
37. **How does Lambda get messages from SQS?**
    The Event Source Mapping (AWS-managed poller) long-polls the queue, receives up to batch size (waiting up to the batching window), invokes the function synchronously with `event["Records"]`, deletes successes (or all on success), and leaves failures to reappear after the visibility timeout. It scales pollers with backlog (you can cap with `maximum_concurrency`). Your code never calls ReceiveMessage.

38. **What's in `record["body"]` and why the double `json.loads`?**
    SQS record body = SNS notification envelope JSON (`Type`, `MessageId`, `TopicArn`, `Subject`, `Message`, `Timestamp`, `SignatureVersion`, `Signature`, `SigningCertURL`, `UnsubscribeURL`, `MessageAttributes`); the payload is a string in `Message`. Raw message delivery is off, so: `json.loads(json.loads(record["body"])["Message"])`.

39. **Which metric shows consumer lag, and why didn't visible depth move in Scenario C?**
    `ApproximateAgeOfOldestMessage` (and Duration p99, NotVisible count). The ESM receives messages almost immediately, turning them into in-flight (`ApproximateNumberOfMessagesNotVisible`), so `...Visible` stays ~0 unless arrivals outpace the pollers; plus 1-minute Maximum sampling hides short spikes. In the load test the notification queue did show 7.14K visible - that's genuine under-provisioned consumption.

40. **Why did the Lambda Errors panel stay at 0 while 17,450 messages failed?**
    The handlers catch exceptions per record and return batchItemFailures, so invocations succeed from Lambda's perspective. Record-level failures show up as retries, rising message age and DLQ depth - hence DLQ depth is the primary alarm. The error alarms (`Sum > 5 / 5 min`, description ">1%") would only catch crashes/timeouts.

41. **Who gets paged when a DLQ alarm fires?**
    Nobody, as written: alarms publish to `AlertTopic` which has no subscriptions. Production: subscribe email/PagerDuty/Chatbot.

42. **What does `cdk deploy --hotswap` do, and the risk?**
    Updates Lambda code (and env vars/description) directly via API, skipping CloudFormation -> fast but causes drift; not for production; can't change queue properties, ESM settings, IAM, timeouts. Use `--hotswap-fallback` or a normal deploy to resync.

43. **Why is the Kinesis stream `RemovalPolicy.DESTROY`?**
    CDK defaults streams to RETAIN; with a hardcoded `stream_name`, a retained stream would collide with the next deploy. DESTROY suits a lab. Also Kinesis is the only resource billing while idle (~$0.36/day).

44. **What IAM did CDK generate, and what's missing?**
    Grant helpers: producer `PutItem/UpdateItem/...` + `sns:Publish`; consumers SQS consume permissions + their table/stream grants; notification SES on `*`; CDK added SQS queue policies for SNS. Missing: `sns:Publish` for InventoryConsumer, which its StockOut publish needs (`order_topic.grant_publish(inventory_fn)`).

### E. Code-specific and report-number gotchas
45. **Your load test says 50 arrivals/s is ~500 orders/min. Correct?**
    No - that came from the YAML comment and is wrong: 50/s x 60 = 3,000 requests/min, ~2,850 orders/min at 95% weight. The dashboard shows ~3.01K API requests per minute. The API GW limit of 500 rps is ~10x the peak used.

46. **You report 0 failed VUs but 1,807 HTTP 500s. Did you meet the <1% error SLA?**
    No. 1,807/20,250 = 8.9% of requests (9.4% of orders). Artillery counted 0 failed VUs because the `expect` checks need the expect plugin, which wasn't enabled, so a 500 completes the VU normally. I flagged it as "needs investigation". Leading hypothesis and how I'd confirm: see 6.3 (fast ~49 ms 500s starting around 30/s -> likely producer throttling from a shared concurrency pool; check Throttles/ConcurrentExecutions/account quota and API GW execution logs).

47. **Your inventory DLQ had 17,450 messages. Why?**
    17,449 accepted load-test orders + 1 Workflow-A order. All used `prod-widget-1`, which isn't in the table (seed generates UUIDs). The conditional decrement on a missing item fails -> `stock_out` path -> publish `StockOut` -> fails (the inventory role has no `sns:Publish` in the template; extra fields aren't in the log so I can't show the exact error string) -> record failure -> 3 receives -> DLQ. The fix is a seeded product_id in the test plus the missing IAM grant. It also shows how DLQ depth catches a failure that the API (201) and Lambda Errors (0) both hide.

48. **Your Workflow A DLQ check said 0 - was the happy path really clean?**
    No: the inventory log in Fig 3.4 shows `stock_out` then `record_processing_failed`. My DLQ checks were ~2-5 minutes after the order; with VT 180 s and 3 receives it takes ~9 minutes to dead-letter. The LoadA dashboard shows inventory-dlq = 1 before the load test began. Lesson: in EDA a DLQ check must wait > maxReceiveCount x VT, or watch NotVisible / receive counts.

49. **In Workflow B, how do you know the analytics log line was your StockOut?**
    I can't from that line: it doesn't include order_id, and its timestamp (01:18:54Z) is ~40 s after the Workflow A order and before the StockOut publish (~01:22Z), so it is most likely the Workflow A batch (30 s batching window + cold start). Stronger evidence: Kinesis get-records for `workflow-b-test`, SNS `NumberOfNotificationsFilteredOut`, or inventory queue `NumberOfMessagesSent` staying flat.

50. **In Scenario B, did stock go down twice?**
    I didn't measure stock before/after. My injected crash was placed before the decrement and the order went through the API, which strips unknown fields, so the flag never reached the consumer; the `record_processing_failed` lines are the same StockOut-publish failure. The correct experiment (instructor's): put the crash after the decrement and before the processed-table write, fire only when `ApproximateReceiveCount == 1`, publish directly to SNS, compare stock_count - expect a drop of 2 for quantity 1 (e.g., 90 -> 88), proving the act-before-write trade-off.

51. **In Scenario D, which sequence order did you observe?**
    The default Lambda log format prints only the message text, not the `extra` fields, so the sequence numbers aren't visible in my capture; I can only show the six messages handled by separate concurrent invocations (different RequestIds). Proper evidence: put the sequence in the log message or use JSON logging and run several times. Standard SQS makes no ordering promise, and retries (180 s later) reorder further.

52. **The mock's idempotency test printed "IDEMPOTENCY FAILED". Is idempotency broken?**
    No - the test is flawed: `prod-widget-33` was never seeded (both deliveries took the `stock_out` path) and the assertion compares whole `get_item` responses, which differ in `ResponseMetadata.RequestId`. Compare `Item.stock_count` of a seeded product; the second delivery logs `idempotency_hit`.

53. **What does the inventory consumer do with an order of two items when only one is in stock?**
    Decrements the in-stock item, logs stock_out for the other, publishes StockOut, records processed, returns success. The order stays `pending`; there's no cancel/refund or customer notice - that compensation is the Saga (Week 11). If the StockOut publish fails, the retry decrements the in-stock item again (overselling) because the processed row wasn't written.

54. **Why are DLQ alarm thresholds 0/0/10?**
    Inventory and notification failures are lost business outcomes (stock wrong, customer not notified) -> any message is critical. Analytics is best-effort; a few failures are noise -> warn above 10.

55. **Is `ApproximateNumberOfMessagesVisible` on a DLQ enough?**
    It tells you there is a problem now, not how long it has been waiting; once retention expires the count drops to 0 and looks healthy (Scenario E). Add an age alarm on the DLQ and process/redrive DLQs as part of operations (`StartMessageMoveTask` / console redrive).

56. **What would you change for production?**
    Grant `sns:Publish` to inventory; TransactWriteItems for inventory; outbox/CDC in the producer; client idempotency keys; JSON structured logging (Powertools) with order_id/correlation IDs; subscribe the alert topic; DLQ age alarms; VT >= 204 s for analytics; ESM maximum concurrency and producer reserved concurrency; validate product existence or emit `OrderRejected`; FIFO or versioning where ordering matters; a consumer of the Kinesis stream (Firehose to S3) - currently nothing reads it.

57. **Where does the at-most-once guarantee for emails really come from - batch size 1 or the table?**
    The conditional idempotency record (claim before send). Batch size 1 only limits how many emails a failed/timed-out invocation could redo and keeps each email independent.

58. **Why did your deploy take 104 s when Week 4 took much longer?**
    No VPC, NAT Gateway, RDS or Fargate tasks to boot/health-check; everything here is managed "configuration" (SNS, SQS, DynamoDB on-demand, Lambda code upload); Kinesis 1 shard is the slowest piece. Faster iteration is a real benefit of serverless EDA.

59. **How did you test locally and what can't the mock show?**
    `moto` intercepts boto3 in-process: validation, Decimal fix, conditional puts (409), consumer logic with hand-wrapped SQS/SNS envelopes, partial batch responses. It can't show real fan-out, filter policies, concurrency, visibility timeouts/DLQ timing, CloudWatch metrics, ordering, or IAM (moto doesn't enforce IAM, and SNS publish was stubbed - which is why the missing `sns:Publish` only appeared on AWS).

60. **Compare the latency numbers with Week 4. Is EDA "40x faster"?**
    For the client, yes: median 77.5 ms vs 3,197 ms and p99 179.5 ms vs 6,976 ms. But the workloads differ (Week 4: 100 arrivals/s mixed reads/writes, full work in the request, OrderService CPU-bound; Week 5: 50/s producer-only, work deferred). The real comparison would include end-to-end completion latency, which in my run was minutes for notifications under backlog. EDA trades immediate consistency and visibility for low acceptance latency, throughput and isolation.

---

## 8. Quick-reference numbers

- Batch: 10 / 1 / 25 (+30 s window). VT 180 s. maxReceiveCount 3. Main retention 4 d, DLQ 14 d. Idempotency TTL 7 d. Lambda timeout 29 s (all), memory 256/256/128/128 MB (producer/inventory/notification/analytics). API GW 500 rps / 1000 burst, integration timeout 29 s. Kinesis 1 shard, 24 h. DLQ alarms >0, >0, >10; age alarms 300/300/600 s x 3 periods; error alarms Sum > 5 per 5 min x 2.
- Time to DLQ for an always-failing message: ~3 x 180 s = ~9 min (moved on the 4th receive; inspect_dlq showed ApproximateReceiveCount 4).
- Load test: 20,250 req; 17,449 x 201; 994 x 200; 1,807 x 500; p50 77.5; p95 115.6; p99 179.5; max 1,022 ms; mean rate 38/s; 9 min 3 s.
- inventory-dlq 17,450; notification backlog ~7.14K visible; inventory oldest age up to 7.6 min; notification ~3 min; API GW ~3.01K/min; producer ~2.6K invocations/min.
- Deploy 104.45 s (184.12 s total), 65 resources. Seed 50 products.
- Week 4 AWS baseline: 54,523 req, median 3,197 ms, p95 5,826, p99 6,976 ms, OrderService CPU 99.9%.
- Instructor's references: baseline stampede 1,520 orders at ~100/s with ~0 queue depth; Scenario C expected Duration p99 ~20.5 s, oldest age ~37 s; Scenario B expected stock 90 -> 88.
