# Slides: outline and speaker notes

The deck is https://claude.ai/artifact/4WF5BdquM9yVSa6Vu9gai5, a claude.ai
Slides artifact that is private to its owner until shared. It follows this
outline, and each slide's speaker notes hold its talk track.

Twelve slides, three of them live screens, for the 15-minute timing in
`DEMO_SCRIPT.md`.
- Numbers in brackets come from `load-test/results/numbers-aws.md` on the day.
  The deck shows the predicted values. After the calibration, replace them on
  slide 5 (capacity) and slide 12 (numbers for the TAs), and replace
  "[Presenter name]" on slide 1.
- Each live segment has a backup slide behind it, used only if the live part
  fails.

---

## 1. Title

**Design Claude: a chat service that never answers 5xx**

INFO 7375, Fall 2026. Qwen3.5-2B (Q4_K_M) on llama.cpp, deployed with AWS CDK.

Notes:
- The model is the easy part. The system around it is the project.
- Two claims, both shown live: overload ends in a fast 429, and a dead GPU ends
  in the CPU pool taking over. Neither ends in a 5xx.

---

## 2. Live: the chat app

**Screen:** the UI (`DEMO_SCRIPT.md`, segment 2).

Backup slide: the real model on the laptop answering with a table, with the
system panel open.

---

## 3. Architecture

**One CDK stack: CloudFront, two gateway tasks, a GPU pool and a CPU pool**

The diagram from the README.

Notes:
- CloudFront serves the UI from S3 and passes `/v1/*` to the public ALB.
- The gateways reach both pools through an internal ALB:
  - GPU pool: one g5.xlarge on ECS Managed Instances, 8 slots.
  - CPU pool: Fargate, 4 vCPU, 4 slots.
- DynamoDB keeps conversations and memory. Redis shares rate limits between the
  gateways. SQS feeds a Lambda for telemetry, with a dead-letter queue.
- `-c use_gpu=false` gives the class's CPU-only stack.

---

## 4. Every request has a planned ending

**Validate, budget, filter, fit, admit, queue, stream, settle**

| When… | The user gets… |
|---|---|
| Malformed or too big | 400 or 413, with the reason |
| Their token budget is spent | 429 rate_limited + Retry-After |
| No pool can finish it in time | 429 overloaded + Retry-After, at once |
| All slots busy, short wait | A place in line, with an estimate |
| A pool crashes mid-answer | The answer, restarted on the other pool |
| The deadline arrives | The text so far, never a 504 |
| No pool is reachable at all | 503 + Retry-After: both pools are down |

Notes:
- Each row is a test.
- The only 5xx left is a 503 + Retry-After when no pool exists at all, which
  needs both pools down at once.

---

## 5. The one formula, measured

**max sustainable rate = slots ÷ seconds per answer**

| Pool | Slots | s per 200-token answer, all busy | Answers/s |
|---|---:|---:|---:|
| GPU g5.xlarge | 8 | [4.1] | [1.94] |
| CPU Fargate | 4 | [27] | [0.15] |

Notes:
- This is Little's Law, the same rule as the Week 4 connection pool. One request
  holds one slot for its whole answer.
- Busy slots share one chip, so we measure with all of them busy. On the laptop,
  4 slots gave 1.7 times one slot, not 4 times.

---

## 6. Admission: refuse early, never time out

**Predict the wait and the service time in every pool; take the fastest; refuse at once if none fits**

Timeouts nest, so the gateway always answers first:

| Layer | Waits | Gateway answers by |
|---|---:|---:|
| CloudFront | 60 s | 50 s (JSON) |
| ALBs | 120 s | 100 s (JSON) |
| Upstream silence | | cut at 90 s |

Notes:
- Speeds are fitted online from llama-server's own timings, as `a + b × busy`.
- Before this design, the class's collapse test gave 12 × 504 on the laptop.
  After, 0.

---

## 7. Live: three times capacity

**Screen:** Artillery collapse in Terminal A, with the system panel beside it.

Backup slide, the local run on the final code:

| Test | Answered | 429 | 5xx |
|---|---:|---:|---:|
| Containment, 19 in 240 s | 19 | 0 | 0 |
| Collapse, 29 in 60 s | 16 | 13 | 0 |

Refusals took under 0.05 s.

---

## 8. Live: kill the GPU

**Screen:** `break_scenarios.py run G`, with the UI beside it.

Backup slide:
- The local bench: a GPU crash mid-answer.
- "Starting over on CPU…", then "Recovered".
- The panel showing the GPU Down and Failed (5xx) at 0.

---

## 9. Four security holes, found and closed

| Found | Fixed |
|---|---|
| `/debug/slots` showed other users' prompt sizes, settings and seeds | id, context size, busy only; `-c expose_debug=false` turns it off |
| A typed `<\|im_start\|>` became the real control token (measured: 1 token, not 7) | client text reaches the model as plain text |
| A prompt of digits cost several times its estimate (7 estimated, 37 real) | each answer settled with the real count; overruns charged |
| The UI's generated user IDs had 32 random bits | 128 random bits; Settings says to keep the ID private |

Notes: the first three came with the class code, and each of those fixes has a
test. The fourth was in our own UI. `DEFEND.md` has the details.

---

## 10. Engineering

**99 tests, run without AWS**

Notes:
- 71 Python tests:
  - the real gateway process against fake llama-servers, for every failure mode;
  - the CDK stack synthesized and checked: slot shares, nested timeouts, alarms,
    and the security groups;
  - the scripts.
- 28 UI tests: the Markdown renderer against attack strings.
- Lock files that pass `pip-audit`, a non-root gateway, and a strict CSP on the
  UI.

---

## 11. Cost, and production next

**About $1.40 an hour plus the Managed Instances fee; a 10-hour demo day is about $20**

Notes:
- The GPU is about 2.5 times cheaper per answer than the CPU pool, at 13 times the
  capacity. The CPU pool is cheap redundancy.
- Production next steps:
  - vLLM: paged KV cache and chunked prefill.
  - Autoscaling the GPU pool on queue depth.
  - A verified login (Cognito) in place of client-chosen user IDs.

---

## 12. Numbers for the TAs

| File | `duration` | `arrivalCount` | Expected |
|---|---:|---:|---|
| `load-test-containment.yml` | 240 | [250] | all 200 |
| `load-test.yml` | 60 | [375] | 200s up to capacity, the rest 429; no 5xx |

Notes:
- If your configuration takes `arrivalRate`, it must be a whole number in
  Artillery 2: [1/s] and [6/s].
- Then take questions.
