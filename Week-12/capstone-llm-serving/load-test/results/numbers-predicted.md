# Load-test numbers: predicted for the GPU + CPU fallback stack from its SPEC defaults, before measurement

Generated 2026-12-12 20:54 by `scripts/calibrate_load_tests.py`.

## Capacity

| Pool | Slots | Seconds per answer, alone | Seconds per answer, all slots busy | Tokens/s per request, alone / all busy | Max sustainable rate | Samples |
|---|---:|---:|---:|---:|---:|---:|
| gpu (closed) | 8 | 1.8 | 4.1 | 120.0 / 50.0 | 1.937 requests/s | prior |
| cpu (closed) | 4 | 14.6 | 27.0 | 15.0 / 7.8 | 0.148 requests/s | prior |

Max sustainable rate = Σ slots ÷ seconds per answer with all slots busy = **2.09 requests/s** (417 tokens/s at 200 tokens per answer). Answers are planned at the full 200 tokens, so this is a floor: shorter answers free their slots sooner.

## The two tests

| File | `duration` | `arrivalCount` | Rate | Share of capacity | Expected |
|---|---:|---:|---:|---:|---|
| `load-test-containment.yml` | 240 | 250 | 1.04/s | 50% | every request answered (200); at most 4.3 slots busy |
| `load-test.yml` | 60 | 375 | 6.25/s | 3.0× | answers up to capacity, the rest 429 + Retry-After at once; no 5xx |

Both files set `arrivalCount` over `duration`, not `arrivalRate`: Artillery 2 needs a whole-number `arrivalRate` (a fraction such as 1.5 stops the run at once with `AssertionError: 1.5 === 2`). If your configuration takes `arrivalRate`, the nearest whole numbers are: containment `arrivalRate: 1` for 240 s (240 arrivals, 48% of capacity); collapse `arrivalRate: 6` for 60 s (360 arrivals, 2.9× capacity).

Per-user budget: Artillery sends everything as `artillery`. Containment uses about 16,250 tokens/min of its 120,000 (14%). In the collapse test only answered requests spend tokens (a refusal is refunded at once), about 32,526/min, so its 429s come from capacity (`overloaded`), not from the per-user limit.

## Run them

```
artillery run --target http://$ALB_DNS --output load-test/results/predicted-containment.json load-test/load-test-containment.yml
artillery run --target http://$ALB_DNS --output load-test/results/predicted-collapse.json load-test/load-test.yml
python scripts/summarize_artillery.py "load-test/results/predicted-*.json" --append load-test/results/numbers-predicted.md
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
