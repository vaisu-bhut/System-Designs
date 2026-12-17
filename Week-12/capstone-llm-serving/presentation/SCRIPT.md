# Speaking script: 12 minutes, two presenters

The deck: https://claude.ai/artifact/4WF5BdquM9yVSa6Vu9gai5 (also
`presentation/Design-Claude.pptx`). The talk is slides 1–14; slides 15–36 are
the appendix, which is our written report. We show no live demo.

| | Presenter 1 | Presenter 2 |
|---|---|---|
| Slides | 1–7: the problem, the product, how it works | 8–14: AWS results, failures, security, cost, numbers |
| Time | about 5 min 45 s | about 5 min 35 s |
| Questions | design, capacity, admission, GPU | load tests, failures, security, cost |

Total about 11 min 20 s, which leaves 40 seconds of slack in the 12 minutes.

## How to learn it

- Don't memorize every word. Learn the **bold line** on each slide and the
  numbers. The rest is you explaining what is on the screen.
- Point at the screen when you say a number. The numbers are on the slides.
- Say "last night" about the AWS runs. They ran on the evening of 16 December.
- Before the talk, replace every [bracketed] number with the morning's
  calibration (see `TA_SUBMISSION.md`), in the deck and here.

### Numbers to know cold

**Presenter 1**
- 11,567 requests on AWS, 0 × 5xx
- Laptop collapse: 30 requests → class gateway 12 × 504; ours 16 answered + 14 × 429
- 15 tasks × 4 slots = 60 slots
- 32 slots → 0.84 answers a second; 16 slots → 0.46; 60 slots → about [1.6]
- Gateway deadline 100 s < load balancer 120 s

**Presenter 2**
- Containment 55 of 55; collapse 54 answered + 28 × 429, refusals in 0.05 s
- Memory bug: 57 MB per prompt, 8 GB limit, 0.2 tokens a second, fix `--cache-ram 0`
- Kill tests: 77 of 77, twice
- Five security holes; the secret: 4 of 4 → 0 of 4
- $3.13 an hour for 60 slots
- TAs: containment [190] in 240 s, collapse [290] in 60 s

---

## Presenter 1 (slides 1–7)

### Slide 1 · Design Claude (40 s)

**"A chat service that never answers with a 5xx."**

> Hi, we are [names]. This is Design Claude: a Claude-style chat service,
> running a 2-billion-parameter model on AWS.
>
> The model was the easy part. Our goal was a system that never answers with
> a 5xx.
>
> When it is full, it says so at once: a 429, with when to come back. When a
> server dies, the others pick up the work.
>
> And we can prove it. Last night we sent 11,567 requests at it on AWS, and
> killed servers on purpose. The load balancer counted zero server errors.

### Slide 2 · Same overload, two endings (50 s)

**"A 429 is not a failure. It is an honest answer in milliseconds."**

> Here is why that matters. This is the class's own collapse test, on one
> laptop: 30 requests in a minute, three times what the model can answer.
>
> *(point at the top bar)* With the class gateway, 12 requests waited inside
> llama-server, out of sight, until the load balancer gave up: 504s. And the
> model kept writing those answers, for nobody.
>
> *(point at the bottom bar)* Same test, our gateway: 16 answers, 14 instant
> refusals, zero 5xx.
>
> A 429 is not a failure. It is an honest answer in milliseconds, and
> Retry-After tells the client when to come back.

### Slide 3 · What we built (35 s)

**"A real chat app, and the same API the TAs are testing."**

> What we built is a real chat app. It streams Markdown, tables and code. It
> can think, with its own token budget. And Stop really stops the generation.
>
> The panel on the right is the system itself: the pools, the slots, and what
> happened to every request in the last minute.
>
> The same API is what the TAs are load-testing right now. We won't demo it;
> let's look at how it works.

### Slide 4 · One CDK stack, two inference pools (70 s)

**"Follow one request from left to right."**

> Follow a request from left to right.
>
> The browser loads the UI from CloudFront. Only the API goes to the public
> load balancer, and that is exactly where the TAs' Artillery hits.
>
> Two gateway tasks do the real work: admission, a fair queue, and failover.
>
> Behind an internal load balancer sit the llama-server pools. The design has
> a GPU pool and a CPU pool. AWS hasn't approved our GPU quota yet, so today
> it runs the CPU pool: 15 Fargate tasks, four slots each, 60 slots.
>
> Around them: Redis shares the rate limits between the gateways, DynamoDB
> keeps the conversations, telemetry goes through SQS to a Lambda, and
> CloudWatch has the dashboard and the alarms.
>
> It is all one CDK stack, and one flag, use_gpu, turns the GPU pool on.

### Slide 5 · Three planned endings (55 s)

**"Every request ends in an answer, a fast 429, or a restart. Never a 504."**

> Every request has three planned endings.
>
> First we check it: its size, the safety filter, the user's token budget.
>
> Then admission. For each pool, the gateway predicts the wait and the answer
> time, from llama-server's own timings. If nothing can finish in time, it
> refuses right there, with a 429.
>
> Otherwise the request joins a fair queue: the next free slot goes to the
> user who has used the fewest tokens. Then it streams.
>
> If a server dies in the middle of an answer, the same request restarts on
> another server. And at the deadline, the user gets the text so far. Never a
> 504.

### Slide 6 · One formula for capacity (45 s)

**"Capacity is slots divided by seconds per answer."**

> Capacity comes from one formula: slots divided by seconds per answer.
> That's Little's Law, the same rule as the Week 4 connection pool.
>
> On AWS we measured it. 32 slots gave 0.84 answers a second. 16 slots gave
> 0.46. So today's 60 slots give about [1.6], and that is the number our load
> tests are built from.
>
> One catch *(point at 1.7×)*: slots share a CPU, so more slots make every
> answer slower. That's why we always measure with every slot busy, never one
> request alone.

### Slide 7 · A refusal in milliseconds, never a timeout (50 s, then hand over)

**"Refuse in milliseconds. Never time out."**

> The key rule: refuse in milliseconds, never time out. A timeout costs the
> user two minutes, and it costs us a slot for nothing.
>
> So the timeouts nest. *(point at the bars)* The gateway's own deadline, 100
> seconds, is shorter than the load balancer's 120. So the gateway always
> answers first, with the text so far if it must.
>
> Before this design, the class's collapse test gave twelve 504s. On AWS last
> night: zero 5xx in 11,567 requests.
>
> **Hand-off:** "[Presenter 2] will show you what those runs looked like."

---

## Presenter 2 (slides 8–14)

### Slide 8 · What the class's Artillery tests showed (55 s)

**"Every request answered, or refused in a twentieth of a second."**

> Thanks. These are the class's two tests, run against our load balancer on
> AWS last night.
>
> Containment, half of capacity: all 55 requests answered.
>
> Collapse, three times capacity: 54 answered at full speed, 28 turned away.
> And 95 percent of those refusals came back in under a twentieth of a
> second.
>
> Zero 5xx, and nothing left hiding in llama-server's own queue. Across all 13
> stages of our test suite, 11,567 requests, the load balancer counted zero
> server errors.
>
> The TAs' runs today are the same shape, on a stack almost four times
> bigger.

### Slide 9 · The bug only the cloud could show us (70 s)

**"One default setting ate the whole 8 GB. One flag fixed it."**

> Testing on AWS found one bug that no laptop test could. In our first full
> run, some answers suddenly took 16 minutes.
>
> The cause was llama-server's prompt cache. By default it may use 8
> gigabytes, which is our whole task, and it kept about 57 megabytes for
> every prompt.
>
> *(point at the red lines)* Each red line is one server. Memory climbs until
> it hits the limit. Then the model itself is pushed out of memory, and every
> token is read back from disk: 24 gigabytes every three minutes. The speed
> drops to 0.2 tokens a second.
>
> We reproduced it on a laptop with the same image. The fix is one flag:
> cache-ram zero. *(point at the blue lines)* After the fix: flat, under two
> gigabytes, for the whole run.

### Slide 10 · What breaks, and what users see (55 s)

**"Every failure we planned for, and the test that proves it."**

> Here is every failure we planned for, and how we proved each one.
>
> Overload: the collapse test. We stopped a llama-server task in the middle
> of a test on AWS: all 77 requests answered. We stopped a gateway task:
> again, 77 out of 77.
>
> A crash in the middle of an answer restarts the same request on another
> server. A user who closes the tab stops the generation and frees the slot
> at once. Malformed or hostile requests get a 400 or a 404, with the reason.
>
> Only when every inference server is down is there a 5xx, and it is a
> planned 503, with Retry-After.

### Slide 11 · Five ways it could still break (50 s)

**"Here is how it could still break, honestly."**

> And here is how it could still break, honestly.
>
> User IDs are chosen by the client, so many fake IDs each get a fresh
> budget. Capacity still caps the total.
>
> Very long prompts slow every slot.
>
> Under heavy overload from many users, our fair queue makes the heaviest user
> wait, up to 60 seconds, before a 429. The fix is aging.
>
> Killing a gateway halves capacity until ECS replaces it. And if every
> inference task is stopped, everyone gets a 503 with Retry-After.
>
> The right column is what production would add for each.

### Slide 12 · Five security holes, found and closed (45 s)

**"We attacked it ourselves and closed five holes."**

> We also attacked it ourselves, and closed five holes.
>
> The debug route leaked other users' settings. Users could type real control
> tokens and forge a system turn. Token estimates undercharged prompts made of
> digits by five times. Generated user IDs were guessable.
>
> And the one we found last night on AWS: with thinking on, the model leaked
> a secret staff code in its reasoning, which the old filter never checked.
> Now the answer and the reasoning are both checked, before a single
> character of the secret leaves the gateway.

### Slide 13 · $3.13 an hour for 60 slots (30 s)

**"About five hundredths of a cent per answer."**

> Cost: 60 CPU slots run about $3.13 an hour. So a 200-token answer costs
> about five hundredths of a cent.
>
> Production would add vLLM for better batching, autoscaling on queue depth,
> real logins and a firewall, and it would keep secrets out of the model's
> context entirely. A GPU pool, once AWS approves the quota, would be about
> three times cheaper per answer.

### Slide 14 · The numbers for your Artillery runs (30 s)

**"Containment [190] in 240 seconds. Collapse [290] in 60 seconds."**

> For the TAs: containment is [190] requests over 240 seconds, half of our
> capacity, and every one should get a 200.
>
> Collapse is [290] in 60 seconds, three times capacity. Expect 200s up to
> capacity, instant 429s for the rest, and no 5xx. Both files use
> arrivalCount.
>
> Thank you. We are happy to take questions.

---

## Questions: short answers

Answer in one or two sentences, then stop. If a question goes deeper, open
the appendix slide named here. `DEFEND.md` has more answers with the evidence.

**Presenter 1 takes these**

- **Why not just autoscale?** A new task needs a minute or two to start and
  load the model, and a spike is over by then. Admission handles the spike
  now; autoscaling on queue depth is what production adds. (Slide 13)
- **Why is a 429 acceptable?** It means "come back later", and Retry-After
  says when. A 5xx means something is broken, and our alarms page on those.
  (Slide 2)
- **Why CPU and not GPU?** The account's GPU quota is 0. We asked AWS for it
  on 16 December, and the request is still open. One flag, use_gpu, turns the
  GPU pool on; a g5.xlarge should give about 1.9 answers a second by itself.
  (Slides 6, 33)
- **How did you get the capacity number?** We fill every slot at once and
  time the answers: slots divided by seconds per answer. The calibration
  script writes the Artillery numbers from that. (Slides 6, 18)
- **Why llama.cpp and not vLLM?** The project's model is a GGUF file, and
  llama.cpp runs it on CPU and GPU alike. vLLM is the production choice on
  GPUs; our gateway would stay the same in front of it.
- **How does the fair queue work?** The next free slot goes to the user who
  has used the fewest tokens (VTC, from OSDI 2024). Artillery sends
  everything as one user, so for the TAs it is first come, first served.
  (Slide 19)

**Presenter 2 takes these**

- **What if the TAs send more than three times capacity?** The same: answers
  up to capacity and fast 429s for the rest. Our gauntlet sent 6,000
  requests at 100 a second: 0 × 5xx. (Slide 28)
- **What was the hardest bug?** The memory one: one default setting of
  llama-server, found only on AWS with Container Insights. (Slides 9, 29)
- **What if Redis goes down?** Each gateway falls back to its own in-memory
  limits. A user could get up to twice their budget until Redis is back. We
  chose availability over strictness.
- **Can someone leak the secret?** It is redacted in the answer and in the
  reasoning, and that held in every live test. The honest answer: the real
  fix is to keep secrets out of the model's context. (Slides 31, 34)
- **Could you still return a 502?** Two rare cases from an independent
  review: the gateway's keep-alive is shorter than the load balancer's, and
  a deploy during traffic could cut a long answer. Neither happened in 11,567
  requests; both are one-line fixes. (Slide 36)
- **What did it cost to build and test?** The 15-task stack costs about
  $3.13 an hour; we tear it down after every session.

## If something goes wrong on the day

- **The stack isn't up in time:** present anyway. The slides carry the AWS
  results from 16 December; say that the TAs' URL will follow.
- **A TA reports a 5xx:** ask for the time. CloudWatch has the alarm, and the
  gateway's logs name the cause. Don't guess on stage.
- **The clock runs short:** cut the last paragraph of slide 11 and the second
  paragraph of slide 13. Never cut slide 14: the TAs need those numbers.
