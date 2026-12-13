# Gateway hardening: before and after

Only the gateway changed between the two columns. Same machine, same model
(Qwen3.5-2B Q4_K_M), same llama.cpp build (b12973, the commit pinned in the
inference image), same `llama-server --parallel 4 --ctx-size 8192`, same
professor's Artillery files, all sent through an nginx stand-in for the ALB
with the ALB's 60 s idle timeout (`local/alb.conf`).

Machine: 8-core Ryzen 7 1700X, CPU only. One request alone decodes at
19.9 tokens/s; with 4 at once each gets about 9 (36 tokens/s in total).

## Artillery

| Test | Before | After |
|---|---|---|
| Containment, 12 arrivals in 240 s | 12 × 200, median 10.4 s | 12 × 200, median 10.4 s |
| Collapse, 30 arrivals in 60 s, as shipped (cache on) | 30 × 200 in 0.0 s: every answer was a cache hit, the model never ran | not applicable: the cache is opt-in now |
| Collapse, 30 arrivals in 60 s, model really used | 13 × 200, 5 × 429, **12 × 504** | **16 × 200, 14 × 429, 0 × 5xx** |

After, in the collapse run:
- Every 429 was answered in 0.01 s with a `Retry-After` of 1-8 s.
- Every 200 finished naturally (`finish_reason` `length` or `stop`). None was cut short by a deadline.
- The slowest 200 took 41 s, inside the gateway's 50 s deadline and the 60 s idle timeout.

Before, 12 requests waited inside llama-server, out of the gateway's sight,
until the load balancer gave up at 60 s. The gateway still finished them
afterwards, for nobody: the slowest at 79 s.

Raw files: `baseline-*.json|txt` (before), `after-*.json|txt` (after).

## The final code, at calibrated rates

The class's files assume one CPU deployment's speed. The final run first
measured this machine with `scripts/calibrate_load_tests.py` (4 slots, 25.2 s
per 200-token answer with all busy: 0.16 requests/s), then ran both tests at
the rates it set: half of capacity and three times capacity.

| Test | Arrivals | Answered | 429 | 5xx | Client failures | Answers: median / p95 | Refusals |
|---|---:|---:|---:|---:|---:|---|---|
| Containment | 19 in 240 s | 19 | 0 | 0 | 0 | 10.2 / 11.7 s | |
| Collapse | 29 in 60 s | 16 | 13 | 0 | 0 | 33.9 / 39.7 s | under 0.05 s |

The run covered:
- the gateway as committed, with the debug routes redacted;
- the token budget settled with llama-server's real counts;
- chat-template markers neutralized.

Files:
- `numbers-local.md`: the measurement, the rates, the commands and these results.
- `final-local-*.json|txt`: Artillery's own reports.
- `local-calibrated/`: the two Artillery files that were run.

## Capacity numbers (`scripts/measure_throughput.py --slots 4`)

| | Before | After |
|---|---|---|
| Max sustainable rate reported | 140.52 requests/s | 0.18 requests/s |
| Why | the script sends the same prompt every time, so the response cache answered | the cache is opt-in; 22.0 s per request with all 4 slots busy |
| Gateway's own live estimate, `GET /v1/capacity` | none | 0.173 requests/s (23.1 s per request at load) |

`/v1/capacity` also proposes Artillery settings from the live numbers:
21 arrivals in 240 s (containment, half of capacity) and 31 in 60 s
(collapse, 3× capacity) on this machine.

## Fault injection

| Probe | Before | After |
|---|---|---|
| `messages: []` | 500 | 400 `invalid_request` |
| Prompt longer than a slot's context | 400, but the user's token budget was not refunded, so their next requests got 429 | 400, budget refunded |
| 8 long requests at once, 4 slots | 4 run, 4 wait hidden inside llama-server (`requests_deferred 4`) for about 70 s: 504 behind a load balancer | 4 × 200, and 4 × 429 with `Retry-After` in 0.1 s; llama-server never queues (`requests_deferred 0`) |
| llama-server killed mid-answer, JSON request | 500 | restarts on the fallback pool: 200, `attempts: 2` |
| llama-server killed mid-answer, streaming | stream cut after 46 tokens, no error, no end event | `reset` event, the answer restarts on the fallback pool, ends with `done` |
| No inference at all: `POST /v1/chat` | 503 | 503 with `Retry-After: 10`, after waiting 5 s for a pool to recover |
| No inference at all: `/debug/slots` | 500 | 200 `[]` |
| No inference at all: `/debug/metrics` | connection dropped | 200 |
| Slots the gateway assumes | 16, against 4 real | 4, equal to `--parallel` |

New behaviour with no "before" measurement:
- **Client hangs up:** generation stops at once and the slot is freed (checked at the socket level).
- **Waiting in line:** a streaming client in the queue sees its position and an ETA right away, then every 5 s.
- **Fair queuing:** with several users, the next free slot goes to the user who has used the fewest tokens.
- **Deadline:** a non-streaming answer that reaches the gateway's own deadline returns the text done so far instead of a 504.

The remaining 5xx is deliberate. When no inference pool is reachable at all,
the gateway answers 503 Service Unavailable with `Retry-After`, the status
HTTP defines for this case; a 429 would wrongly blame the client. With a GPU
pool plus a CPU fallback pool, this needs both pools down at the same time.

## Four bugs the new tests caught during the rewrite

1. **Admission race.** The gateway decided "admit" and joined the queue in
   two steps with an `await` between them. 8 simultaneous requests all passed
   admission before any had joined the queue. Fixed by making it one step.
2. **Leaked upstream connection.** When a streaming client left, the task
   reading from llama-server was cancelled three times. The later cancels
   interrupted httpx while it was closing the socket, so llama-server kept
   generating for nobody (seen in `netstat`: the connection stayed
   ESTABLISHED). Fixed by cancelling exactly once.
3. **A speed model blind to concurrency.** The gateway learned 19.9 tokens/s
   from requests that ran alone. With 4 at once each gets about 9, so it
   queued requests that could never start in time; they got their 429 after
   30 s instead of at once. Now the time per token is modelled as
   `a + b × (requests running)`, fitted online from llama-server's own
   timings (0.030 s + 0.018 s per running request on this machine).
4. **Guessing answer length from other prompts.** A few one-line answers
   made 300-token essays look like 75-token ones. The gateway now plans for
   `max_tokens`, the client's own upper bound. An answer that ends early
   frees its slot early, so the queue only moves faster than promised.

## Tests

When this report was first written, `pytest` ran 27 tests. The suite has
since grown to 71:

| Group | Tests | What they cover |
|---|---:|---|
| Unit | 22 | Scheduler math, the latency model, the fair queue, circuit breakers, the token bucket (refunds and overruns), context fitting |
| End-to-end | 21 | The real gateway process against fake llama-servers that crash, stall, refuse connections, report "loading", or are slow |
| CDK stack | 15 | The synthesized stack, with no AWS account |
| Scripts | 7 | Calibration, the Artillery summary, scenario G's pool watcher |
| UI page | 6 | The page, its CSP and its routes |

`node --test tests/ui/markdown.test.js` adds 28 tests of the Markdown
renderer.

The end-to-end suite has two global checks:
- it fails if the gateway ever prints a traceback;
- every failure-path test ends by checking that no slot is left busy or
  queued, and that no llama-server is still generating.

## Reproduce

```
llama-server --model models/Qwen3.5-2B-Q4_K_M.gguf --host 127.0.0.1 --port 8080 --parallel 4 --ctx-size 8192 --metrics --jinja --temp 0.7 --top-p 0.8 --top-k 20 --min-p 0.0
docker compose up -d --build
python scripts/measure_throughput.py --url http://localhost:8081 --slots 4
git show a909f9e:Week-12/capstone-llm-serving/load-test/load-test-containment.yml > load-test/class-containment.yml
git show a909f9e:Week-12/capstone-llm-serving/load-test/load-test.yml > load-test/class-collapse.yml
artillery run --target http://localhost:8081 load-test/class-containment.yml   # 12 arrivals in 240 s
artillery run --target http://localhost:8081 load-test/class-collapse.yml      # 30 arrivals in 60 s
python -m pytest tests/
```

The before/after columns used the class's files as shipped (commit a909f9e);
`load-test/load-test*.yml` now hold the rates calibrated for the cloud stack.

The final run, at rates calibrated for this machine:

```
python scripts/calibrate_load_tests.py --url http://localhost:8081 --label local --emit load-test/results/local-calibrated
artillery run --target http://localhost:8081 --output load-test/results/final-local-containment.json load-test/results/local-calibrated/load-test-containment.yml
artillery run --target http://localhost:8081 --output load-test/results/final-local-collapse.json load-test/results/local-calibrated/load-test.yml
python scripts/summarize_artillery.py "load-test/results/final-local-*.json" --append load-test/results/numbers-local.md
```

The "before" gateway image is kept as `capstone-llm-serving-gateway:baseline`.
