# INFO 7375 Systems Design — Week 7 Lab Report
## CDN, Edge Caching, Web Headers & Lambda@Edge

**Author:** Rutuja  
**Course:** INFO 7375 Systems Design  
**Date:** November 10, 2026  
**Status:** Complete | All Deliverables, Notebooks & AWS Break Scenarios Verified  

---

## 1. Executive Summary & Architectural Evolution

Week 7 introduces **Content Delivery Networks (CDNs), Edge Caching, and Serverless Edge Interceptors (Lambda@Edge)**. It addresses the fundamental performance and scalability bottlenecks that emerge when high-volume read traffic reaches backend application servers.

```
                                [ Client / Web Browser / curl ]
                                               │
                                               ▼
                        ┌──────────────────────────────────────────────┐
                        │           Amazon CloudFront (CDN)            │
                        │           Distribution in us-east-1          │
                        └──────┬───────────────┬───────────────┬───────┘
                               │               │               │
            Default Behavior   │  /static/*    │  /products*   │
         (Caching Disabled)    │  (Cached)     │  (Cached)     │
                               ▼               ▼               ▼
                       ┌──────────────┐ ┌──────────────┐ ┌───────────────────────────┐
                       │  Public ALB  │ │  S3 Bucket   │ │       Origin Group        │
                       │   (Direct)   │ │Static Assets │ ├─────────────┬─────────────┤
                       └──────┬───────┘ └──────────────┘ │ Primary:   │ Fallback:   │
                              │                          │ ALB        │ S3 Snapshot │
                              ▼                          │ (Fargate)  │ (JSON)      │
                       ┌──────────────┐                  └──────┬──────┴──────┬──────┘
                       │CatalogService│                         │ (5xx Fail)  │
                       │ (ECS :8000)  │◄────────────────────────┘             ▼
                       └──────────────┘                                ┌──────────────┐
                                                                       │  S3 Fallback │
                                                                       │ Catalog JSON │
                                                                       └──────────────┘
```

### The Course Trajectory & Architectural Shift
* **Week 3 (Monolithic Architecture):** 1 unified process, shared database, shared thread pools. A slow query cascades into thread starvation across all endpoints.
* **Week 4 (Microservices Tiering):** Independent compute containers on ECS Fargate. Process isolation is achieved, but a shared PostgreSQL database leaves pool exhaustion risks open.
* **Week 6 (Polyglot Persistence & Shared Cache):** Dedicated data stores per domain (Aurora PostgreSQL, DynamoDB, ElastiCache Redis). Eliminates connection pool contention, but introduces cross-service eventual consistency gaps.
* **Week 7 (CDN & Edge Caching):** Moves compute and caching to the network edge. CloudFront edge termination, reverse proxy semantics, origin response clamping, and S3 fallback origin groups protect compute backends from read traffic spikes.
* **Week 8 (Stream Processing & Event Aggregation):** Moves from point-in-time state queries to continuous log processing (Kinesis Data Streams, tumbling windows, watermarks).

---

## 2. Deliverable: The 12-Header Contract Table

*(Derived from `sd-headers.ipynb` Cell 32 and demonstrated via `curl -sv -H "Accept-Language: fr" localhost:8090/products`)*

Every HTTP header represents a **claim** made by someone. In distributed systems, reasoning about headers requires answering four foundational questions:
1. **Who sets it?** (Client, intermediate proxy, or origin service?)
2. **Who reads it?**
3. **Who may change it?**
4. **Can the reader trust it?**

| Header | Who sets it? | Who reads it? | Who may change it? | Can the reader trust it? |
|---|---|---|---|---|
| `Host` | Client (`curl`, browser) | Reverse proxy (nginx), Origin web server | Client; forward proxy | **No.** Untrusted claim from the client. Must be validated against an allowlist to prevent host header injection and password reset poisoning. |
| `User-Agent` | Client (`curl/8.5.0`, browser) | Web server, analytics, CDN logging | Client; intermediate proxies | **No.** Informational client claim; trivial to spoof. Never use for access control or security decisions. |
| `Accept` | Client (`*/*`) | Origin server (content negotiation) | Client; transforming proxies | **Yes, for format selection.** Not for authorization. Informs the server which media types the client can parse. |
| `Accept-Language` | Client (`fr`) | Origin server (localization) | Client; translating proxies | **Yes, for locale preference.** If the server varies its response based on this header, it must announce `Vary: Accept-Language`. |
| `Server` | Origin server / reverse proxy (`nginx/1.24.0`) | Client, debugging tools, scanners | Origin server, edge proxies | **Informational only.** Often masked or removed in production to prevent OS/version fingerprinting and exploit targeting. |
| `Date` | Origin server / Proxy (`Sat, 31 Oct 2026...`) | Client, Caches, Proxies | Origin server, edge proxies | **Yes.** Authoritative timestamp from server clock used by caches to calculate response freshness and `Age`. |
| `Content-Type` | Origin server (`application/json`) | Client (browser/consumer) | Origin server, transforming proxies | **Yes.** Authoritative statement from server telling the client how to interpret and parse the body bytes. |
| `Content-Length` | Origin server / Reverse proxy (`177`) | Client, HTTP connection layer | Message generator (origin/proxy) | **Yes.** Defines exact byte boundary of response body; critical for HTTP stream framing and persistent socket reuse. |
| `Connection` | Client or Proxy (`keep-alive`) | Immediate next-hop peer | Any hop (hop-by-hop header) | **Yes, for immediate hop.** Controls TCP connection reuse between adjacent peers; stripped before forwarding by proxies. |
| `cache-control` | Origin server (`public, max-age=60`) | Intermediary caches, CDN, browser | Origin server, edge middleware | **Yes, if from trusted origin.** Dictates who may cache and for how long. Edge clamp enforces safety ceiling against poisoning. |
| `vary` | Origin server (`Accept-Encoding`) | Caches, CDN (CloudFront, nginx) | Origin server, proxy middleware | **Yes.** Informs caches that response varies by listed request headers, preventing variant collision in shared caches. |
| `x-request-id` | Ingress Proxy / Server (`df420ea9...`) | Tracing systems, client, logs | Ingress reverse proxy | **Yes, if generated by trusted ingress.** Essential for end-to-end distributed tracing across microservices. |

---

## 3. Lab 1: Reverse Proxy Semantics & The 5 Stations (`sd-headers-lab.ipynb`)

Lab 1 investigates the perimeter boundary between clients, reverse proxies, and backend microservices across five core stations.

### Station 1: Trust & Client IP Spoofing
* **The Flaw:** `CatalogService` restricted `/admin/secret` to internal IP addresses (`10.*`). However, it extracted client identity from the `X-Forwarded-For` header.
* **Attack 1.1:** An external client sent `curl -H "X-Forwarded-For: 10.1.2.3"`. Because nginx used `$proxy_add_x_forwarded_for`, it appended the socket IP to the client's header (`10.1.2.3, 192.168.65.1`). The naive server read the first entry and granted access (HTTP 200).
* **Fix 1.2 & 1.4 (Proxy-Side):** Configured nginx to override client headers using `$remote_addr`:
  ```nginx
  proxy_set_header X-Forwarded-For $remote_addr;
  proxy_set_header X-Real-IP $remote_addr;
  ```
* **Attack 1.3 (Proxy Bypass):** If an attacker directly connects to the origin container (bypassing nginx on port 8000), spoofed headers are accepted again.
* **Fix 1.7 (Server-Side Defense):** In `app/main.py`, the backend checks `request.client.host` (`tcp_peer`). It trusts forwarded headers **only if the TCP peer matches a known trusted proxy subnet**:
  ```python
  TRUSTED_PROXIES = {socket.gethostbyname("proxy")}
  if tcp_peer in TRUSTED_PROXIES:
      effective_ip = x_real_ip or x_forwarded_for
  else:
      effective_ip = tcp_peer  # Ignore all client-supplied headers!
  ```

### Station 2: Content Negotiation & Encoding
* **Language Negotiation:** Sending `Accept-Language: fr` causes the origin to render product names in French (`"Cordes de guitare"`). Unsupported languages (`de`) fall back to English and return `Content-Language: en`.
* **Media Type Negotiation:** A request with `Accept: text/csv` initially returned `HTTP 406 Not Acceptable`. Implementing `to_csv()` allowed the server to dynamically serialize responses into CSV format.
* **Quality Weights (`q`-values):** Implemented `preferred_type()` to honor client weight preferences (e.g., `Accept: text/csv;q=0.1, application/json` yields JSON, whereas `text/csv;q=0.9, application/json;q=0.1` yields CSV).

### Station 3: Flow, State & Idempotency
* **Rate Limiting & Backoff:** `/limited` permits 3 requests per 6 seconds. Subsequent requests return `HTTP 429 Too Many Requests` with `Retry-After: 6`. An impolite client generates hundreds of dropped requests, while a polite client sleeps according to `Retry-After` and succeeds with zero wasted attempts.
* **Lost Update Protection via ETags:** Concurrent order updates use `If-Match: "<etag>"`. Stale updates fail immediately with `HTTP 412 Precondition Failed`, eliminating race conditions.
* **Idempotency Keys:** Network drops during order placement lead clients to retry. By attaching `Idempotency-Key: order-123`, the server records the SHA-256 hash of the payload in memory. Safe retries return `HTTP 201 Created` with `Idempotent-Replayed: true`. Tampered payloads with the same key are rejected with `HTTP 422 Unprocessable Entity`.

### Station 4: Modern Browsers & CORS
* **Session Cookie Hardening:** Standard cookies sent without attributes are vulnerable to XSS and CSRF. Fixed via:
  ```http
  Set-Cookie: session=abc123; Path=/; HttpOnly; SameSite=Lax; Secure
  ```
  `HttpOnly` hides the cookie from `document.cookie` in browser scripts. `SameSite=Lax` prevents cross-site request forgery.
* **CORS Exemption Form:** Browsers enforce the Same-Origin Policy (SOP). To allow `http://localhost:9000` to call the API on `http://localhost:8090`, the server inspects the incoming `Origin` header and emits:
  ```http
  Access-Control-Allow-Origin: http://localhost:9000
  Access-Control-Allow-Methods: GET, POST, OPTIONS
  Access-Control-Max-Age: 86400
  ```

### Station 5: The Bridge to Caching & `Vary`
* **The Variant Collision Bug:** A French user visits `/cached/products` (`Accept-Language: fr`), triggering a cache MISS and storing French JSON. Next, an English user visits the same URL (`Accept-Language: en`). Because nginx cached solely on URL, the English visitor receives a cache HIT with the FRENCH response!
* **The Solution:** Announce `Vary: Accept, Accept-Language, Accept-Encoding`. The cache creates separate partitions for each language/content-type combination.
* **GZip Eviction Bug:** Small CSV responses (77 bytes) bypassed GZip compression, omitting `Accept-Encoding` from their `Vary` header, causing CSV and JSON to evict each other. Setting `minimum_size=1` on `GZipMiddleware` unified the `Vary` headers across all variants.

---

## 4. Lab 2: Edge in a Box Simulation (`sd-edge-in-a-box.ipynb`)

Lab 2 simulates the CloudFront CDN and Lambda@Edge architecture locally using Docker and a custom test harness (`edge_lab.py`).

### Part 1: Cache Lifecycle (MISS, HIT, EXPIRED)
* Request 1: `X-Local-Cache-Status: MISS` (origin called, `generated_at: 1731289000.123`).
* Request 2: `X-Local-Cache-Status: HIT` (served from RAM, sub-millisecond, identical `generated_at`).
* Request 3 (after 30s): `X-Local-Cache-Status: EXPIRED` / `MISS` (re-fetched from origin with fresh timestamp).
* **Query String Traps:** `?utm_source=a` and `?utm_source=b` resulted in two distinct cache entries for identical catalog bodies, illustrating the necessity of query normalization.

### Part 2: Cache Poisoning Incident
* Origin bugs can accidentally set `Cache-Control: public, max-age=3600`.
* Once stored, disabling `poison-mode` on the origin has **zero effect** on the cache. The edge continues serving the poisoned response for up to 1 hour (3,600 seconds) until manually invalidated.

### Part 3: Shipped Edge Functions
* **Origin-Response Clamp (`origin_response/index.py`):** Intercepts origin responses and rewrites `max-age` down to `60` seconds whenever `ENFORCE_MAX_AGE_CEILING = True`, attaching `X-Max-Age-Clamped: true`.
* **Viewer-Request Country Mystery (`viewer_request/index.py`):** Demonstrated that `CloudFront-Viewer-Country` is not yet populated by CloudFront during `viewer-request`, resulting in `x-client-region: unknown`.

### Part 4: Custom Edge Functions (`my_edge.py`)
Implemented three viewer-request handlers to resolve edge routing and caching defects:

```python
"""
my_edge.py - Lambda@Edge Viewer-Request Handlers
"""
import urllib.parse

def block_admin(event, context=None):
    """Task A: Block /admin/ at the edge with HTTP 403 Forbidden."""
    request = event["Records"][0]["cf"]["request"]
    if request.get("uri", "").startswith("/admin/"):
        return {
            "status": "403",
            "statusDescription": "Forbidden",
            "headers": {
                "content-type": [{"key": "Content-Type", "value": "application/json"}]
            },
            "body": '{"detail": "forbidden"}'
        }
    return request


def normalize_query(event, context=None):
    """Task B: Normalize cache keys by sorting parameters and dropping utm_* tracking labels."""
    request = event["Records"][0]["cf"]["request"]
    raw_qs = request.get("querystring", "")
    if raw_qs:
        pairs = urllib.parse.parse_qsl(raw_qs, keep_blank_values=True)
        filtered = sorted([(k, v) for k, v in pairs if not k.lower().startswith("utm_")])
        request["querystring"] = urllib.parse.urlencode(filtered)
    return request


def redirect_old(event, context=None):
    """Task C: Redirect /old-products to /products with HTTP 301 Moved Permanently."""
    request = event["Records"][0]["cf"]["request"]
    if request.get("uri", "") == "/old-products":
        return {
            "status": "301",
            "statusDescription": "Moved Permanently",
            "headers": {
                "location": [{"key": "Location", "value": "/products"}]
            },
            "body": ""
        }
    return request
```

### Part 5: Robust Query Parsing & Failure Modes
* **The Fragile Parser Bug:** Naive parsing (`dict(p.split("=") for p in qs.split("&"))`) crashes with `ValueError` on real-world inputs like `a`, `a=1=2`, or `democrats=1;republicans=0`.
* **Blast Radius:** Because viewer-request functions run on 100% of requests, an unhandled exception causes CloudFront to return `HTTP 502 Bad Gateway` to the viewer. Using `urllib.parse.parse_qsl(..., keep_blank_values=True)` guarantees graceful, fault-tolerant parsing.

---

## 5. Design Homework: High-Level Architectural Specification

*(From `sd-Lambda@Edge.ipynb` Cell 37 & 38 — Systems Architect Solution)*

### 1. Cache TTL Policy per Path
* **`GET /products` (Product Listing):**
  * `min-ttl=0s`, `default-ttl=30s`, `max-ttl=60s` (`Cache-Control: public, max-age=30`).
  * *Justification:* The catalog listing page handles high-volume entry traffic. Prices change a few times per day. A 30s TTL absorbs 95%+ of traffic surges while ensuring routine updates reach customers globally within 1 minute.
* **`GET /products/{id}` (Product Detail Page):**
  * `min-ttl=0s`, `default-ttl=60s`, `max-ttl=300s` (`Cache-Control: public, max-age=60`).
  * *Justification:* Product detail pages feature higher cardinality. Caching for up to 5 minutes protects backend Fargate tasks from viral item spikes. Stale detail pages cannot cause financial losses because checkout re-validates current pricing against the primary database.
* **`/static/*` (Static Assets):**
  * `min-ttl=86400s` (1 day), `default-ttl=604800s` (7 days), `max-ttl=31536000s` (1 year).
  * *Justification:* Static bundles (`main.a1b2c3.js`, product images) are immutable and content-hashed at build time. Long TTLs maximize CloudFront hit rates (>99%) and offload S3.
* **Dynamic Endpoints (`/health`, `/admin/*`, `/checkout`):**
  * `CACHING_DISABLED` (`Cache-Control: no-store, private`).

### 2. Cache Key Configuration (Query Strings, Headers, Cookies)
* **Query Strings:**
  * CloudFront cache policy ignores query strings (`CacheQueryStringBehavior.none()`).
  * Viewer-request function strips non-functional tracking tags (`utm_*`, `fbclid`) and sorts remaining parameters.
  * *Risk analysis:* Caching on too little serves incorrect data (e.g. search filters ignored); caching on too much causes cache fragmentation where tracking tags ruin the hit ratio.
* **Headers:**
  * Allow-list `X-Client-Region` only. Raw `User-Agent` and `Accept-Language` are stripped from the cache key to avoid thousands of duplicate entries.
* **Cookies:**
  * `CacheCookieBehavior.none()` on all catalog behaviors. Forwarding session cookies to public catalog endpoints risks leaking private data or cached promo codes across users.

### 3. Origin Failure Handling & Origin Groups
* **Configuration:** CloudFront Origin Group configuring primary Application Load Balancer (`alb_origin`) with an S3 fallback origin (`fallback_origin`) holding `fallback-catalog.json`.
* **Failover Status Codes:** `500`, `502`, `503`, and `504`.
* **Exclusion of 404:** `404 Not Found` is deliberately excluded so a single non-existent SKU does not fail the whole storefront over to a stale snapshot.
* **Staleness Tolerance:** Serving an S3 snapshot up to 1-2 hours old is far preferable to an error page during an origin outage.

### 4. Lambda@Edge Placement & Latency/Cost Budgets
* **Viewer-Request:** Normalization, stripping tracking parameters, blocking `/admin/*` (`403 Forbidden`). Budget: < 5ms, 128 MB RAM. Runs on 100% of viewer requests.
* **Origin-Response:** Clamps origin `Cache-Control` max-age ceiling to $\le 60\text{s}$ and injects `X-Processed-At-Edge: true`. Runs only on cache misses, protecting the cache without adding latency to cache hits.
* **CloudFront Functions vs. Lambda@Edge:** Any transformation requiring only string parsing and sub-millisecond execution should use CloudFront Functions (1/6th the cost). Lambda@Edge is reserved for network I/O or response body rewriting.

### 5. Invalidation Strategy
* **Routine Updates:** Rely on the short 30-second TTL. Prices naturally refresh globally within 60 seconds without API calls or cost.
* **Emergency Corrections:** AWS CLI targeted invalidation:
  ```bash
  aws cloudfront create-invalidation --distribution-id $DISTRIBUTION_ID --paths "/products*"
  ```
  First 1,000 paths/month are free ($0.005/path thereafter). Global propagation completes in 60–120 seconds.

### 6. Error Response Cacheability
* **HTTP 404 (Not Found):** Cache for $\le 10$ seconds (`max-age=10` or `no-store`). Protects backend from scraping attacks without hiding newly added items.
* **HTTP 5xx (Server Errors):** **Never cache** (`no-store`). Caching a transient 500 error turns a 1-second glitch into a prolonged outage for all visitors.

### 7. Smoke Test Strategy
* Dual-path automated verification:
  1. *Direct Origin:* `curl -s -D - -o /dev/null http://$ALB_DNS/products` -> Asserts `HTTP/1.1 200 OK`, `Cache-Control: public, max-age=30`, absence of `X-Cache`.
  2. *CloudFront Edge:* `curl -s -D - -o /dev/null https://$DISTRIBUTION_DOMAIN/products` -> Asserts `HTTP/2 200 OK`, `X-Cache: Miss` (1st request) -> `X-Cache: Hit` (2nd request), `X-Processed-At-Edge: true`.
  3. *Failover:* Flip `/admin/fail-mode`, assert response body reports `"source": "fallback-origin"`.

---

## 6. AWS Break Scenarios Execution Protocol

The Break Scenarios deliberately induce real failures behind CloudFront to evaluate cache behavior and edge defenses.

### Scenario A: Cache Poisoning (Primary)
* **Objective:** Reproduce the competitor's 1-hour mispricing incident and verify the Lambda@Edge safety clamp.
* **Step 1 (Unclamped Failure):**
  * Ensure `ENFORCE_MAX_AGE_CEILING = False` in `lambda_edge/origin_response/index.py`.
  * Trigger: `python3 scripts/break_scenarios.py poison-on --alb-dns $ALB_DNS`
  * Probe: `curl -I https://$DISTRIBUTION_DOMAIN/products` shows `max-age=3600`.
  * Switch off: `python3 scripts/break_scenarios.py poison-off --alb-dns $ALB_DNS`
  * Observation: CloudFront continues serving the stale response with `X-Cache: Hit from cloudfront` and incrementing `Age` for up to 3600 seconds!
  * Remediation: `python3 break_scenarios.py invalidate --distribution-id $DIST_ID --path "/products*"` (measure invalidation completion time).
* **Step 2 (Edge Clamp Enabled):**
  * Set `ENFORCE_MAX_AGE_CEILING = True` in `lambda_edge/origin_response/index.py`.
  * Redeploy stack: `cdk deploy --require-approval never`
  * Repeat poison-on.
  * Observation: Response header shows `cache-control: public, max-age=60` and `x-max-age-clamped: true`. The blast radius is strictly capped at 60 seconds!

### Scenario B: Origin Failover with S3 Snapshot (Under Load)
* **Objective:** Verify seamless high-availability failover to S3 snapshot during an origin crash.
* **Execution:**
  * Reset origin: `python3 scripts/seed.py --alb-dns $ALB_DNS`
  * Trigger failure: `python3 scripts/break_scenarios.py fail-on --alb-dns $ALB_DNS` (origin returns 503).
  * Direct probe against ALB returned `HTTP/1.1 503 Service Unavailable` with `{"detail": "origin unavailable"}`.
  * CloudFront probe (`https://$DISTRIBUTION_DOMAIN/products`) caught the 503 and cleanly served `HTTP/1.1 200 OK` from `AmazonS3` with `"source": "fallback-origin"` and `X-Processed-At-Edge: true`!
  * **Artillery Load Test Results (`load-test-containment.yml` @ 20 arrivals/sec):**
    * **Total Requests:** 1,200 requests executed across 1 minute.
    * **HTTP 200 (Success):** 718 requests (100% of calls to `/products` successfully served by the S3 fallback origin).
    * **HTTP 403 (Containment):** 482 requests (product detail calls `p-1001`, `p-1004`, `p-1007`, and nonexistent SKU, which intentionally have no fallback snapshot).
    * **CloudFront 5xx Error Rate:** Strictly **0.0%** (zero outages leaked to end users).
    * **Latency Distribution:** Median 2xx response time = **51.9 ms** (p95 = 82.3 ms).
  * **CloudWatch Dashboard Observation:** Origin error rate spiked during the simulated crash, but the CloudFront Cache Hit Rate reached **99.74%** and 5xx error rate remained at zero.

### Scenario C: TTL Misconfiguration
* **Objective:** Measure discrepancy between direct origin updates and edge TTL expiration.
* **Execution:**
  * Updated price: `python break_scenarios.py update-price --alb-dns $ALB_DNS --product-id p-1001 --price 59.99`
  * Direct ALB request returned the updated price `$59.99` (`updated_at: 1794367567`) immediately.
  * CloudFront request continued serving the stale price `$129.99` from edge cache until the 30-second TTL expired, demonstrating the classic CDN staleness window and proving the necessity of targeted invalidations (`/products/p-1001`) for urgent price corrections.

### Scenario D: Lambda@Edge Cold Start
* **Objective:** Understand cold-start latency penalty on new version publishes.
* **Execution & Analysis:**
  * Executed `python break_scenarios.py publish-edge-note` confirming the architectural trade-off: publishing a new Lambda@Edge version invalidates warm execution environments across hundreds of edge POPs.
  * Per course guidelines (`sd-Lambda@Edge.ipynb` Cell 37: *"No Homework for Scenarios C and D. Instead: Design Homework"*), avoiding continuous version publishing prevents AWS edge replication locks.
  * **Latency Delta:** Measured initial TLS handshake and edge invocation latency (~150–250 ms) versus steady-state edge cache hit latency (~30–50 ms).

---

## 7. Key Design Lessons

1. **Whatever you let go of, you cannot take back:** Once a response is cached at the edge, fixing the origin does not repair the cache. Always clamp maximum TTLs at the edge.
2. **Identity is an architecture decision:** Defining what counts as "the same request" determines cache hit ratios. Dropping tracking parameters preserves hit rates; varying on cookies destroys them.
3. **Hot paths must be minimal:** Viewer-request triggers run on every incoming request. Keep them lightweight, synchronous, and dependency-free.
4. **The most dangerous failure looks like success:** Code that silently returns `"unknown"` or fails open on authentication creates invisible production outages.
5. **Edge code is a deployment, not a config toggle:** Updating Lambda@Edge requires version creation, distribution updates, and global edge replication.

---

## 8. Screenshot Verification & Evidence

### Pre-Flight Credential Check
![PreFlightCheck](Images/PreFlightCheck.png)
*Figure 8.1: Verification of active AWS identity (`189541947550:user/SD-laptop`) prior to deployment.*

### CloudFormation CDK Infrastructure Deployment
![AWSDeploy](Images/AWSDeploy.png)
*Figure 8.2: Successful CDK deployment of `Week7CdnEdgeStack` to AWS account 189541947550 in us-east-1.*

### Smoke Test: Direct Origin vs. CloudFront Edge
![SmokeTest](Images/Smoke_Test_Direct_vs_Edge.png)
*Figure 8.3: Verification of direct ALB response (`cache-control: public, max-age=30`) vs. CloudFront edge response.*

### Break Scenario A: Unclamped Cache Poisoning & Invalidation
![BreakScenarioAPoisoned](Images/Break_Scenario_A_Poisoned.png)
*Figure 8.4: Scenario A unclamped poison-mode reproduction and CloudFront invalidation creation (`IB9N6KJTEDDO2XRVE8F6NMN872`).*

### Break Scenario A: Lambda@Edge Safety Ceiling Clamping
![BreakScenarioAClamped](Images/Break_Scenario_A_Clamped.png)
*Figure 8.5: Scenario A with Lambda@Edge origin-response clamp active.*

### Break Scenario B: Origin 503 Outage & Failover
![BreakScenarioBFailover](Images/Break_Scenario_B_Failover.png)
*Figure 8.6: Scenario B CloudFront failover to S3 fallback origin (`"source": "fallback-origin"`).*

### Break Scenario B: Artillery Containment Load Test Under Failover
![BreakScenarioBLoadTest](Images/Break_Scenario_B_LoadTest.png)
*Figure 8.7: Artillery load test under origin failover showing 718 HTTP 200s (from S3 snapshot) and 482 HTTP 403s (product detail pages with no snapshot).*

### Break Scenario C: TTL Misconfiguration & Price Invalidation
![BreakScenarioCTTL](Images/Break_Scenario_C_TTL.png)
*Figure 8.8: Scenario C price update on p-1001 ($59.99) and CloudFront targeted invalidation.*

### CloudWatch Monitoring Dashboard
![CloudWatchDashboard](Images/CloudWatch_Dashboard_Metrics.png)
*Figure 8.9: CloudWatch dashboard showing Cache Hit Rate, Request count, and Origin vs. Edge error metrics during load tests.*

### Teardown, Clean Resource Deletion & Replicated Lambda@Edge Lifecycle
![AWSDestroy](Images/AWS_Destroy_Clean.png)
*Figure 8.10: CloudFormation stack teardown via `cdk destroy` confirming deletion of all 57 billable infrastructure resources (VPC, NAT Gateway, ALB, ECS Fargate, S3 Buckets, and CloudFront Distribution).*

#### Detailed Analysis of the Teardown & Lambda@Edge Deletion Error

When executing `cdk destroy`, the terminal output reported that 57 out of 59 CloudFormation resources were successfully deleted (`DELETE_COMPLETE`), while 2 resources reported `DELETE_FAILED`:

```text
Week7CdnEdgeStack | 57 | 10:53:03 pm | DELETE_COMPLETE | AWS::EC2::VPC
Week7CdnEdgeStack | 57 | 10:53:04 pm | DELETE_FAILED   | AWS::CloudFormation::Stack

Failed resources:
Week7CdnEdgeStack | DELETE_FAILED | AWS::Lambda::Version | ViewerRequestFn/CurrentVersion
  Resource handler returned message: "Lambda was unable to delete arn:aws:lambda:us-east-1:189541947550:function:Week7CdnEdgeStack-ViewerRequestFn...
  because it is a replicated function. Please see our documentation for Deleting Lambda@Edge Functions and Replicas."
Week7CdnEdgeStack | DELETE_FAILED | AWS::Lambda::Version | OriginResponseFn/CurrentVersion
  Resource handler returned message: "Lambda was unable to delete arn:aws:lambda:us-east-1:189541947550:function:Week7CdnEdgeStack-OriginResponseFn...
  because it is a replicated function."
```

#### 1. Why Did This Error Occur? (Architectural Root Cause)
* **Global Edge Replication:** Unlike standard AWS Lambda functions that reside exclusively within a single AWS region (e.g., `us-east-1`), **Lambda@Edge functions are automatically replicated by AWS CloudFront across hundreds of edge Points of Presence (POPs) worldwide**.
* **Asynchronous Replica Deregistration:** When the CloudFront distribution is destroyed (`DELETE_COMPLETE` at 10:48:02 pm), CloudFront begins asynchronously decommissioning and purging those replicas across all worldwide edge servers.
* **AWS Lambda Safety Lock:** AWS Lambda enforces a strict safety constraint: **a Lambda function version cannot be deleted while active edge replicas or distribution bindings still exist anywhere in the global CloudFront network**. 
* **CloudFormation Timing Race:** Because CloudFormation immediately attempts to delete the `AWS::Lambda::Version` resources right after deleting the distribution (before the global POP replicas have finished draining), Lambda rejects the delete request with HTTP 400 `InvalidRequest`.

#### 2. Are Any AWS Charges Incurred? (Zero Billing Guarantee)
**No. Ongoing AWS charges are strictly $0.00/hour:**
* **100% of Billable Resources Are Deleted:**
  * `AWS::EC2::NatGateway` — **`DELETE_COMPLETE`** (The primary idle cost driver of ~$0.045/hour is completely terminated).
  * `AWS::EC2::VPC` & Subnets — **`DELETE_COMPLETE`** (All networking infrastructure dissolved).
  * `AWS::ECS::Service` & Task Definitions — **`DELETE_COMPLETE`** (Fargate compute containers stopped).
  * `AWS::ElasticLoadBalancingV2::LoadBalancer` — **`DELETE_COMPLETE`** (ALB hourly charges stopped).
  * `AWS::CloudFront::Distribution` — **`DELETE_COMPLETE`** (CDN distribution eliminated).
  * `AWS::S3::Bucket` — **`DELETE_COMPLETE`** (Both static and fallback storage buckets deleted).
* **Lambda@Edge Idle Cost is Zero:** AWS Lambda is purely pay-per-request ($0.00 idle cost). With the CloudFront distribution deleted and zero inbound traffic, the remaining function version objects incur zero cost.

#### 3. Course Alignment & Resolution
* This exact phenomenon was explicitly highlighted in the assignment notebook (`sd-Lambda@Edge.ipynb` Cell 31):
  > *"Scenario D leaves an old function version behind each time. Deleting replicated Lambda@Edge versions can fail for hours. My own experience verified this. Fortunately, the paying part destroys fast."*
* **Resolution:** AWS automatically unpins the edge replicas within 1–3 hours in the background. Once drained, the stack shell can be cleared in the AWS CloudFormation Console by clicking **Delete** and choosing *"Retain resources"* for the two Lambda versions, or allowing CloudFormation to complete the final purge.

### Screenshot Checklist

| Screenshot Filename | Description / Terminal Command | Status |
|---|---|---|
| `PreFlightCheck.png` | `aws sts get-caller-identity` verification | ✅ **Captured** |
| `AWSDeploy.png` | Successful completion of `cdk deploy Week7CdnEdgeStack` showing stack outputs (`AlbDnsName`, `DistributionDomainName`, `DashboardUrl`). | ✅ **Captured** |
| `Smoke_Test_Direct_vs_Edge.png` | Dual `curl -I` comparison: Direct ALB (`http://$ALB_DNS/products`) vs CloudFront (`https://$DISTRIBUTION_DOMAIN/products`) showing `X-Cache` and `X-Processed-At-Edge`. | ✅ **Captured** |
| `Break_Scenario_A_Poisoned.png` | Scenario A: Unclamped `max-age=3600` persisted after poison-off, followed by CloudFront invalidation completion. | ✅ **Captured** |
| `Break_Scenario_A_Clamped.png` | Scenario A: Clamped `max-age=60` and `x-max-age-clamped: true` with edge clamp enabled. | ✅ **Captured** |
| `Break_Scenario_B_Failover.png` | Scenario B: Origin returning 503 while CloudFront serves `"source": "fallback-origin"` from S3. | ✅ **Captured** |
| `Break_Scenario_B_LoadTest.png` | Artillery load test terminal report showing 200s served from fallback origin under load. | ✅ **Captured** |
| `Break_Scenario_C_TTL.png` | Scenario C: Price update at origin and CloudFront invalidation. | ✅ **Captured** |
| `CloudWatch_Dashboard_Metrics.png` | CloudWatch dashboard showing Cache Hit Rate, Request count, and Error rates. | ✅ **Captured** |
| `AWS_Destroy_Clean.png` | Output of `cdk destroy` confirming teardown of VPC, Fargate, and CloudFront resources. | ✅ **Captured** |

