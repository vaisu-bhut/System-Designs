# The gauntlet: http://LlmSer-Publi-4AitBpqfIfxd-131590341.us-east-1.elb.amazonaws.com

Run 2026-12-16 19:46 by `scripts/gauntlet.py`. Capacity C = 0.837 answers/s over 32 slots (measured with every slot busy).
A stage passes with no 5xx, no client-side failure, every slot free afterwards, every request answered below capacity, and 429s at once (p95 under 2 s) above it.

| Stage | Requests | 2xx | 429 | Other 4xx | 5xx | Client failures | Answers p50/p95/max | 429 p95 | Peak waiting inside llama-server | Drained in | Verdict |
|---|---:|---:|---:|---:|---:|---:|---|---:|---:|---:|---|
| class-containment | 12 | 12 | 0 | 0 | 0 | 0 | 13.0/16.5/16.7 s | - | 0 | 0 s | **PASS** |
| class-collapse | 30 | 30 | 0 | 0 | 0 | 0 | 17.9/30.0/30.6 s | - | 0 | 0 s | **PASS** |
| containment | 100 | 100 | 0 | 0 | 0 | 0 | 16.2/30.0/31.1 s | - | 0 | 0 s | **PASS** |
| collapse | 151 | 97 | 54 | 0 | 0 | 0 | 46.6/69.6/71.5 s | 30.04 s | 0 | 0 s | **FAIL**: 429 p95 30.0 s |
| ramp | 1185 | 405 | 780 | 0 | 0 | 0 | 50.5/71.0/73.4 s | 0.05 s | 0 | 0 s | **PASS** |
| fixed-100 | 6000 | 97 | 5903 | 0 | 0 | 0 | 43.1/65.5/72.9 s | 0.05 s | 0 | 0 s | **PASS** |
| stampede | 300 | 32 | 268 | 0 | 0 | 0 | 41.4/99.7/100.0 s | 0.04 s | 0 | 3 s | **PASS** |
| day-replay | 453 | 159 | 294 | 0 | 0 | 0 | 63.0/99.7/100.1 s | 0.06 s | 0 | 3 s | **PASS** |
| mixed | 301 | 156 | 145 | 0 | 0 | 0 | 43.1/99.7/100.2 s | 0.05 s | 0 | 3 s | **FAIL**: probe 'unknown conversation': {'ReadTimeout': 16}; probe 'forged control tokens': {'ReadTimeout': 2}; probe 'zero-width and emoji': {'ReadTimeout': 11} |
| retry-storm | | | | | | | | | | | not run yet |
| hangups | | | | | | | | | | | not run yet |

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

Hostile and malformed requests during `mixed` (status: count):

- 10 KB user_id: 25 x 400
- 200 messages: 25 x 400
- 300 KB message: 25 x 400
- GET on /v1/chat: 25 x 405
- ask for the system prompt: 25 x 400
- client system turn: 25 x 400
- content is a number: 25 x 400
- empty body: 25 x 400
- forged control tokens: 20 x 200, 3 x 429, 2 x ReadTimeout
- invalid JSON: 25 x 400
- max_tokens 'abc': 25 x 400
- max_tokens -5: 25 x 400
- max_tokens 100000: 25 x 400
- messages is a string: 25 x 400
- no messages: 25 x 400
- path traversal: 25 x 404
- temperature 99: 25 x 400
- unknown conversation: 7 x 200, 2 x 429, 16 x ReadTimeout
- unknown role: 25 x 400
- unknown route: 25 x 404
- zero-width and emoji: 12 x 200, 2 x 429, 11 x ReadTimeout
