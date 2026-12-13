# Demo script: 15 minutes

The claim the whole talk proves, live: **overload ends in a fast 429 and a
dead GPU ends in the CPU pool taking over. Neither ends in a 5xx.**

Numbers in brackets come from `load-test/results/numbers-aws.md`, written by
the calibration on the day (RUNBOOK step 8). The predicted values are given
so you know what to expect. Questions and answers for the Defend part are in
`DEFEND.md`; the slides are outlined in `SLIDES.md`, which links the deck.

## Before the day

- Rehearse once on a deployed stack (RUNBOOK steps 1-9, about $1.50 an hour),
  then tear it down.
- On the day, deploy at least 60 minutes before the talk: the GPU stack takes
  15-25 minutes, and the calibration must run on this deployment.
- Calibrate, run both load tests, and send `numbers-aws.md` and the ALB address
  to the TAs (RUNBOOK step 8). The class asks for these numbers during the
  presentation, so they are also on the last slide.
- Copy the calibrated numbers onto the deck: slide 5 (capacity) and slide 12
  (numbers for the TAs). The deck shows the predicted values until then.

## Ten minutes before

Set up the screens:

| Window | Ready to show |
|---|---|
| Browser tab 1 | The chat UI (`$UI_URL`), system panel open (`Ctrl /`), Thinking off |
| Browser tab 2 | The CloudWatch dashboard (`$DASHBOARD_URL`) |
| Terminal A | `artillery run --target http://$ALB_DNS load-test/load-test.yml`, typed and not run |
| Terminal B | `python scripts/break_scenarios.py run G`, typed and not run |
| Terminal C | `curl -s http://$ALB_DNS/metrics \| grep -E 'gateway_requests_total\|requests_deferred'` |
| Laptop, minimized | The fallback: `python scripts/ui_bench.py faults`, at `http://localhost:8200` |

Then warm both pools:
- Ask two short questions in the UI.
- Check that the panel shows both pools Healthy with a speed.
- Check that "Failed (5xx)" is 0.

## The talk

| Time | Segment | On screen |
|---|---|---|
| 0:00 | 1. The claim | Title slide |
| 0:45 | 2. It is a real chat app | UI, live |
| 2:45 | 3. Architecture | Slide |
| 4:15 | 4. The one formula, measured | Slide: capacity table |
| 6:00 | 5. Overload, live | Terminal A, UI panel, dashboard |
| 8:45 | 6. Kill the GPU, live | Terminal B, UI |
| 11:15 | 7. What we fixed that the class planted | Slide |
| 12:45 | 8. Cost, and what production would do | Slide |
| 13:45 | 9. Numbers for the TAs | Last slide |
| 14:15 | Questions | |

### 1. The claim (0:00-0:45)

Say: "This is a Claude-style chat service on a 2-billion-parameter model.
The model is the easy part. Our goal was a system that never answers with a
5xx. When it is full, it says so at once, with a 429 and when to retry. When
the GPU dies, the CPU pool takes over. We'll show both live."

### 2. It is a real chat app (0:45-2:45)

Do, in the UI:
1. Ask: "Explain Little's Law with a small table and one formula." The answer
   streams Markdown: a table, the math, a copy button.
2. Point at the footer: the pool that answered (GPU), time to first token,
   tokens per second.
3. Turn Thinking on and ask "Is 221 prime?" The reasoning streams, then folds
   away once the answer starts. Say: "Thinking has its own budget, so the
   answer always keeps room. Before we added that, a long thought used every
   token and the answer came back empty."
4. Press Esc while it is answering. Say: "Stop really stops: the gateway
   cancels the generation and the slot is free at once."
5. Point at the system panel (`Ctrl /`): both pools with their slots and
   speed, the last minute's outcomes, and capacity from Little's Law.

### 3. Architecture (2:45-4:15)

Slide: the diagram from the README.

Say:
- "CloudFront serves the UI. The API goes to a public ALB and two gateway tasks."
- "Behind an internal ALB there are two llama-server pools. The GPU pool is a
  g5.xlarge with 8 slots. The CPU pool runs on Fargate with 4 slots and is the
  fallback."
- "DynamoDB keeps conversations and memory, and Redis shares the rate limits.
  Telemetry goes through SQS to a Lambda, with a dead-letter queue."
- "It is all one CDK stack, and `-c use_gpu=false` turns it into the CPU-only
  class stack."

### 4. The one formula, measured (4:15-6:00)

Slide: the capacity table from `numbers-aws.md`.

Say:
- "One request holds one slot for its whole answer. So the most we can sustain
  is slots divided by seconds per answer. That is Little's Law, the same rule as
  the Week 4 connection pool."
- "We measured it on this deployment: [GPU: 8 slots, about 4 s per 200-token
  answer with all slots busy]. Capacity is [2.1] requests per second."
- "Busy slots share one GPU, so adding slots makes every answer slower. That is
  why we measure with all slots busy, not one request alone."

Then the admission rule:
- "For every request the gateway predicts its wait and its service time in
  each pool, and picks the pool that finishes it first."
- "If no pool can finish it before the load balancer's timeout, it refuses at
  once: a 429 with Retry-After. A refusal comes back in milliseconds. A
  timeout costs the user two minutes and us a slot."

### 5. Overload, live (6:00-8:45)

Do: run Terminal A, the collapse test: [375] requests in 60 s, three times
capacity. Switch to the UI panel while it runs.

Say, while it runs:
- "Every slot is busy and Answered climbs at capacity."
- "Turned away (429) takes the excess, and each refusal comes back in
  milliseconds."
- "Failed (5xx) stays at zero."
- "Inside llama-server, `requests_deferred` stays at zero. The gateway never
  sends a pool more requests than it has slots, so nothing waits hidden where
  we can't see or cancel it."

After it ends (60 s):
1. Run Terminal C and point at no 5xx line and `requests_deferred` 0.
2. Optionally show the dashboard for the same minute.

If you are asked about fairness: "Artillery sends everything as one user.
With many users, a fair queue gives each one turns, so one heavy user can't
starve the rest."

### 6. Kill the GPU, live (8:45-11:15)

Do:
1. In the UI, ask a question; it is answered by the GPU.
2. Run Terminal B. It finds the GPU task, counts down 5 s, and stops it.

Say: "We just stopped the GPU task, the way a crash or a spot reclaim
would."

Watch together:
- An answer already streaming finishes on the GPU, because ECS drains the task
  for 30 s before stopping it.
- Within seconds the panel shows the GPU pool Down, with the reason in plain
  words.
- Ask another question. The CPU pool answers it, slower, and the footer says so.

Say:
- "Capacity just dropped from [2.1] to [0.15] requests per second. The
  gateway knows, so under load it would turn more people away with a 429. It
  would not time them out."
- "ECS is starting a replacement on its own. When the model has loaded, the
  pool comes back and traffic moves back. Nobody redeploys anything."

Terminal B keeps printing pool states and the last minute's counts. Its
summary line reads "Highest 'failed (5xx) in the last minute' seen: 0". The
GPU often comes back after the talk has moved on. Mention it in the questions
if it does.

To show an answer that crashes mid-stream and restarts on the CPU:
1. Switch to the laptop bench (`ui_bench.py faults`). Its fake GPU drops every
   third answer partway through.
2. The UI shows "The GPU pool failed mid-answer. Starting over on CPU…", then
   "Recovered".

### 7. What we fixed that the class planted (11:15-12:45)

Slide: four before-and-after rows. The first three came with the class code;
the fourth was in our own UI. Details are in `DEFEND.md`.

1. **`/debug/slots` was public.**
   - Before: it passed llama-server's slot dump to the internet. That is other
     users' prompt sizes, settings and seeds.
   - Now: slot id, context size and busy only. Internal addresses are gone
     from `/debug/config`, and `-c expose_debug=false` turns the routes off.
2. **Typed control tokens.**
   - Before: llama-server parses `<|im_start|>` written inside a message as the
     real control token. We measured it: one token, not seven. A user could
     forge a system turn.
   - Now: the gateway turns markers into plain text before the prompt is built.
3. **Token estimates.**
   - Before: the budget estimated input at 4 characters per token. Qwen gives
     every digit its own token, so a prompt of numbers is several times its
     estimate.
   - Now: the gateway settles each answer with llama-server's real count, and
     charges any overrun.
4. **User IDs.**
   - Before: the UI generated IDs with 32 random bits, and with no login the ID
     is the only key to a user's chats.
   - Now: 128 random bits, and Settings says to keep the ID private.

### 8. Cost, and what production would do (12:45-13:45)

Say:
- "Running, it costs about $1.40 an hour plus the Managed Instances fee. A
  10-hour demo day is about $20 of the $100-130 budget." (Check the fee for
  g5.xlarge on the ECS Managed Instances pricing page.)
- "Production would use vLLM or SGLang: paged KV cache, chunked prefill and
  prefix caching. It would also autoscale the GPU pool on queue depth. Our
  gateway's admission rule would stay the same."

### 9. Numbers for the TAs (13:45-14:15)

Slide: the "two tests" table from `numbers-aws.md`.

Say:
- "Containment is [250] arrivals in 240 s, half of capacity. Every request
  should get a 200."
- "Collapse is [375] in 60 s, three times capacity. Expect 200s up to
  capacity, and 429s for the rest. No 5xx."
- "The files use arrivalCount. If you want arrivalRate, it has to be a whole
  number in Artillery 2, and the sheet gives the nearest ones."

## If something breaks

| Problem | What to do |
|---|---|
| GPU deploy fails: no quota or no g5 capacity | Deploy `-c use_gpu=false` (CPU only) and calibrate again. Show segment 6 on the laptop bench. |
| The UI does not load | CloudFront can need a few minutes after a deploy, so try `$UI_URL` again. The ALB serves only the API. Meanwhile show the same UI on the laptop bench. |
| Artillery is not installed on the demo machine | Show `load-test/results/aws-collapse.txt` and the summary at the end of `numbers-aws.md`, both from the morning run. |
| Terminal B cannot find the GPU task | Stop it in the ECS console (cluster > GPU service > Tasks > Stop) and run `break_scenarios.py run G --no-stop` to watch. |
| Anything on AWS fails mid-talk | Switch to the laptop bench: same UI, fake pools, every failure state on demand (`python scripts/ui_bench.py set gpu down\|error\|crash\|ok`). |

## After the talk

- Leave the stack up until the TAs have run their tests. Agree on a time.
- Tear down (RUNBOOK step 12), then check the bill a day later.
