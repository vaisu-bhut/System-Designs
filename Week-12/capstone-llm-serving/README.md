# INFO7375 Capstone: LLM Serving ("Design Claude")

A Claude-style chat service for a small model (Qwen3.5-2B, Q4_K_M GGUF)
served by llama.cpp. A GPU pool does most of the work, a CPU pool takes the
overflow and the GPU's failures, and a gateway in front of both makes sure
that overload ends in a fast, polite refusal (429 with Retry-After) and
never in a load balancer timeout.

Presenting on 17 December from another machine? Start at
[Demo day from a fresh machine](#demo-day-from-a-fresh-machine).

## Architecture

```
 browser ── CloudFront (HTTPS) ──┬── S3: chat UI
                                 └── /v1/*, /metrics, /health ──┐
 Artillery / curl ────────────────────────────────────── Public ALB :80 (idle timeout 120 s)
                                                                │
                                          Gateway x2 (FastAPI on Fargate)
                               admission control, fair queue, failover, metrics
                                  │              │                 │
                              DynamoDB      ElastiCache Redis   SQS -> Lambda -> DLQ
                              history,      shared rate limits  usage metering,
                              memory        and cache           safety audit
                                  │
                       Internal ALB (idle timeout 120 s)
                  :8080 │                              │ :8081
     GPU pool: llama-server (CUDA)          CPU pool: llama-server
     ECS Managed Instances, g5.xlarge       Fargate, 4 vCPU (the fallback)
     A10G 24 GB, 8 slots                    4 slots
              └── ModelFetcher init container: S3 -> /models/model.gguf ──┘
```

With `-c use_gpu=false` there is only the CPU pool (no GPU quota needed).

## What the gateway does with each request

`POST /v1/chat`, in order. Every step has a planned answer for its failure.

| Step | On failure |
|---|---|
| Validate the request (roles, sizes, max_tokens cap) | 400 / 413 |
| Per-user token bucket (tokens, not requests) | 429 `rate_limited` + Retry-After |
| Input safety filter | 400 `blocked` |
| Load history and memory (DynamoDB) | continue without them |
| Fit the conversation into the context window: drop the oldest turns, keep room for the answer | 400 `context_length_exceeded` only if the newest message alone does not fit |
| Opt-in response cache, identical requests coalesced | |
| Admission: predict this request's wait and service time in every pool, pick the pool that finishes it first | 429 `overloaded` + Retry-After, at once |
| Wait in the gateway's fair queue (streaming clients see their position). Admission predicts from average speeds; when slow answers make the start slip, an admitted request keeps its place for up to `QUEUE_GRACE` (2) x `QUEUE_MAX_WAIT_S`, a JSON one only while it can still finish by its deadline | 429 only if no slot came even then |
| Stream from llama-server; a crash before or during the answer restarts it on another pool | 503 + Retry-After only if no pool is reachable at all |
| Output guard on the streamed answer and reasoning: the secret is replaced with `[redacted]` before any of it is sent (a possible start is held back; spaced, dashed, fullwidth and base64 forms count) | the answer goes on; `redacted` counts the replacements |
| Settle the token budget with llama-server's real count (refund what was not used, charge an overrun), metrics (Prometheus + CloudWatch EMF), save the turn, telemetry to SQS | |

How the prediction works:
- **Slot accounting.** Each pool receives exactly as many requests as it has decode slots, so nothing waits hidden inside llama-server.
- **Wait prediction.** The queue in front of each pool is simulated slot by slot (Little's Law, request by request).
- **Service time.** Time per token is modelled as `a + b x (requests running)` and fitted online from llama-server's own timings. The gateway plans for `max_tokens`, the client's own upper bound.
- **Deadline.** A JSON request is admitted only if it can finish before the load balancer's idle timeout, with a 15% safety margin.

The client hanging up stops generation at once and frees the slot. Details,
measurements and the bugs the tests caught: `load-test/results/README.md`.

## API

```
POST /v1/chat
{"messages":[{"role":"user","content":"hi"}], "max_tokens":200,
 "stream":false, "user_id":"alice"}

-> 200 {"text":"...", "output_tokens":42, "prompt_tokens":61, "ttft_ms":310.5,
        "total_ms":3120.0, "tokens_per_second":14.9, "queue_ms":0.0, "pool":"gpu",
        "attempts":1, "finish_reason":"stop", "blocked":false, "cached":false,
        "request_id":"..."}
-> 429 {"error":"overloaded", "detail":"...", "retry_after_seconds":6}   + Retry-After: 6
```

Optional fields:
- `conversation_id`: the server keeps the history.
- `client_history`: `messages` is the whole conversation (the UI keeps it, so
  stop, edit and regenerate stay exact); the server stores a copy.
- `use_cache`: identical requests share one answer.
- `enable_thinking`: Qwen3.5 thinking mode. Reasoning counts against
  `max_tokens`, and a 2B model can reason until the limit and never answer,
  so llama-server ends the reasoning after `thinking_budget` tokens (default
  half of `max_tokens`; capped so the answer keeps 64 tokens, or half of a
  smaller `max_tokens`).
- `temperature`

With `"stream": true` the answer is server-sent events:
- `queued`: position and ETA while waiting for a slot.
- `start`: which pool was chosen.
- `delta` / `thinking`: text as it is generated.
- `reset`: discard the partial answer; it restarts on another pool.
- `done`: the same statistics as the JSON answer.
- `error`: then the stream ends cleanly.

Other endpoints:

| Endpoint | What it returns |
|---|---|
| `/health` | Liveness. |
| `/ready` | Whether any pool is accepting. |
| `/metrics` | Prometheus text: the gateway's own metrics plus every pool's llama-server metrics, labelled by pool. |
| `/v1/status` | The UI's system panel: each pool's health, circuit breaker, busy and waiting slots and speed; the last minute's outcomes; latency percentiles; the limits, including the per-user token budget. In memory, cheap to poll. |
| `/v1/capacity` | Live Little's Law numbers and suggested Artillery settings. |
| `/v1/conversations` | Stored conversations. |
| `/v1/memory` | User memory. |
| `/debug/config` | The configuration and live state of each pool, without internal addresses. |
| `/debug/slots` | Each llama-server slot's id, context size and whether it is busy. llama-server's own `/slots` also shows every slot's last prompt size and sampling settings (seed included): other users' requests, so the gateway does not pass them on. |
| `/debug/metrics` | llama-server's raw metrics. |

The `/debug` routes are on by default for the TAs; `-c expose_debug=false`
turns them off (404). `/metrics` stays.

## The chat UI

`services/ui/`: plain HTML, CSS and JavaScript, with no framework and no
third-party code. CloudFront serves it from S3; locally the gateway serves it.

- **Answers.** Streamed Markdown: code with highlighting and a copy button,
  tables, lists, LaTeX math. Thinking mode shows the reasoning, folded away
  once the answer starts.
- **Conversations.** Stop, regenerate (each answer keeps its versions,
  ‹ 2 / 3 ›), edit a sent message, copy. Saved in the browser and, when
  DynamoDB is on, on the server under the user's ID. Memory and settings
  dialogs; light and dark themes; phone layout.
- **The system, visible.** A model pill with a health dot and a system panel
  (`Ctrl /`): each pool's slots, speed and circuit breaker; answered,
  turned-away and failed requests in the last minute; first-token latency;
  capacity from Little's Law. Each answer's footer shows the pool, time to
  first token and speed, and a request trace with the timeline.
- **Every failure has a planned look.**

  | Gateway outcome | What the user sees |
  |---|---|
  | Waiting for a slot | "#1 in line, about 7 s" with a progress bar |
  | 429 overloaded or rate limited | The reason, then an automatic retry after Retry-After (countdown, 3 tries), Retry now, Cancel |
  | A pool crashes mid-answer | "The GPU pool failed mid-answer. Starting over on CPU…", then "Recovered: …" |
  | No pool reachable | "The model is unavailable right now", automatic retry |
  | Safety filter | The input filter's reason, no retry (the output guard never stops an answer: it redacts) |
  | Long conversation | "3 older messages were left out to fit the context window" |
  | Length limit | "Stopped at the 512-token length limit. Continue" |

- **Security.** A strict Content-Security-Policy (only the page's own scripts
  and styles, no inline code, requests to its own origin only), sent by
  CloudFront and by the gateway. Model output is escaped before any Markdown
  is applied; links are limited to http, https and mailto; images are never
  loaded. A generated user ID is 128 random bits: there is no login, so the
  ID is the key to its chats and memory.

Tests: `node --test tests/ui/markdown.test.js` runs the renderer's tests
(attack strings, links, lists, tables, code, math, speed), and
`tests/test_ui.py` checks the page itself (CSP, no inline code, no
third-party origins, only real API routes).

## Security

- **What is public.**
  - The `/debug` routes show no other user's requests and no internal
    addresses, and `-c expose_debug=false` turns them off.
  - The inference pools accept traffic only from the gateway.
- **Prompt boundaries.**
  - llama-server parses a chat-template marker typed inside a message as the
    real control token. Measured on b12973, `<|im_start|>` is one token, so a
    user could forge a system turn.
  - The gateway turns markers into plain text in all client-supplied text
    (messages, history, memory notes) before building the prompt.
  - A client cannot send a `system` message at all.
- **Budgets.**
  - The per-user token bucket is settled with llama-server's real count after
    each answer. A prompt that tokenizes worse than its estimate, such as digits
    or code, is charged in full.
  - `gateway_budget_overrun_tokens_total` counts the difference.
- **Supply chain.**
  - Both Python images install exact versions from lock files that pass
    `pip-audit` (`requirements.lock`).
  - The gateway runs as an unprivileged user.
- **Identity.**
  - There is no login: the class API takes `user_id` in the body. So a user ID
    is a bearer secret, and the per-user budget is fairness, not security.
  - Production would take the ID from a verified token (Cognito).

## The one formula

```
slots_needed          = arrival_rate x seconds_per_request
max_sustainable_rate  = slots / seconds_per_request
```

Same as the Week 4 connection pool rule, with generation time instead of
query time. One request holds one slot for its whole generation. One
difference from a DB pool: busy slots share the same hardware, so adding
slots makes each request slower. `scripts/measure_throughput.py` measures
both effects; `GET /v1/capacity` computes the same numbers live.

## Deploy

Nothing in this repo deploys by itself. The tasks read the model from the S3
bucket named by `model_bucket` in `cdk/cdk.json` (or `-c model_bucket=NAME`);
`scripts/seed.py` uploads it there. Then, from `cdk/`, with AWS credentials:

```
pip install -r requirements.txt
cdk bootstrap                    # once per account and region
cdk deploy                       # GPU pool + CPU fallback pool
cdk deploy -c use_gpu=false      # CPU pool only
cdk destroy                      # when done
```

The GPU variant needs the EC2 quota "Running On-Demand G and VT instances"
of at least 4 vCPUs per GPU task in the region. Without the quota the GPU
service cannot start; use `-c use_gpu=false`.

Every design value is a `SPEC:` default at the top of `cdk/stack.py` and can
be overridden with `-c name=value`:

| Value | Default | Meaning |
|---|---|---|
| `use_gpu` | true | GPU pool + CPU fallback, or CPU only |
| `gpu_instance_types` | g5.xlarge | comma list, e.g. `g5.xlarge,g6.xlarge` |
| `gpu_count`, `gpu_slots`, `gpu_ctx` | 1, 8, 32768 | GPU tasks, `--parallel`, total `--ctx-size` |
| `inference_count`, `inference_slots`, `inference_ctx` | 1, 4, 8192 | the same for the CPU pool |
| `gateway_count` | 2 | fixed; each task gets 1/N of every pool's slots |
| `queue_max_wait_s` | 30 | longest wait for a slot |
| `request_deadline_s` | 100 | JSON answers end by then (must be below the ALB idle timeout) |
| `alb_idle_timeout_s` | 120 | both load balancers |
| `use_redis` | true | rate limits and cache shared by the gateway tasks |
| `expose_debug` | true | the `/debug` routes (redacted, see API) |
| `alarm_email` | (none) | where SLO alarms are emailed |

Approximate cost while running (us-east-1 on-demand prices; check the
current AWS pricing pages before the demo):

| Part | Per hour |
|---|---|
| g5.xlarge (GPU pool) | about $1.01 + management fee |
| CPU pool, Fargate 4 vCPU / 8 GB | about $0.20 |
| Two gateway tasks, 0.5 vCPU / 1 GB each | about $0.05 |
| NAT gateway, two ALBs, Redis t4g.micro | about $0.12 |
| **Total** | **about $1.40 + management fee** |

ECS Managed Instances bills the EC2 price plus a management fee per instance;
the fee for each instance type is on the ECS Managed Instances pricing page.
CloudFront, DynamoDB, SQS and Lambda cost cents. Data transfer is not
included.

Check the stack without deploying: `python -m pytest tests/test_stack.py`
synthesizes the GPU, CPU-only and no-Redis variants and checks, among other things:
- The gateways' slot shares add up to each server's `--parallel`.
- Timeouts nest under the ALB's: a misconfiguration fails synthesis.
- The inference pools accept traffic from the gateway only.
- CloudFront sends the UI's security headers (the same CSP as the gateway),
  and a UI redeploy clears CloudFront's cache.

## Demo day from a fresh machine

This is how the stack was deployed on 16 December, written down for a laptop
that has only this repo. It runs CPU only (the account has no GPU quota yet)
with 15 inference tasks: 60 slots. The talk itself is in
`presentation/SCRIPT.md`, and the day's order in `presentation/DEMO_SCRIPT.md`.

**1. Tools, once.** The versions are what we used.

| Tool | Version | Install, or check |
|---|---|---|
| Git | any | `git --version` |
| Python | 3.12 or later (3.14) | `python --version` |
| Node.js | 20 or later (24) | `node --version` |
| AWS CDK CLI | 2.1151 | `npm install -g aws-cdk` |
| AWS CLI v2 | 2.44 | `aws --version` |
| Docker Desktop | running | builds the gateway and inference images |
| Artillery | 2.0.34 | `npm install -g artillery@2.0.34`, only to re-run the class tests |

The images are built for x86 (`linux/amd64`, pinned in `cdk/stack.py`), so an
Apple Silicon Mac builds them too, more slowly, through emulation.

**2. AWS credentials, once.** Run `aws configure` and type your own access
key and secret (never commit them), region `us-east-1`, output `json`. Check
with `aws sts get-caller-identity`. The account is already bootstrapped for
CDK in us-east-1, so skip `cdk bootstrap`.

**3. The code.**

```powershell
# first time only: git clone https://github.com/vaisu-bhut/System-Designs.git
cd System-Designs; git pull; cd Week-12/capstone-llm-serving
python -m venv .venv
.venv\Scripts\pip install -r requirements-dev.txt      # macOS/Linux: .venv/bin/pip
```

The laptop needs no model file: each task copies it from the S3 bucket
`info7375-models-vasu` (this account cannot read the class bucket), which is
why every deploy passes `-c model_bucket=info7375-models-vasu`.

**4. Deploy** (about 10 minutes the first time; Docker must be running).
Windows PowerShell, from `capstone-llm-serving`:

```powershell
cd cdk; cdk deploy --app '..\.venv\Scripts\python.exe app.py' -c use_gpu=false -c model_bucket=info7375-models-vasu -c inference_count=15 --require-approval never --outputs-file ..\load-test\results\aws-outputs.json; cd ..
```

macOS or Linux:

```bash
cd cdk && cdk deploy --app '../.venv/bin/python app.py' -c use_gpu=false -c model_bucket=info7375-models-vasu -c inference_count=15 --require-approval never --outputs-file ../load-test/results/aws-outputs.json; cd ..
```

- Repeat every `-c` flag on every `cdk deploy` and `cdk destroy`. A missing
  one silently goes back to its default: a GPU pool and one CPU task.
- 15 tasks is the ceiling: the account's Fargate quota is 64 vCPUs, and each
  inference task takes 4. A change to a running 15-task stack needs room for
  the old and new tasks at once, so destroy and deploy instead of updating.
- `aws-outputs.json` gets the URLs: `PublicAlbDns` for the TAs, `UiUrl` for
  the live demo and for classmates, `DashboardUrl` for CloudWatch. It is
  gitignored.

**5. Measure, calibrate, test, send.** Follow `presentation/TA_SUBMISSION.md`,
steps 3 to 7. Its commands are PowerShell. On macOS or Linux, set the target
with:

```bash
export ALB_DNS=$(.venv/bin/python -c "import json; print(json.load(open('load-test/results/aws-outputs.json'))['LlmServingStack']['PublicAlbDns'])")
```

and use `.venv/bin/python` wherever it says `.venv\Scripts\python.exe`.

**6. The Canvas upload** (`capstone-presentation-teams`): the ALB URL,
`duration` and `arrivalCount` of both Artillery files, and the repo, zipped.
The calibration rewrites both files, so commit first, then zip that commit
(the zip then has LF line endings and nothing untracked):

```powershell
git add load-test
git commit -m "Calibrated on the 15-task stack"
cd ../..
git -c core.autocrlf=false archive --format=zip --prefix=capstone-llm-serving/ -o capstone-llm-serving.zip HEAD:Week-12/capstone-llm-serving
```

**7. The deck.** Present from the claude.ai deck,
https://claude.ai/artifact/4WF5BdquM9yVSa6Vu9gai5, signed in to the account
that owns it. Edit the [bracketed] numbers there (slides 6, 14 and 18) and the
names (slide 1). `presentation/Design-Claude.pptx` is a picture of each slide,
so its bracketed numbers cannot be edited; after the edits, the deck page's
Share › Export gives a current PowerPoint.

**8. After class, tear it down** (about $3.13 an hour while it runs):

```powershell
cd cdk; cdk destroy --app '..\.venv\Scripts\python.exe app.py' -c use_gpu=false -c model_bucket=info7375-models-vasu -c inference_count=15 --force; cd ..
```

On macOS or Linux, use `'../.venv/bin/python app.py'`. Then check in the
CloudFormation console that `LlmServingStack` is gone.

## Run and test locally

```
llama-server --model models/Qwen3.5-2B-Q4_K_M.gguf --host 127.0.0.1 --port 8080 \
  --parallel 4 --ctx-size 8192 --cache-ram 0 --metrics --jinja --temp 0.7 --top-p 0.8 --top-k 20 --min-p 0.0
docker compose up -d --build     # gateway :8000 (+ UI), ALB stand-in :8081
python -m pytest tests/          # unit, end-to-end and stack tests
```

`docker-compose.yml` explains the optional second llama-server for a local
failover demo. The ALB stand-in (`local/alb.conf`) has the ALB's idle
timeout, so local load tests see what graders would see.

To work on the UI, or rehearse the demo's failure states without AWS:

```
python scripts/ui_bench.py real            # UI + gateway on :8100, your llama-server behind it
python scripts/ui_bench.py faults          # UI + gateway on :8200, two fake pools ("gpu", "cpu")
python scripts/ui_bench.py set gpu down    # then break a pool: down | error | crash | ok
```

`down` fails the GPU pool's health check (the panel shows "Down" and traffic
moves to the CPU pool); `error` makes every answer fail, and three in a row
open the circuit breaker; `ok` mends it. Throughout, users get answers and
the panel's "Failed (5xx)" stays at 0.

The load tests' rates come from the deployment they run against:

```
pip install -r requirements-dev.txt         # tests, cfn-lint, pip-audit, the scripts
python scripts/calibrate_load_tests.py --predict             # expected rates from cdk/stack.py
python scripts/calibrate_load_tests.py --url http://localhost:8081 --label local --emit load-test/results/local-calibrated
python scripts/summarize_artillery.py "load-test/results/final-local-*.json"
```

`calibrate_load_tests.py` measures capacity the way `measure_throughput.py`
does (one request alone, then every slot busy), sets containment at half of
it and collapse at three times, and writes the Artillery files plus a
numbers sheet for the TAs (`load-test/results/numbers-LABEL.md`).
`summarize_artillery.py` turns Artillery reports into one table (answered,
429, 5xx, client failures) and exits 1 on any 5xx. The AWS steps, from
deploy to teardown, are in `RUNBOOK.md`; the talk is in `presentation/`.

## Comparison with Week 4

| Property | Week 4 Microservices | Capstone LLM Serving |
|---|---|---|
| Scarce resource | DB connections in a shared pool | Decode slots and GPU/vCPUs in llama-server |
| Cost of one request | ~10-100 ms of a connection | ~3-30 s of a slot (measure yours) |
| Load test rates | 100/s collapse, 20/s containment | ~0.5/s collapse, ~0.1/s containment on CPU |
| Unit of rate limiting | Requests | Tokens (one request can be 50 or 5,000) |
| Primary instrument | Internal ALB latency per service | Slots busy vs queued, TTFT p95 |
| Timeout risk | Long timeouts hold connections | ALB idle timeout cuts silent responses |
| Cold start | Seconds (small image) | Model download + load before healthy |
| Failure that stays up but is wrong | Payment 402s | Safety filter bypass |

## Repo layout

```
cdk/                     app.py, stack.py (all SPEC values, overridable with -c)
services/gateway/        main.py (routes), scheduler.py (admission, fair queue,
                         latency model, circuit breakers), context_window.py
                         (sliding window, thinking budget), upstream.py, config.py,
                         metrics.py, rate_limiter.py, cache.py, storage.py, safety.py
services/inference/      llama.cpp llama-server image + entrypoint (CPU or CUDA base)
services/model_fetcher/  init container, S3 -> task volume
services/telemetry_lambda/  SQS consumer: usage totals, safety audit
services/ui/             chat UI: index.html, app.js, markdown.js (safe renderer),
                         app.css (S3 + CloudFront; served by the gateway locally)
scripts/                 seed.py, measure_throughput.py, break_scenarios.py (A-G),
                         ui_bench.py (UI with a real or a fake, breakable backend),
                         calibrate_load_tests.py, summarize_artillery.py
load-test/               Artillery files; results/ holds measurements, numbers
                         sheets and the before/after report
presentation/            SCRIPT.md (the talk, split between two presenters),
                         DEMO_SCRIPT.md (the day's run sheet), TA_SUBMISSION.md,
                         Design-Claude.pptx (the deck), DEFEND.md (questions and
                         answers with evidence), SLIDES.md (outline, notes and
                         the link to the deck)
RUNBOOK.md               deploy, calibrate, demo and tear down, step by step
requirements-dev.txt     everything the tests and scripts need
local/alb.conf           local stand-in for the ALB (60 s idle timeout)
tests/                   pytest: unit, end-to-end (fake llama-servers), CDK stack, UI;
                         ui/markdown.test.js (node --test)
docker-compose.yml       local bench
```
