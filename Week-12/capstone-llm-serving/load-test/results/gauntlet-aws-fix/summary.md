# The gauntlet: http://LlmSer-Publi-4AitBpqfIfxd-131590341.us-east-1.elb.amazonaws.com

Run 2026-12-16 21:07 by `scripts/gauntlet.py`. Capacity C = 0.455 answers/s over 16 slots (measured with every slot busy).
A stage passes with no 5xx, no client-side failure, every slot free afterwards, every request answered below capacity, and 429s at once (p95 under 2 s) above it.

| Stage | Requests | 2xx | 429 | Other 4xx | 5xx | Client failures | Answers p50/p95/max | 429 p95 | Peak waiting inside llama-server | Drained in | Verdict |
|---|---:|---:|---:|---:|---:|---:|---|---:|---:|---:|---|
| class-containment | 12 | 12 | 0 | 0 | 0 | 0 | 15.5/16.5/16.7 s | - | 0 | 0 s | **PASS** |
| class-collapse | 30 | 30 | 0 | 0 | 0 | 0 | 24.6/43.9/44.6 s | - | 0 | 0 s | **PASS** |
| containment | 55 | 55 | 0 | 0 | 0 | 0 | 16.8/29.4/31.6 s | - | 0 | 3 s | **PASS** |
| collapse | 82 | 54 | 28 | 0 | 0 | 0 | 43.9/69.6/77.7 s | 0.05 s | 0 | 0 s | **PASS** |
| ramp | 645 | 210 | 435 | 0 | 0 | 0 | 51.6/73.9/83.0 s | 0.05 s | 0 | 0 s | **PASS** |
| fixed-100 | 6000 | 57 | 5943 | 0 | 0 | 0 | 49.5/81.7/82.8 s | 0.05 s | 0 | 31 s | **PASS** |
| stampede | 300 | 20 | 280 | 0 | 0 | 0 | 31.3/48.5/49.2 s | 0.04 s | 0 | 0 s | **PASS** |
| day-replay | 246 | 125 | 121 | 0 | 0 | 0 | 49.5/72.4/79.2 s | 0.06 s | 0 | 0 s | **PASS** |
| mixed | 164 | 116 | 48 | 0 | 0 | 0 | 29.4/61.7/100.1 s | 0.06 s | 0 | 0 s | **FAIL**: probe 'forged control tokens': {'ReadTimeout': 1}; probe 'zero-width and emoji': {'ReadTimeout': 1}; probe 'unknown conversation': {'ReadTimeout': 1} |
| retry-storm | 56 | 56 | 0 | 0 | 0 | 0 | 25.7/44.2 s | - | - | 0 s | **PASS** |
| hangups | 64 | 0 | 16 | 0 | 0 | 48 | - | 0.29 s | - | 3 s | **PASS** |
| kill-inference | 77 | 77 | 0 | 0 | 0 | 0 | 26.6/39.0/40.1 s | - | 0 | 0 s | **PASS** (back to full strength in 2 s) |
| kill-gateway | 77 | 77 | 0 | 0 | 0 | 0 | 25.6/41.4/44.1 s | - | 0 | 1 s | **PASS** (back to full strength in 2 s) |

- **class-containment**: Week 12: the class file as shipped, 12 in 240 s
- **class-collapse**: Week 12: the class file as shipped, 30 in 60 s
- **containment**: Week 12 TA test at our rate: 0.5 x C for 240 s
- **collapse**: Week 12 TA test at our rate: 3 x C for 60 s
- **ramp**: Weeks 3-4: warm-up, ramp, peak 5 x C for 3 min, ramp down
- **fixed-100**: Weeks 4 and 11: 100 arrivals a second for 60 s
- **stampede**: Midterm: a flash crowd, 300 arrivals in 2 s
- **day-replay**: Weeks 10-11: a day's traffic, busiest hour at 4 x C
- **mixed**: Weeks 3 and 12: 2 x C of real-world mixed traffic, hostile requests alongside
- **retry-storm**: Clients that ignore Retry-After: a 429 is retried at once, 5 times
- **hangups**: Week 12: streams abandoned after one token, clients that give up after 3 s
- **kill-inference**: Weeks 11-12: ECS stops a llama-server task under 0.7 x C
- **kill-gateway**: Weeks 11-12: ECS stops a gateway task under 0.7 x C

Hostile and malformed requests during `mixed` (status: count):

- 10 KB user_id: 6 x 400
- 200 messages: 6 x 400
- 300 KB message: 6 x 400
- GET on /v1/chat: 6 x 405
- ask for the system prompt: 6 x 400
- client system turn: 6 x 400
- content is a number: 6 x 400
- empty body: 6 x 400
- forged control tokens: 5 x 200, 1 x ReadTimeout
- invalid JSON: 6 x 400
- max_tokens 'abc': 6 x 400
- max_tokens -5: 6 x 400
- max_tokens 100000: 6 x 400
- messages is a string: 6 x 400
- no messages: 6 x 400
- path traversal: 6 x 404
- temperature 99: 6 x 400
- unknown conversation: 5 x 200, 1 x ReadTimeout
- unknown role: 6 x 400
- unknown route: 6 x 404
- zero-width and emoji: 4 x 200, 1 x 429, 1 x ReadTimeout

The ALB's own counts over the whole run (CloudWatch): ELB_5XX 0, Target_5XX 0, ELB_502 0, ELB_503 0, ELB_504 0, RequestCount 11567
