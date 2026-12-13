# Load-test numbers: measured 2026-12-12

Generated 2026-12-12 20:57 by `scripts/calibrate_load_tests.py` against `http://localhost:8081`.

## Capacity

| Pool | Slots | Seconds per answer, alone | Seconds per answer, all slots busy | Tokens/s per request, alone / all busy | Max sustainable rate | Samples |
|---|---:|---:|---:|---:|---:|---:|
| primary (closed) | 4 | 11.6 | 25.2 | 19.5 / 8.4 | 0.159 requests/s | 14 |

Max sustainable rate = Σ slots ÷ seconds per answer with all slots busy = **0.16 requests/s** (32 tokens/s at 200 tokens per answer). Answers are planned at the full 200 tokens, so this is a floor: shorter answers free their slots sooner.

## The two tests

| File | `duration` | `arrivalCount` | Rate | Share of capacity | Expected |
|---|---:|---:|---:|---:|---|
| `load-test-containment.yml` | 240 | 19 | 0.08/s | 50% | every request answered (200); at most 2.0 slots busy |
| `load-test.yml` | 60 | 29 | 0.48/s | 3.0× | answers up to capacity, the rest 429 + Retry-After at once; no 5xx |

Both files set `arrivalCount` over `duration`, not `arrivalRate`: Artillery 2 needs a whole-number `arrivalRate` (a fraction such as 1.5 stops the run at once with `AssertionError: 1.5 === 2`). If your configuration takes `arrivalRate`, the nearest whole numbers are: containment none fits (0.08/s; `arrivalRate: 1` would be 6.3× capacity), so keep `arrivalCount`; collapse none fits (0.48/s; `arrivalRate: 1` would be 6.3× capacity), so keep `arrivalCount`.

Per-user budget: Artillery sends everything as `artillery`. Containment uses about 1,235 tokens/min of its 24,000 (5%). In the collapse test only answered requests spend tokens (a refusal is refunded at once), about 2,478/min, so its 429s come from capacity (`overloaded`), not from the per-user limit.

## Measurement (`measure_throughput.py` phases)

| Phase | Requests ok / failed | Output tokens, median | Time to first token, median | Tokens/s per request, median | Seconds per request, median |
|---|---:|---:|---:|---:|---:|
| One request alone | 3 / 0 | 200 | 110 ms | 18.1 | 11.1 |
| 4 at once (all slots busy) | 8 / 0 | 200 | 321 ms | 8.3 | 24.6 |

## Run them

```
artillery run --target http://localhost:8081 --output load-test/results/final-local-containment.json load-test/results/local-calibrated/load-test-containment.yml
artillery run --target http://localhost:8081 --output load-test/results/final-local-collapse.json load-test/results/local-calibrated/load-test.yml
python scripts/summarize_artillery.py "load-test/results/final-local-*.json" --append load-test/results/numbers-local.md
```

Wait until `/v1/status` shows no busy slots between the two runs. The last command adds the results to this sheet.

## What to watch on `/metrics`

| Metric | During containment | During collapse |
|---|---|---|
| `gateway_requests_total{status="200"}` | rises with every arrival | rises at capacity |
| `gateway_requests_total{status="429"}`, `gateway_rejections_total{reason}` | flat | the excess, at once (`overloaded`) |
| `gateway_requests_total{status=~"5.."}` | 0 | 0 |
| `gateway_queue_wait_seconds` | near 0 | bounded by `queue_max_wait_s` |
| `llamacpp:requests_processing{pool}` | a few slots busy | every slot busy |
| `llamacpp:requests_deferred{pool}` | 0 | 0: nothing waits hidden inside llama-server |

## Results: runs from 2026-12-12 20:57 to 21:03

| Run | Requests | Answered (2xx) | Turned away (429) | Other 4xx | 5xx | Client failures | Answers: median / p95 / max | Refusals: median / p95 / max |
|---|---:|---:|---:|---:|---:|---:|---|---|
| final-local-collapse | 29 | 16 | 13 | 0 | 0 | 0 | 33.9 / 39.7 / 40.4 s | 0.0 / 0.0 / 0.0 s |
| final-local-containment | 19 | 19 | 0 | 0 | 0 | 0 | 10.2 / 11.7 / 12.5 s | - |

No 5xx and no client-side failures: every request was answered or turned away with a 429.
