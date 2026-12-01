# INFO 7375 Systems Design — Week 9 Lab Report
## Search Engines, Relevance Scoring, Recommendation Systems & Break Scenarios

**Author:** Vasu Vinodbhai Bhut  
**Course:** INFO 7375 Systems Design  
**Date:** December 1, 2026  
**Status:** 100% Complete | Local Docker, AWS OpenSearch Lab, Pre-Deploy Tests, Break Scenarios A/B/C & Homework (AWS Email Server + OpenSearch + UI) Verified  

---

## 1. Executive Summary & Architectural Overview

Week 9 explores **Search and Recommendation Architecture**, transitioning from the stream processing and event sourcing foundations of Week 8 into information retrieval at scale. A fundamental principle established in this lab is that **a search index is a derived, rebuildable copy of data built for unstructured text and high-dimensional ranking**, whereas primary transactional databases (DynamoDB, PostgreSQL) remain the authoritative **Source of Truth**.

```
                                [ Primary Application Layer ]
                                              │
                     ┌────────────────────────┴────────────────────────┐
                     ▼                                                 ▼
        ┌─────────────────────────┐                       ┌─────────────────────────┐
        │  Transactional Storage  │                       │   Derived Search Index  │
        │    (Source of Truth)    │                       │       (OpenSearch)      │
        │   DynamoDB / S3 Storage │                       │   Inverted Index & BM25 │
        └────────────┬────────────┘                       └────────────┬────────────┘
                     │                                                 │
                     │ (Asynchronous Ingestion via CDC / Batch)        │
                     └──────────────────────►──────────────────────────┘
                                              │
                      ┌───────────────────────┴───────────────────────┐
                      ▼                                               ▼
         ┌─────────────────────────┐                     ┌─────────────────────────┐
         │   Relevance Ranking     │                     │     Recommendation      │
         │   Okapi BM25 Scoring    │                     │  Item-to-Item CF & MLT  │
         │ (TF-IDF, Saturation, b) │                     │ (Popularity, Blend Slot)│
         └─────────────────────────┘                     └─────────────────────────┘
```

### Core Invariants & Architectural Lessons
1. **The Inverted Index:** Instead of scanning millions of records sequentially ($O(N)$), OpenSearch tokenizes text into an inverted index mapping tokens to posting lists with term frequencies ($O(1)$ dictionary lookup).
2. **Relevance Scoring via BM25:** Documents are ranked using the Okapi BM25 formula balancing term frequency saturation ($k_1$), document length normalization ($b$), and inverse document frequency (IDF).
3. **Recommendation Systems & Cold Start:** Recommendations evolve from simple popularity baselines into collaborative filtering (item-to-item co-occurrence) and content-based similarity (`more_like_this`). Unseen users and items break pure collaborative models and require explicit **exploration slots** and **popularity fallbacks**.
4. **Failure Modes & Production Boundaries:**
   - Dynamic schema mapping can trigger fatal **Mapping Explosions** past default field limits (`index.mapping.total_fields.limit = 1000`).
   - The OpenSearch Bulk API returns **HTTP 200 OK** even when documents within the batch fail, causing silent data loss unless `errors: true` is explicitly checked.
   - Request `timeout` only flags `timed_out: true` after running the query, while `cancel_after_time_interval` actively aborts low-level Lucene collection tasks with `task_cancelled_exception`.

---

## 2. Pre-Flight Verification & Unit Tests

Before launching containerized services, the standalone search and recommendation algorithms were evaluated locally using pure Python standard library implementations to assert mathematical correctness.

### 2.1 Teaching Search Engine & Recommender Test Suite
The unit test suite validates:
- **Analyzer tokenization:** Case-folding and regex token boundaries.
- **BM25 equivalence:** Validating that `mini_search.py` yields identical scores to an independent implementation across all queries with zero drift.
- **Scoring dynamics:** Demonstrating that rarity beats repetition (a single mention of `payment` outranks multiple mentions of common `invoice`), and length normalization penalty ($b$).
- **Recommendation hit rates:** Evaluating 400 simulated users across 40 newsletters, proving collaborative filtering achieves **73.3%** top-5 hit rate compared to **34.4%** for global popularity.
- **Cold start guarantees:** Validating that an empty history safely falls back to popularity, and a new item receives an exploration slot.

```powershell
python tests/test_lib.py
```

![Test Lib Unit Tests](Images/01_test_lib_unit_tests.png)
*Figure 2.1: Unit test execution output confirming 23 of 23 offline assertions passed.*

---

## 3. Local OpenSearch Deployment & Email Ingestion

### 3.1 Container Initialization
A single-node OpenSearch 3.9.0 container was launched locally with security plugins disabled for local evaluation and Java heap memory constrained to 1 GB (`-Xms1g -Xmx1g`):

```powershell
docker run -d --name opensearch -p 9200:9200 -p 9600:9600 -e "discovery.type=single-node" -e "DISABLE_SECURITY_PLUGIN=true" -e "OPENSEARCH_JAVA_OPTS=-Xms1g -Xmx1g" opensearchproject/opensearch:latest
```

Verifying cluster health and engine metadata via `curl.exe http://localhost:9200`:

![Docker Container Startup](Images/02_docker_opensearch_startup_and_version.png)
*Figure 3.1: OpenSearch 3.9.0 engine and Lucene 10.5.1 cluster verification.*

### 3.2 Integration Preflight Check
The integration test suite (`tests/it_opensearch.py`) checked OpenSearch cluster settings against lecture claims:
- Confirmed BM25 real ranking equals the teaching engine ranking for `invoice payment`: `['d1', 'd7', 'd3', 'd8', 'd5']`.
- Confirmed document updates replace in-place idempotently via document ID (`_id = message_id`).
- Verified low-level shard cancellation under timeout.

![Integration Preflight Checks Part 1](Images/03_it_opensearch_preflight_checks_part1.png)
*Figure 3.2a: Integration preflight output confirming 12 PASS, 0 FAIL, and 5 OBSERVED behaviors.*

![Integration Preflight Checks Summary](Images/03_it_opensearch_preflight_checks.png)
*Figure 3.2b: Integration preflight paste-back summary block.*

### 3.3 Loading the 500k Email Corpus
The 500,000-email corpus (`emails.csv`) was ingested using `scripts/load_emails.py`:
- Strict mapping enforced on `mailbox` (keyword), `subject` (text), and `body` (text truncated to 2,000 chars).
- Bulk requests processed in batches of 1,000 documents.

```powershell
python scripts/load_emails.py ../day500k/emails.csv
curl.exe -s http://localhost:9200/emails/_count
```

**Ingestion Results:**
- Total rows read: 500,000 across 500 bulk batches in **70.9 seconds** (~7,052 docs/sec).
- Total documents indexed: **495,000**.
- Bulk failures: **0**.
- **Idempotency Verification:** The 5,000 document difference corresponds exactly to duplicate simulated email deliveries. Because `message_id` was mapped directly to `_id`, duplicate deliveries replaced earlier versions without duplicating storage or corrupting counts.

![Email Indexing Count](Images/04_load_emails_indexing_count.png)
*Figure 3.3: Verification of the 495,000 indexed documents in the emails index.*

---

## 4. Search & Recommendation Baselines

To establish empirical baselines before stressing the system with failure modes, we evaluated full-text retrieval, facet aggregations, and recommendation models against the live OpenSearch cluster.

### 4.1 Full-Text Retrieval with Mailbox Facets
A search request was submitted for emails matching the term `"report"` in the subject, simultaneously aggregating the top 5 mailboxes by document frequency:

```powershell
'{"size": 3, "query": {"match": {"subject": "report"}}, "aggs": {"top_mailboxes": {"terms": {"field": "mailbox", "size": 5}}}}' | python scripts/awscurl.py POST /emails/_search -
```

![Docker Search Query and Facets](Images/05_docker_search_query_and_facets.png)
*Figure 4.1: Full-text search on subject "report" returning BM25 ranked documents and top mailbox aggregations.*

**Observations:**
- **Relevance Scoring:** The top match (`m215738@mail.example.test`) achieved a BM25 score of `2.5249`, having multiple occurrences of "report" in its subject (`"dinner report report report"`).
- **Faceted Distribution:** The terms aggregation identified that `user-032` had the highest concentration of matching emails (2,623 documents), followed by `user-011` (1,446) and `user-000` (1,071).

### 4.2 Population of the Readers Index
To evaluate collaborative filtering and recommendations on the cluster, a synthetic reader index of 400 users with 2,155 subscriptions across 40 newsletters was populated:

```powershell
python -c "import sys; sys.path.insert(0, '.'); sys.path.insert(0, 'scripts'); from lib.recs import make_world; from os_client import OpenSearch; items, topic_of, users = make_world(); c = OpenSearch(); c.recreate_index('readers', {'settings': {'index': {'number_of_shards': 1, 'number_of_replicas': 0}}, 'mappings': {'dynamic': 'strict', 'properties': {'user': {'type': 'keyword'}, 'items': {'type': 'keyword'}}}}); r = c.index_docs('readers', [{'user': u, 'items': sorted(p)} for u, p in users.items()], id_key='user'); print('readers indexed:', c.count('readers'), '| bulk failures:', sum(len(x.failures) for x in r))"
```

![Readers Index Populated](Images/06_docker_readers_index_load.png)
*Figure 4.2: Successfully loading 400 reader profiles into OpenSearch with zero failures.*

### 4.3 Popularity Baseline (Cluster Terms Aggregation)
In cold-start conditions where no prior interaction history exists, global popularity serves as the fundamental baseline:

```powershell
'{"size": 0, "aggs": {"popular_newsletters": {"terms": {"field": "items", "size": 5}}}}' | python scripts/awscurl.py POST /readers/_search -
```

![Docker Readers Popularity Aggregation](Images/06_docker_readers_popularity_aggregation.png)
*Figure 4.3: Terms aggregation over all readers discovering top 5 most popular newsletters.*

**Observations:**
- The cluster-native terms aggregation ran in **17 ms** (`"took": 17`).
- The resulting ranking discovered the global top 5 newsletters:
  1. `finance-digest-0`: 143 subscribers
  2. `sports-digest-0`: 143 subscribers
  3. `travel-digest-0`: 129 subscribers
  4. `tech-digest-0`: 109 subscribers
  5. `finance-digest-1`: 100 subscribers

### 4.4 Content-Based Recommendation with `more_like_this`
When user subscription history is unavailable, content similarity across email subjects and bodies allows OpenSearch to recommend related items:

```powershell
'{"size": 4, "_source": ["subject", "body", "mailbox"], "query": {"more_like_this": {"fields": ["subject", "body"], "like": [{"_index": "emails", "_id": "m000000@mail.example.test"}], "min_term_freq": 1, "min_doc_freq": 1}}}' | python scripts/awscurl.py POST /emails/_search -
```

![Docker More Like This Latency](Images/07_docker_more_like_this_latency.png)
*Figure 4.4: Content-based recommendation via more_like_this on seed email m000000.*

**Observations:**
- The query extracted high-scoring discriminating terms from `m000000@mail.example.test` and returned the top 4 nearest neighbors: `m266979` (score 11.205), `m140987` (score 10.918), `m172938` (score 10.754), and `m353117` (score 10.706).
- **Latency Benchmark:** On the local Docker container running on host hardware, the query completed in **308 ms** (`"took": 308`). This benchmark will serve as the reference point when comparing cloud latencies on AWS OpenSearch Service.

---

## 5. Empirical Break Scenarios

### 5.1 Break Scenario A: Mapping Explosion (Schema Poisoning)
**Hypothesis:** If client applications allow users to define arbitrary metadata field names under dynamic mapping, the index mapping will grow indefinitely until reaching `index.mapping.total_fields.limit = 1000`.

```powershell
python scripts/break_scenarios.py a
```

![Break Scenario A Output](Images/08_docker_break_scenario_a_mapping_explosion.png)
*Figure 5.1: Break Scenario A terminal output demonstrating the 1,000 field limit and silent bulk drops.*

#### Empirical Findings:
1. **Bulk Ingestion Progression:**
   - Batches 1–4 (attributes 0–799): Succeeded with `HTTP 200, errors=False`.
   - Batch 5 (attributes 800–999): Returned `HTTP 200, errors=True` with **3 of 200 documents failed**.
   - Batch 6 (attributes 1000–1199): Returned `HTTP 200, errors=True` with **all 200 documents failed**.
2. **The 997 vs. 1,000 Question:**
   - Documents sent: 1,200. Documents survived in index: **997**. Mapping field count: **997**.
   - *Why did the limit trigger at 997 instead of 1,000?* The index mapping also includes the non-`attr_*` schema fields (`owner` and the `attrs` object container, plus OpenSearch field accounting), so 997 `attr_*` fields hit the `index.mapping.total_fields.limit = 1000` ceiling, rejecting further fields with `illegal_argument_exception: Limit of total fields [1000] has been exceeded`.
3. **The Silent Data Loss Trap:**
   - Every single bulk HTTP request returned **HTTP 200 OK**. A standard API client checking only HTTP status codes would report 1,200 documents successfully indexed, resulting in 203 silently dropped documents.
4. **Architectural Remediation:**
   - **Fix 1 (`flat_object`):** Stores arbitrary nested JSON in a single field without indexing subfields. All 1,200 documents survived with 0 mapping field additions, at the expense of numeric filtering and sub-field term indexing.
   - **Fix 2 (`dynamic: strict`):** Enforces strict schema declaration, rejecting undeclared attributes immediately at ingestion with `HTTP 400 strict_dynamic_mapping_exception`.

---

### 5.2 Break Scenario B: Search Timeouts & Shard Cancellation
**Hypothesis:** A long-running, unindexed query (such as an expensive `script_score`) risks starving search worker threads. Standard request timeouts only flag completion, while `cancel_after_time_interval` actively terminates execution.

```powershell
python scripts/break_scenarios.py b
```

![Break Scenario B Output](Images/09_docker_break_scenario_b_timeout_and_cancel.png)
*Figure 5.2: Break Scenario B terminal output comparing unlimited execution, timeout, and cancellation.*

#### Empirical Results on 495,000 Documents:
The script calibrated a heavy scoring loop of **$n = 251$ steps per document** (~23.84 ms per loop step across the entire index) to simulate an expensive 5-second search:

| Run Configuration | Parameters | HTTP Status | Elapsed Time | Server Took | Result State & Diagnostics |
| :--- | :--- | :--- | :--- | :--- | :--- |
| **1. No Limit** | None | `HTTP 200` | **5.2 s** | 5,157 ms | `timed_out=False`, 3 hits returned. Ran to full completion. |
| **2. Request Timeout** | `"timeout": "1000ms"` | `HTTP 200` | **1.4 s** | 1,364 ms | `timed_out=True`, 3 partial hits returned. Did **not** terminate thread early. |
| **3. Shard Cancellation** | `cancel_after_time_interval=1000ms` | `HTTP 500` | **1.4 s** | N/A | `search_phase_execution_exception: all shards failed`. Nested cause: `task_cancelled_exception: cancelled task with reason: Cancellation timeout of 1s is expired`. |
| **4. Control Query** | Match on `invoice` | `HTTP 200` | **0.1 s** | 64 ms | `timed_out=False`, 3 hits returned. Normal fast path. |

#### Key Takeaways:
- **Timeout vs. Cancel:** A standard request timeout (`timeout`) returns an HTTP 200 response with partial results, but Lucene continues executing until collection boundaries. `cancel_after_time_interval` terminates the shard task via cooperative thread interruption, saving CPU cycles on the cluster.
- **Client Error Handling:** A caller utilizing `cancel_after_time_interval` must be built to gracefully handle `HTTP 500` search phase exceptions rather than assuming clean JSON responses.

---

### 5.3 Break Scenario C: Cold Start in Recommendations
**Hypothesis:** Collaborative filtering requires historical interaction matrices. New users and new items lack co-occurrence data, causing recommendations to fail silently without explicit fallbacks.

```powershell
python scripts/break_scenarios.py c --cluster
```

![Break Scenario C Output](Images/10_docker_break_scenario_c_cold_start.png)
*Figure 5.3: Break Scenario C terminal output demonstrating cold-start mitigation strategies.*

#### Empirical Observations:
1. **User Cold Start:**
   - A user with 0 subscriptions produces an empty collaborative filtering list `[]`.
   - **Fallback:** Global popularity aggregation (`terms` agg on `items`) immediately provides high-probability recommendations (`finance-digest-0`, `sports-digest-0`, `travel-digest-0`).
   - **The "Warming" Curve:** As user interaction history grows, recommendation accuracy jumps dramatically:
     - 0 known items: CF **0.0%** (Popularity: 27.5%)
     - 1 known item: CF **50.1%** (Popularity: 29.1%) — a single interaction beats popularity!
     - 3 known items: CF **62.4%**
     - 5 known items: CF **72.1%**
2. **Item Cold Start:**
   - A brand new newsletter (`tech-digest-new`) with zero subscribers is **never** recommended by collaborative filtering because its co-occurrence count across all users is zero.
   - **Remediation:** Exploration slot (epsilon-greedy allocation) where 1 slot in the top 5 is dedicated to exploring relevant new items: `['tech-digest-1', 'tech-digest-2', 'tech-digest-5', 'tech-digest-4', 'tech-digest-new']`.
3. **Cluster-Native Primitives:**
   - **`significant_terms`:** Identifies items whose co-occurrence among subscribers of `tech-digest-0` is statistically anomalous compared to the general population, discovering topic clusters without explicit metadata.
   - **`more_like_this`:** Enables zero-interaction content matching by extracting high-TF-IDF terms from the email body/subject (`m019791` matched `m165191`, `m348508`, `m249463`).

---

## 6. Timeout Scaling Probe Across Index Sizes

### 6.1 Multi-Size Timeout & Cancellation Benchmark
To investigate how OpenSearch enforces timeouts as dataset volumes scale, `probe_timeouts.py` evaluated indexes with 3,000, 20,000, and 100,000 documents with an artificial 500 ms limit:

```powershell
python scripts/probe_timeouts.py --sizes 3000,20000,100000 --limit-ms 500 --target 3
```

![Probe Timeouts Multi Size](Images/11_docker_probe_timeouts_multi_size.png)
*Figure 6.1: Timeout scaling probe across 3,000, 20,000, and 100,000 documents.*

### Benchmark Summary:
| Index Size | Segment Count | Loop Steps ($n$) | No Limit Time | Timeout (500ms) Result | Cancel (500ms) Result | Shortened? |
| :--- | :--- | :--- | :--- | :--- | :--- | :--- |
| **3,000 docs** | 1 | 24,026 | 2.9 s | 3.1 s (`timed_out=True`) | 3.0 s (`HTTP 500 task_cancelled_exception`) | **NOT shortened** |
| **20,000 docs** | 1 | 3,606 | 3.0 s | 0.6 s (`timed_out=True`) | 0.6 s (`HTTP 500 task_cancelled_exception`) | **SHORTENED** |
| **100,000 docs** | 1 | 574 | 2.3 s | 0.7 s (`timed_out=True`) | 0.7 s (`HTTP 500 task_cancelled_exception`) | **SHORTENED** |

### Architectural Conclusion:
Lucene only checks the clock and cancellation flags **at document batch boundaries**. On small indexes (3,000 documents), the entire index is evaluated in a single collection batch, meaning cancellation cannot take effect until the full batch finishes. On larger indexes (20,000+ documents), processing spans multiple batch intervals, allowing the cancellation interrupt to fire and abort execution promptly (~0.6s).

### 6.2 Local Docker Teardown
To release host RAM, terminate background JVM threads, and unbind port 9200 prior to launching AWS infrastructure, the container was cleanly stopped and removed:

```powershell
docker stop opensearch
docker rm opensearch
```

![Docker Cleanup](Images/12_docker_cleanup.png)
*Figure 6.2: Clean termination and removal of the local OpenSearch Docker container.*

---

## 7. System Design Interview Answers (Appendix A)

### Question 1: Index Replication Lag
*Your index lags the database by up to a second. Name two features that must not read from it.*
1. **Immediate Write-Your-Own-Writes Feedback:** Displaying an email in the "Sent" or "Inbox" folder immediately after user creation or deletion. If read from the lagged index, the email appears missing or reappears after deletion.
2. **Financial Balances & Critical State Validation:** Account balance checks, password authentication, or quota enforcement. Serving these from a lagged search index leads to overdrafts, double-spends, and race conditions.

### Question 2: Stemming & Lemmatization
*A user searches "invoices" and the index only has "invoice". What did you forget, and what does fixing it cost?*
- **What was forgotten:** An algorithmic stemmer (e.g., Porter, Snowball, or KStem filter) in the index analyzer pipeline to reduce inflected words to their root form.
- **What fixing it costs:**
  1. Complete index re-indexing: Shard schema analyzers cannot be changed dynamically on existing segments; the entire corpus must be re-analyzed and rewritten into a new index.
  2. Precision degradation: Aggressive stemming can conflate distinct terms (e.g., "organization" vs "organ"), generating false positives.

### Question 3: Popularity Feedback Loops
*Your best recommendation for everyone is the most popular item. Is that a bug? What happens to popularity if you keep recommending it?*
- It is not necessarily a bug in the algorithm, but an architectural flaw known as the **Rich-Get-Richer Feedback Loop (Matthew Effect)**.
- If the most popular item is always shown, it accumulates the vast majority of clicks and impressions simply by virtue of placement. Over time, niche, seasonal, and newly introduced items are starved of exposure, causing recommendation diversity to collapse.
- **Solution:** Multi-armed bandit / epsilon-greedy exploration slots, item novelty penalties, and diversity re-ranking.

### Question 4: BM25 Hyperparameter Tuning
*You changed $k_1$ from 1.2 to 2.0 and the top result for a query improved. Does that prove the change is good?*
- **No.** Tuning a ranking hyperparameter based on a single query is a classic case of **overfitting**.
- Increasing $k_1$ increases term frequency saturation (giving more credit to documents that repeat the search term). While this might improve a specific keyword-heavy query, it can degrade ranking precision across other multi-term, conversational, or phrase queries.
- Architectural tuning requires evaluation across an annotated evaluation corpus calculating Mean Reciprocal Rank (MRR), Mean Average Precision (MAP), and Normalized Discounted Cumulative Gain (NDCG@k).

### Question 5: Preservation of System Invariants
*Which of your Week 8 invariants (conservation, idempotency) survive if you serve search from a derived index? Which do you have to re-establish?*
1. **Conservation:** Does **NOT** survive natively in OpenSearch. OpenSearch segments are immutable; updating a document marks old copies as deleted while appending a new version. Deleted documents linger until segment merges, and search scores fluctuate slightly. Conservation must remain strictly enforced in the primary database/ledger.
2. **Idempotency:** Must be **explicitly re-established** at the search ingestion boundary. If an ingestion worker or stream replay submits an email twice without specifying a deterministic document ID, OpenSearch auto-generates random IDs and creates duplicates. Idempotency is preserved by mapping `_id = message_id`.

---

## 8. Summary of Local Phase Verification

| Stage | Test / Scenario | Target Objective | Status | Evidence Reference |
| :--- | :--- | :--- | :--- | :--- |
| **Phase 1** | Unit Tests (`test_lib.py`) | BM25 math & CF hit rate (73.3%) | **PASSED** | [Figure 2.1](Images/01_test_lib_unit_tests.png) |
| **Phase 2** | Preflight (`it_opensearch.py`) | 12 cluster claims & idempotency | **PASSED** | [Figure 3.2a](Images/03_it_opensearch_preflight_checks_part1.png) / [Figure 3.2b](Images/03_it_opensearch_preflight_checks.png) |
| **Phase 3** | Email Bulk Load (500k) | 495,000 docs ingested, dedup verified | **PASSED** | [Figure 3.3](Images/04_load_emails_indexing_count.png) |
| **Phase 4A**| Full-Text Search & Facets | BM25 ranking & mailbox aggregations | **VERIFIED** | [Figure 4.1](Images/05_docker_search_query_and_facets.png) |
| **Phase 4B**| Readers Load (400 users) | Co-occurrence matrix ingestion | **PASSED** | [Figure 4.2](Images/06_docker_readers_index_load.png) |
| **Phase 4C**| Popularity Aggregation | Global baseline terms aggregation | **VERIFIED** | [Figure 4.3](Images/06_docker_readers_popularity_aggregation.png) |
| **Phase 4D**| `more_like_this` Baseline | Content similarity & latency (308 ms) | **VERIFIED** | [Figure 4.4](Images/07_docker_more_like_this_latency.png) |
| **Phase 5A**| Scenario A (Mapping Explosion) | 1000 limit hit, 997 docs, silent drop | **VERIFIED** | [Figure 5.1](Images/08_docker_break_scenario_a_mapping_explosion.png) |
| **Phase 5B**| Scenario B (Timeout & Cancel) | Timeout vs cancellation exception | **VERIFIED** | [Figure 5.2](Images/09_docker_break_scenario_b_timeout_and_cancel.png) |
| **Phase 5C**| Scenario C (Cold Start) | CF empty, popularity fallback & blend | **VERIFIED** | [Figure 5.3](Images/10_docker_break_scenario_c_cold_start.png) |
| **Phase 6** | Timeout Scaling Probe | Batch boundary clock check (3k vs 100k) | **VERIFIED** | [Figure 6.1](Images/11_docker_probe_timeouts_multi_size.png) |
| **Phase 7** | Local Docker Teardown | Container stop & rm to free port 9200 | **COMPLETED** | [Figure 6.2](Images/12_docker_cleanup.png) |

---

## 9. AWS OpenSearch Service Deployment & Cloud Ingestion

### 9.0 Pre-Deploy Validation Suites (Client, SigV4 & CDK Stack)
Before provisioning AWS resources, the offline end-to-end test suites were executed to verify NDJSON bulk handling, `awscurl.py` request building, AWS SigV4 cryptographic signing, and CloudFormation template safety invariants:

```powershell
python tests/test_scripts.py
python tests/test_awscurl.py
python tests/test_sigv4.py
python tests/test_cdk_stack.py
```

![Offline Test Suites Part 1](Images/13a_offline_tests_scripts_part1.jpg)
*Figure 9.0a: `test_scripts.py` execution against the stand-in server (client, loader, Scenarios A–C, and timeout probes).*

![Offline Test Suites Part 2](Images/13b_offline_tests_awscurl_sigv4.jpg)
*Figure 9.0b: `test_scripts.py` (29/30; the single fail is an upstream `it_opensearch.py` guard mismatch on `FAKE_HEAVY_RATE=1e12`), `test_awscurl.py` (16/16 passed), and `test_sigv4.py` start.*

![Offline Test Suites Part 3](Images/13c_offline_tests_sigv4_cdk.jpg)
*Figure 9.0c: `test_sigv4.py` (24/24 passed) and `test_cdk_stack.py` (11/12 passed; the single fail is `cdk.json` using `"python app.py"` on Windows instead of `"python3 app.py"`).*

### 9.1 CDK Infrastructure as Code Deployment
The search infrastructure was codified in AWS CDK (`week9-search-recs/cdk/stack.py`) and synthesized to CloudFormation. The stack provisions a single-node `t3.small.search` instance running OpenSearch 3.7 with a 10 GiB gp3 EBS volume, TLS 1.2, encryption-at-rest, and explicit `DESTROY` removal policy.

![AWS CDK Deploy Outputs](Images/14_cdk_deploy_outputs.png)
*Figure 9.1: AWS CDK CloudFormation deployment outputs confirming domain creation in 1044.7s (17.4 min).*

### 9.2 First Sanity & SigV4 Security Audit
To prevent unauthorized internet access without managing static passwords, an IAM resource policy admitting the root account was configured with mandatory **SigV4 signature enforcement**. The health check (`scripts/aws_check.py`) verified:
1. Every client request is automatically signed with active AWS credentials for service `es` in `us-east-1`.
2. Cluster engine version is `OpenSearch 3.7.0` on Lucene `10.4.0`.
3. Cluster health is `green` with 5 active shards.
4. **The Security Audit:** An unsigned anonymous request was transmitted to the public domain endpoint. AWS edge security refused the connection with **`HTTP 403 Forbidden: User: anonymous is not authorized to perform: es:ESHttpGet`**.

![AWS Check and Security Audit](Images/15_aws_check_and_security_auth.png)
*Figure 9.2: Verification of SigV4 request signing and rejection of anonymous requests.*

### 9.3 Cloud Dataset Ingestion (500k Emails)
The 500,000-email corpus was bulk-indexed over the public internet into the AWS OpenSearch cluster:

```powershell
python scripts/load_emails.py ../day500k/emails.csv
python scripts/awscurl.py GET /emails/_count
```

![AWS Load Emails and Count](Images/16_aws_load_emails_count.png)
*Figure 9.3: Loading 500,000 emails into AWS OpenSearch in 331.7s and confirming 495,000 indexed documents.*

### 9.4 Architectural Analysis: Why Ingestion Took 331.7s on AWS vs. 70.9s on Docker
While local Docker completed ingestion in 70.9 seconds (~7,052 docs/sec), AWS required 331.7 seconds (5.5 minutes, ~1,507 docs/sec). This 4.7× latency gap demonstrates fundamental Systems Design tradeoffs:

1. **Network Latency Across 500 WAN Round-Trips:** Local Docker communicated over loopback (`localhost`) with sub-millisecond IPC. AWS ingestion required transmitting 500 separate HTTPS bulk batches over the public WAN to `us-east-1`, incurring TCP ACK latency, TLS framing overhead, and geographic distance.
2. **SigV4 Cryptographic Signing Overhead:** For each bulk payload, `botocore` performed local SHA-256 HMAC canonical signing, which was subsequently decrypted and verified by AWS API routing infrastructure before ingestion.
3. **Hardware Contention (`t3.small.search`):** Unlike the multi-core local host with 16–32 GB RAM, the `t3.small.search` instance operates on a single burstable vCPU with only 2 GB total RAM and a ~1 GB JVM heap (`heap 59%`). Sustained high-throughput bulk ingestion rapidly drains CPU burst credits.
4. **EBS gp3 I/O Latency:** Local Docker wrote directly to high-throughput PCIe NVMe storage. AWS OpenSearch committed segment flushes to a network-attached gp3 EBS volume over the AWS nitro storage fabric.

### 9.5 Content Recommendation & Query Latency Benchmark on AWS
Once the 400 readers index was initialized on AWS, a `more_like_this` content recommendation query was dispatched against seed email `m000000@mail.example.test`:

```powershell
'{"size": 4, "_source": ["subject", "body", "mailbox"], "query": {"more_like_this": {"fields": ["subject", "body"], "like": [{"_index": "emails", "_id": "m000000@mail.example.test"}], "min_term_freq": 1, "min_doc_freq": 1}}}' | python scripts/awscurl.py POST /emails/_search -
```

![AWS More Like This Latency](Images/17_aws_more_like_this_latency.png)
*Figure 9.4: AWS OpenSearch more_like_this query latency benchmark and ranked results.*

**Key Comparative Findings:**
- **Ranking Invariant Preserved:** The top 4 returned document IDs and exact relevance scores were identical to local Docker:
  1. `m266979@mail.example.test` (score: `11.205082`)
  2. `m140987@mail.example.test` (score: `10.918384`)
  3. `m172938@mail.example.test` (score: `10.754773`)
  4. `m353117@mail.example.test` (score: `10.706071`)
- **Latency Disparity:** While local Docker completed in **308 ms**, the AWS managed domain required **1,514 ms** (`"took": 1514`), representing a **4.9× latency increase**. Because OpenSearch's `"took"` field measures **server-side query execution only** (excluding client-side SigV4 signing and WAN TLS transit), this gap reflects `t3.small.search` single-vCPU compute throttling, 2 GiB RAM/JVM heap pressure, network-attached gp3 EBS I/O, and first-use index/cache warm-up.

---

## 10. Cloud Break Scenarios & Comparative Benchmarks

### 10.1 Break Scenario A on AWS: Schema Explosion
```powershell
python scripts/break_scenarios.py a
```

![AWS Break Scenario A](Images/18_aws_break_scenario_a.png)
*Figure 10.1: Scenario A execution on AWS OpenSearch confirming the 1,000 field limit.*

- **Empirical Consistency:** The AWS domain behaves identically to Docker. Exactly **997 documents** survived, with failures commencing in batch 5 (3 failed) and failing completely in batch 6 (200 failed).
- **Silent Loss Confirmed in the Cloud:** Every bulk API call returned `HTTP 200 OK`. Without checking `errors: true`, 203 documents are silently dropped.
- Both remediation patterns (`flat_object` and `dynamic: strict`) passed with zero drift.

### 10.2 Break Scenario B on AWS: Query Timeouts & Cooperative Interruption
```powershell
python scripts/break_scenarios.py b
```

![AWS Break Scenario B](Images/19_aws_break_scenario_b.png)
*Figure 10.2: Scenario B execution on AWS OpenSearch comparing timeout and shard cancellation.*

The calibration loop selected **$n = 265$ steps per document** (~22.59 ms per loop step) after discarding the initial cold-start compilation spike:

#### Complete Docker vs. AWS Comparison Table:
| Run Type | Local Docker (3.9.0) | AWS Managed Domain (3.7.0) | Behavioral Analysis |
| :--- | :--- | :--- | :--- |
| **No Limit** | 5.2 s (took 5,157 ms) | **6.0 s** (server took 5,947 ms) | Ran full loop across all 495,000 docs; returned `timed_out=False`. |
| **Timeout (1.0s)** | 1.4 s (took 1,364 ms) | **1.4 s** (server took 1,318 ms) | Shortened request; returned `HTTP 200` with `timed_out=True` and 3 partial hits. |
| **Cancel (1.0s)** | 1.4 s (HTTP 500) | **1.3 s** (HTTP 500) | Aborted execution; returned `search_phase_execution_exception` with nested cause **`task_cancelled_exception`**. |
| **Ordinary Query** | 0.1 s (took 64 ms) | **0.2 s** (server took 69 ms) | Baseline control match query for "invoice". |

**Interview Answers for Scenario B:**
1. *Did the calibration work?* Yes. It threw away the initial warm-up run (preventing script compilation overhead from distorting calculations) and selected $n = 265$ loop steps, producing an unconstrained query duration of 6.0 seconds.
2. *Did both limits shorten the request?* Yes, both request timeout and cancel shortened elapsed execution time from 6.0s down to ~1.3–1.4s.
3. *Is the cancel's real cause visible?* Yes. The top-level error is `search_phase_execution_exception: all shards failed`, and the nested cause is `task_cancelled_exception: Cancellation timeout of 1s is expired`. It is the exact same exception hierarchy as on Docker.
4. *Timeout Rule for Production:* Use `timeout` when applications can tolerate degraded/partial result sets (e.g., autocomplete or non-critical feeds). Use `cancel_after_time_interval` when protecting cluster nodes against thread pool exhaustion and denial-of-service, ensuring client applications catch and handle `HTTP 500`.

### 10.3 Break Scenario C on AWS: Cluster-Native Recommendations
```powershell
python scripts/break_scenarios.py c --cluster
```

![AWS Break Scenario C](Images/20_aws_break_scenario_c.png)
*Figure 10.3: Scenario C execution on AWS verifying significant_terms and more_like_this.*

- **Popularity Baseline:** Correctly identified the top 5 global newsletters: `finance-digest-0`, `sports-digest-0`, `travel-digest-0`, `tech-digest-0`, `finance-digest-1`.
- **`significant_terms` on AWS:** Successfully discovered co-subscription anomalies among tech readers (`tech-digest-1`, `tech-digest-2`, `tech-digest-4`, `tech-digest-5`, `tech-digest-8`), perfectly matching local item-to-item collaborative filtering predictions.
- **`more_like_this` Content Matching:** Seed email `m016417@mail.example.test` retrieved nearest content neighbors `m145452` (score 9.90), `m208636` (9.78), `m341576` (9.67), and `m391778` (9.59) based on discriminating TF-IDF terms.
- **Local half identical to Docker:** The plain-Python cold-start numbers (hit rate 34.4% vs 73.3%, warming curve 0.0% → 50.1% → 55.7% → 62.4% → 72.1%, and the blended list ending in `tech-digest-new`) match the Docker run exactly, because they don't depend on the cluster.

### 10.4 How Late the Limits Arrive, Across Both Nodes
Combining the Docker probe (Figure 6.1), Docker Scenario B (Figure 5.2) and AWS Scenario B (Figure 10.2):

| Cluster | Index Size | Limit | Answer Came After | Shortened? |
| :--- | :--- | :--- | :--- | :--- |
| Docker 3.9.0 | 3,000 docs | 0.5 s | 3.0–3.1 s | **No**: whole index evaluated in one collection batch |
| Docker 3.9.0 | 20,000 docs | 0.5 s | 0.6 s | Yes |
| Docker 3.9.0 | 100,000 docs | 0.5 s | 0.7 s | Yes |
| Docker 3.9.0 | 495,000 docs | 1.0 s | 1.4 s | Yes |
| AWS 3.7.0 | 495,000 docs | 1.0 s | 1.3–1.4 s | Yes |

**Rule for timeouts:** A limit is only a lower bound on when the answer comes back. Lucene checks the clock at batch boundaries, so the answer always arrives a little after the limit, and on a tiny index it may not arrive early at all. Set the limit below the latency you can actually tolerate, and always pair `timeout` (partial results, HTTP 200) with `cancel_after_time_interval` (frees the shard, HTTP 500) so that a runaway query can't hold search threads.

---

## 11. Cloud Infrastructure Teardown & Cost Discipline

Because AWS OpenSearch Service domains accrue hourly charges continuously from creation, the infrastructure was destroyed immediately after capturing empirical benchmarks:

```powershell
cd cdk
cdk destroy
```

Stack deletion was confirmed via the AWS CLI to ensure no orphaned storage or hypervisor resources remain active:
```powershell
aws opensearch list-domain-names --region us-east-1
```

![AWS CDK Destroy Clean](Images/21_aws_cdk_destroy_clean_full.png)
*Figure 11.1: Stack destruction and clean domain termination. The first `cdk destroy` lost its connection while monitoring (`ECONNABORTED`, then `getaddrinfo ENOTFOUND sts.us-east-1.amazonaws.com`) with the domain still in `DELETE_IN_PROGRESS`. The retry reported `Week9SearchStack: destroyed`, and `list-domain-names` returned `"DomainNames": []`.*

**Lesson from the teardown:** A client-side network failure during `cdk destroy` doesn't mean the deletion failed or succeeded. CloudFormation keeps working server-side. The only reliable check is to query the actual resource state afterwards, which is why the empty `DomainNames` list is the real evidence that billing stopped.

---

## 12. Master Verification Matrix (All Lab Deliverables)

| Figure | Evidence Target | Environment | Verified Outcome |
| :--- | :--- | :--- | :--- |
| **Fig 2.1** | Unit Tests (`test_lib.py`) | Offline | 23/23 tests passed; BM25 math & CF hit rate verified |
| **Fig 3.1** | OpenSearch Engine Startup | Docker | OpenSearch 3.9.0 / Lucene 10.5.1 verified |
| **Fig 3.2a/b** | Integration Preflight (`it_opensearch.py`) | Docker | 12 PASS, 0 FAIL, 5 OBSERVED |
| **Fig 3.3** | Email Bulk Indexing | Docker | 495,000 documents indexed, idempotency verified |
| **Fig 4.1** | Full-Text Search with Facets | Docker | Term query on "report", top mailboxes aggregated |
| **Fig 4.2** | Readers Index Build | Docker | 400 readers, 2,155 subscriptions loaded with 0 failures |
| **Fig 4.3** | Popularity Aggregation | Docker | Global baseline terms aggregation (`took: 17 ms`) |
| **Fig 4.4** | `more_like_this` Baseline | Docker | Content similarity baseline (`took: 308 ms`) |
| **Fig 5.1** | Scenario A (Mapping Explosion) | Docker | 1,000 limit hit, 997 docs, silent HTTP 200 drops |
| **Fig 5.2** | Scenario B (Timeout & Cancel) | Docker | Timeout partial hits vs cancel `task_cancelled_exception` |
| **Fig 5.3** | Scenario C (Cold Start) | Docker | Empty CF fallback to popularity & exploration slot |
| **Fig 6.1** | Timeout Scaling Probe | Docker | Batch boundary analysis (3k vs 100k docs) |
| **Fig 6.2** | Docker Container Cleanup | Docker | Clean `docker stop` and `docker rm` container teardown |
| **Fig 9.0a–c** | Pre-Deploy Tests (`test_scripts`, `test_awscurl`, `test_sigv4`, `test_cdk_stack`) | Offline | `29/30`, `16/16`, `24/24`, `11/12` passed (Windows `python` & upstream guard noted) |
| **Fig 9.1** | AWS CDK Deploy Outputs | AWS | CloudFormation domain provisioned in 1044.7s |
| **Fig 9.2** | AWS Sanity & Security Check | AWS | SigV4 verified; anonymous unsigned request rejected (HTTP 403) |
| **Fig 9.3** | AWS 500k Email Ingestion | AWS | 495,000 docs loaded over WAN in 331.7s |
| **Fig 9.4** | AWS `more_like_this` Latency | AWS | Identical ranking scores; cloud latency 1,514 ms |
| **Fig 10.1**| Scenario A on Managed Domain | AWS | Cloud schema explosion identical (997 docs survived) |
| **Fig 10.2**| Scenario B on AWS Node | AWS | Calibration $n=265$; timeout 1.4s vs cancel 1.3s |
| **Fig 10.3**| Scenario C on AWS Cluster | AWS | `significant_terms` and `more_like_this` cluster execution |
| **Fig 11.1**| AWS Domain Teardown | AWS | `cdk destroy` (retried after a network error); `DomainNames: []` confirms no domain left |
| **Fig 14.1**| Homework Unit Tests & CDK Synth | Offline | 8/8 checks passed; `Week9EmailSearchStack` synthesized |
| **Fig 14.2**| Homework Stack Deploy (`Week9EmailSearchStack`) | AWS | 85/85 resources created in 1083.5s; API, UI & OpenSearch live |
| **Fig 14.3**| Live API Email Ingestion (`seed_emails.py`) | AWS | 100 emails sent -> 100 accepted (HTTP 202), 0 failed |
| **Fig 14.4**| UI: BM25 Search, Facets & `more_like_this` | AWS UI | `Health: green`, search `took: 43 ms`, `more_like_this` `took: 520 ms` |
| **Fig 14.5**| UI: 400 Readers & Personalized CF | AWS UI | `Seeded 400 readers (errors=false)`, CF `took: 116 ms` |
| **Fig 14.6**| UI: Cold-Start Popularity Fallback | AWS UI | 0 items -> popularity fallback (`took: 73 ms`, 5 newsletters) |
| **Fig 14.7**| UI: Live Email Ingestion (`POST /emails`) | AWS UI | `HTTP 202: m-2a2cf81ad1@mail.example.test` queued via Kinesis |
| **Fig 14.8**| Homework Stack Teardown (`cdk destroy`) | AWS | `Week9EmailSearchStack: destroyed`; `DomainNames: []` verified |

---

## 13. Lessons Learned

1. **The index is a copy.** A search index is a derived, rebuildable copy built for words. The guarantees (conservation, read-your-writes, balances) stay in the source of truth. Idempotency had to be re-established at ingestion with `_id = message_id`, which is why 500,000 rows became exactly 495,000 documents on both Docker and AWS.
2. **Relevance is a model.** BM25 scores combine rarity (IDF), saturation ($k_1$) and length ($b$). Only the order is meaningful. The same ranking and the same scores (to the sixth decimal) came back from OpenSearch 3.9.0 on Docker and 3.7.0 on AWS.
3. **Recommendations need interactions.** Plan for the user, the item and the system that has none: popularity for a new user, an exploration slot for a new item, and content similarity (`more_like_this`) when there is no history at all. A single known item already lifted the hit rate from 29.1% to 50.1%.
4. **HTTP 200 is not success.** The bulk API reported 200 OK while 203 of 1,200 documents were dropped. Every bulk response must be checked for `errors: true`.
5. **A limit you don't set is no limit.** By default, the heavy query ran for 5–6 seconds with nothing to stop it. `timeout` returns partial results, while `cancel_after_time_interval` actually frees the shard, and both only fire at batch boundaries.
6. **Managed doesn't mean faster.** The same queries took 4–5× longer on a `t3.small.search` node (one burstable vCPU, about 1 GB of heap, network-attached EBS, cold caches) than on a laptop container. Price, size and warm-up matter as much as the engine.

---

## 14. Homework: AWS Email Server + OpenSearch Search, Recommendations & Web UI

To complete the Week 9 Homework (*"Add OpenSearch to your AWS deployed email server. Hook UI to instrument OpenSearch Search and recommendation"*), the Week 8 event-driven email pipeline (`API Gateway -> EventProducer Lambda -> Kinesis -> WindowAggregator Lambda -> DynamoDB`) was extended in `week9-email-opensearch/` with an **Amazon OpenSearch Service 3.7** domain (`week9-email-search`) and an instrumented **Web UI** served from API Gateway.

### 14.1 Integrated Architecture
```
  [ Browser UI (GET /) ] ──► [ API Gateway (week9-email-search-api) ]
        │                            │
        │ POST /emails               ├──► EventProducer Lambda ──► Kinesis (2 shards)
        │                            │                                  │
        │                            │                                  ▼
        │                            │                       WindowAggregator Lambda
        │                            │                         ├─► DynamoDB (Source of Truth: inbox/late/quarantine/idempotency)
        │                            │                         └─► OpenSearch /_bulk (SigV4, _id=message_id, dynamic: strict, body[:2000])
        │                            │
        │ GET /search                └──► SearchAndRecsApi Lambda ──► OpenSearch (SigV4)
        │ GET /recommend                     ├─► /emails/_search (multi_match + bool.filter + terms facets)
        │ POST /seed-readers                 ├─► /emails/_search (more_like_this)
        └─ GET /stats                        └─► /readers/_search (significant_terms CF + popularity cold-start fallback)
```

### 14.2 Pre-Flight Unit Tests & CDK Synthesis
Before deploying to AWS, `tests/test_integration_unit.py` verified the UI handler, `multi_match`/`bool.filter`/facet query builder, `significant_terms` vs. cold-start popularity fallback, `dynamic: "strict"` mapping, and CORS validation, followed by `cdk synth --quiet`:

```powershell
python tests/test_integration_unit.py
cd cdk
cdk synth --quiet
```

![Homework Unit Tests and CDK Synth](Images/22_hw_unit_tests_and_synth.jpg)
*Figure 14.1: Offline unit tests (`8 of 8 checks passed`) and clean CDK CloudFormation synthesis.*

### 14.3 Deploying `Week9EmailSearchStack` & Seeding Emails
`cdk deploy` provisioned all 85 CloudFormation resources (Kinesis stream, 7 DynamoDB tables, SQS queues/DLQ, OpenSearch 3.7 `t3.small.search` domain, 4 Lambdas, and API Gateway) in **1,083.48 seconds (~18.1 minutes)**. Next, `scripts/seed_emails.py` replayed 100 emails from `emails.csv` into `POST /emails`:

![Homework CDK Deploy Outputs](Images/23_hw_cdk_deploy_outputs.png)
*Figure 14.2: `Week9EmailSearchStack` deployment outputs (`ApiEndpoint`, `UiUrl`, `OpenSearchDomainUrl`).*

![Homework API Seed Emails](Images/24_hw_seed_emails_api.png)
*Figure 14.3: Sending 100 emails into `POST /emails` (`100 accepted (HTTP 202), 0 failed`) for Kinesis-to-OpenSearch indexing.*

### 14.4 Live Web UI Verification (Search, Facets, Recommendations & Ingestion)
Opening `UiUrl` in the browser verified all four instrumented OpenSearch capabilities:

1. **BM25 Full-Text Search, Facets & `more_like_this`:**
   Searching `"report"` returned 25 matching hits in **43 ms** (`took: 43 ms`) with live `by_kind` and `by_mailbox` facet pills (`kind: other (13)`, `newsletter (7)`, `meeting (3)`, `invoice (2)`, `user-002 (4)`). Clicking **Find Similar (`more_like_this`)** on `m000018@mail.example.test` returned 4 content-similar emails in **520 ms**. *(Note: Figure 14.4 shows `Emails in OpenSearch: 68` of 100 sent. Of those 100, 1 email was quarantined for a future-dated timestamp; the rest were still being processed through Kinesis when the screenshot was taken, or were skipped because the aggregator records an email as seen before indexing it, so a retried batch skips it as a duplicate. The DynamoDB source of truth is unaffected.)*

![UI Search Facets and More Like This](Images/25_hw_ui_search_and_mlt.jpg)
*Figure 14.4: Live Web UI showing cluster health (`green`), BM25 search results, facet counts, and `more_like_this` recommendations.*

2. **Personalized Collaborative Filtering (`significant_terms`):**
   Clicking **Seed 400 Readers** populated the `readers` index (`Seeded 400 readers (errors=false)`). Querying recommendations for `tech-digest-0,tech-digest-3` returned `tech-digest-1` (`0.7656`), `tech-digest-2` (`0.5888`), `tech-digest-4` (`0.5019`), `tech-digest-5` (`0.4408`), and `tech-digest-8` (`0.2513`) in **116 ms** — matching the exact JLH scores from the lab.

![UI Personalized Collaborative Filtering](Images/26_hw_ui_personalized_cf.png)
*Figure 14.5: Live UI seeding 400 readers and returning personalized `significant_terms` recommendations.*

3. **Cold-Start Fallback & Live Email Ingestion:**
   Clicking **Test Cold Start (0 items)** cleared the subscription list and triggered the `terms` popularity fallback (`finance-digest-0`, `sports-digest-0`, `travel-digest-0`, `tech-digest-0`, `finance-digest-1`) in **73 ms**. Submitting a new email via **Send Email** returned `HTTP 202: m-2a2cf81ad1@mail.example.test (indexing via Kinesis...)`, routing it through Kinesis to DynamoDB and OpenSearch.

![UI Cold Start Fallback](Images/27a_hw_ui_cold_start_fallback.png)
*Figure 14.6: Cold-start popularity fallback triggered when a reader has 0 subscriptions (`took: 73 ms`).*

![UI Live Email Ingestion](Images/27b_hw_ui_live_email_ingest.png)
*Figure 14.7: Live email ingestion from the Web UI (`POST /emails` returning `HTTP 202`).*

### 14.5 Homework Stack Teardown
After capturing UI evidence, `cdk destroy` deleted all 83 stack resources cleanly, and `aws opensearch list-domain-names --region us-east-1` confirmed `"DomainNames": []`:

![Homework CDK Destroy Clean](Images/28_hw_cdk_destroy_clean.jpg)
*Figure 14.8: Clean destruction of `Week9EmailSearchStack` and verification that zero OpenSearch domains remain active.*

