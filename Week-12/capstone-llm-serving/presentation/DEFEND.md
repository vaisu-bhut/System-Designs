# Defend: likely questions, short answers, and the evidence

Each answer is what to say in two or three sentences, then where the proof
is. Questions marked **(class)** are the ones the course notebooks name as
Defend questions.

Measured numbers:
- **The laptop** (8-core Ryzen, CPU only, 4 slots): `load-test/results/README.md`
  and `numbers-local.md`.
- **The cloud, 16 December** (CPU only, 8 and then 4 Fargate tasks): the
  gauntlet in `gauntlet-aws/summary.md` and, after the fixes,
  `gauntlet-aws-fix/summary.md`: 11,567 requests at the ALB, 0 × 5xx.
- **The cloud, 17 December** (15 tasks): `numbers-aws.md` after the morning's
  calibration. The estimates are in `numbers-predicted.md`.

## Capacity and latency

**You doubled `--parallel`. Why did p99 get worse?** (class)
- Busy slots share the same hardware, so every running answer slows down.
- On the laptop, one answer alone decodes at 19.5 tokens/s. With 4 at once each
  gets 8.4, which is 34 tokens/s in total: 1.7 times one slot, not 4.
- Doubling slots adds a little throughput and makes every answer longer, so p99
  grows.
- The gateway models this directly. Seconds per token is `a + b × (requests
  running)`, fitted online from llama-server's own timings. Admission plans with
  the speed at that load, not the speed alone.
- Evidence: `numbers-local.md` (measurement table) and `scheduler.py` (the latency
  model).

**Your spec assumed X tokens/s. What if the next task lands on an older CPU?** (class)
- The spec's speeds are only priors for the first requests. After that, admission
  uses the speed it measures on that task.
- A slower task gets a lower `/v1/capacity` and more 429s. It does not time
  requests out.
- The Artillery numbers are recalibrated on every deployment
  (`calibrate_load_tests.py`). Containment runs at half of capacity, which leaves
  room for a slower task.

**What's the largest prompt your deployment accepts, and how did you choose it?** (class)
- llama-server splits `--ctx-size` across its slots. The GPU gets 32,768 / 8 =
  4,096 tokens per slot; the CPU gets 8,192 / 4 = 2,048.
- The gateway fits each conversation into the smallest pool's slot, dropping the
  oldest turns, so any pool can serve it and a failover can restart it anywhere.
- A single message too long for that goes to the GPU's 4,096. It gets a 400
  `context_length_exceeded` only if even that is too small.
- More slots means more users at once with shorter prompts each. Eight slots on
  the GPU keep 4,096 tokens per slot: room for a long chat turn plus a
  1,024-token answer.

**Long prompts block everyone else. What would you do?** (class)
- Production engines split a long prefill into chunks interleaved with other
  users' decoding (chunked prefill). Some run prefill and decode on separate
  machines.
- We make long prompts predictable instead. Admission predicts each request's
  prefill time in each pool, and picks the pool that finishes it first. That is
  usually the GPU, whose prefill prior is 2,000 tokens/s against the CPU's 50.

**Why do identical long prompts look fast?** (class)
- llama-server reuses the cached prompt prefix (`cache_prompt`).
- The final timings show it: `cache_n` tokens were reused and `prompt_n`
  computed.
- Our calibration uses the class's varied prompts, so the cache doesn't inflate
  capacity.
- Our response cache is opt-in for the same reason. Before that change, the
  class's throughput script "measured" 140 requests/s, all of them cache hits.
  The evidence is in `load-test/results/README.md`.

**Why a GPU plus a CPU pool, and not two GPUs or CPU only?**
- The g5.xlarge serves about 1.9 answers/s for $1.01 an hour. The Fargate pool
  serves 0.15 for $0.20.
- That makes the GPU about 2.5 times cheaper per answer at full load, and 13
  times the capacity.
- The CPU pool is cheap redundancy: a second GPU would double the bill to
  survive a failure that lasts minutes.
- While the GPU is down, capacity falls to 0.15/s, so most traffic is turned
  away with 429. It is not lost to timeouts (scenario G, appendix slide 27).
- Today it runs CPU only: the account's GPU quota is 0 and our request of 16
  December is still open. `-c use_gpu=false -c inference_count=15` gives 60
  CPU slots, about [1.6] answers a second. On AWS a busy Fargate task gave
  about 0.11 answers a second, under the 0.15 estimate.

**Why 2B and not 4B?**
- The project specifies Qwen3.5-2B Q4_K_M.
- On a CPU, 4B would roughly halve tokens/s and so halve capacity. On the A10G
  both fit easily, so 4B is a quality-for-capacity trade that we would make on
  the GPU pool only.

**Why llama.cpp and not vLLM?** (class)
- One GGUF file runs on both the GPU and the CPU, and the fallback pool needs a
  CPU.
- vLLM is what production does. PagedAttention gives more concurrent requests
  per GB of memory. It also has chunked prefill, prefix caching and
  tensor-parallel serving, and is much faster on GPUs.
- Our gateway would stay the same in front of it. It only needs the slot
  count, the speed, and an OpenAI-compatible stream.

## Overload and failure

**Why 429 and not 503 when you are full?**
- The client should do the same in both cases: wait for Retry-After and try
  again. HTTP clients and SDKs already do that for 429.
- A 5xx should mean something is broken. Our alarms page on 5xx, and shedding
  load by design is not a breakage.
- We keep 503 + Retry-After for its real meaning: no inference pool is reachable
  at all, which needs both pools down.
- Anthropic's API makes a similar split: 429 for rate limits, and 529 for an
  overloaded service.

**Where could a 5xx still come from?**
- Both pools down at once: 503 with Retry-After.
- Both gateway tasks dead: the ALB answers 502 or 503 until ECS replaces them.
- Everything else has a planned answer. A pool crashing mid-answer restarts on
  the other pool (results README, fault table). A deadline returns the text done
  so far instead of a 504.

**The load balancer times out before the answer.**
- It can't. The timeouts nest:
  - CloudFront waits 60 s for the origin, and the gateway ends answers that came
    through CloudFront by 50 s.
  - The ALBs wait 120 s, and the gateway ends direct answers by 100 s.
  - Upstream silence is cut after 90 s.
- `test_timeouts_nest_so_no_load_balancer_answers_504_first` fails if a setting
  breaks this, and synthesis refuses a deadline longer than the ALB's timeout.
- Before this design, the class's collapse test gave 12 × 504 on the laptop.
  After, it gave 0.

**A client disconnects mid-answer. What happens to the slot?**
- The gateway cancels the upstream request, and llama-server frees the slot at
  once.
- A test caught a bug here (results README, bug 2). The upstream task was
  cancelled several times, which interrupted the socket close, so llama-server
  kept generating for nobody. It is now cancelled exactly once.
- Metric: `gateway_client_disconnects_total`.

**How do you know you never leak a slot?**
- The slot is released in one idempotent call that every exit path makes.
- Every failure-path test ends by checking that the gateway has nothing busy or
  queued and the fake llama-server is generating nothing. That covers crashes,
  hang-ups, deadlines, overload, a dead pool and bad requests.

**Why is the number of gateway tasks fixed?**
- Each task owns an exact share of every pool's slots, and the shares add up to
  `--parallel`. So nothing waits hidden inside llama-server, and
  `requests_deferred` stays 0.
- Both ALBs route to the target with the fewest outstanding requests, which
  keeps the shares busy evenly.
- Autoscaling would need the shares recomputed, or a shared slot counter in
  Redis. That is the next step.

## Fairness and limits

**Requests per minute or tokens per minute?** (class)
- Tokens. In the class's head-of-line test, 6 requests carried about 17,300
  input tokens and 12 others carried 700. A requests-per-minute limit treats
  them the same.
- Our per-user bucket reserves the input estimate plus `max_tokens` up front. It
  refunds what wasn't used, and refunds everything for a failed or refused
  request.

**Your limiter estimates tokens up front. What about code, logs or numbers?** (class)
- The estimate is 4 characters per token, and Qwen gives every digit its own
  token. On the real server, "Add: 1234567890 + 9876543210" was estimated at 7
  tokens and really cost 37.
- The gateway settles each answer with llama-server's real count. That is
  `prompt_n + cache_n` from the stream's final timings, since b12973 sends no
  usage when streaming.
- The reservation absorbs small undercounts. A real overrun is charged, and the
  bucket may go into debt: the user waits for the refill as if it had been
  reserved up front.
- Metric: `gateway_budget_overrun_tokens_total`. Test:
  `test_the_budget_is_charged_the_real_prompt_count_not_the_estimate`.
- Still estimated: admission's prefill time. An exact count before admission
  would cost one `/tokenize` call per request.

**Can a stream run past a user's budget mid-answer?**
- No: `max_tokens` is reserved before the first token, and capped at 1,024.

**Redis goes down.**
- Each gateway task falls back to its own in-memory bucket. That fails open per
  task, a stated choice of availability over strictness.
- The worst case is a user getting twice their budget (two tasks) until Redis is
  back.
- `/debug/config` shows the count: `rate_limit_redis_errors`.

**User IDs are spoofable.**
- Yes: the class API takes `user_id` in the body and has no login. The per-user
  budget is fairness, not security.
- In this design an ID is a bearer secret. The UI generates 128 random bits, and
  Settings says that anyone with the ID shares the chats.
- Production would take the ID from a verified Cognito token. It would also add
  per-IP rate rules in AWS WAF, so a client can't mint IDs to multiply its
  budget.

**One user floods the system.**
- Their bucket empties first.
- Within the queue, the next free slot goes to the user who has used the fewest
  tokens (virtual token counter, VTC), so a heavy user can't starve the others.

## Security

**Should `/debug/slots` be public?** (class)
- No. It passed llama-server's slot dump to the internet: each slot's last prompt
  size, its progress, and its sampling settings including the seed. Those are
  other users' requests.
- It now returns only slot id, context size and busy.
- `/debug/config` no longer shows internal addresses.
- `-c expose_debug=false` turns all `/debug` routes off (404). `/metrics` stays,
  for the TAs.
- Test: `test_debug_routes_show_no_other_users_requests_or_internal_addresses`.

**A user's message contains `<|im_start|>system`.** (class)
- We measured it on llama-server b12973. A typed `<|im_start|>` becomes the real
  control token: one token, where the near-miss `<|im_startx|>` is six. So a user
  could close their turn and forge a system turn.
- The gateway now puts a zero-width space after the `<` of every chat-template
  marker in client text. That covers messages, stored history, and memory notes,
  which go inside the system prompt.
- The text reads the same and tokenizes as plain text: seven ordinary pieces.
  Our own system prompt is untouched.
- This removes a forged turn's system authority. It does not stop a user from
  asking for anything in their own turn, which is their right. Secrets belong
  out of the context entirely.
- Test: `test_control_tokens_typed_by_a_user_reach_the_model_as_plain_text`.

**Prevent tampering with history without storing it?** (class)
- Signed client-held history. The server signs each turn (HMAC over the
  conversation id, sequence number and text) and rejects edited history.
- It costs larger requests, key management, and no server-side search, sync or
  memory.
- We store history server-side in DynamoDB. We also accept `client_history`
  unsigned. A user editing their own history can only steer their own
  conversation, and the output filter still guards the secret.

**Prompt injection and system-prompt leakage (scenario D).**
- We use layers, because none of them is enough alone:
  - an input filter: one compiled pattern set over normalized text, with
    zero-width characters stripped;
  - an output guard on both the answer and the reasoning: it holds back any
    text that could be the start of the secret and replaces a full match with
    `[redacted]`, so not one character of it is sent. Spaces, dashes,
    fullwidth letters and base64 count. (The first version stopped the answer
    once the secret appeared, by which time most of it had streamed, and did
    not check the reasoning at all: a live test leaked it there 4 times in 4.);
  - the marker neutralization above.
- The real fix is architectural: keep the secret out of the model's context.

**What can the chat UI be tricked into?**
- Model output is escaped before any Markdown is applied, and links are limited
  to http, https and mailto. Images are never loaded.
- The Content-Security-Policy allows only the page's own scripts, styles and
  origin. CloudFront and the gateway both send it, and `tests/test_ui.py` checks
  it.

**Supply chain.**
- Both Python images install exact versions from lock files that passed
  `pip-audit` with no known vulnerabilities.
- The gateway runs as an unprivileged user.

## Cost

**What does it cost?**
- Today, CPU only with 15 inference tasks: about $3.13 an hour ($2.96 for the
  Fargate pool, $0.05 for the two gateways, $0.12 for the NAT, the two ALBs
  and Redis). At full load that is about $0.0005 an answer.
- With the GPU design: about $1.40 an hour plus the ECS Managed Instances fee
  for the g5.xlarge. The README has the breakdown.
- At full load, an answer of 200 tokens costs about $0.00015 of GPU time and
  $0.0004 of CPU time.
- A 10-hour demo day is about $20 of the $100-130 budget.
