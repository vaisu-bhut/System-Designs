# The gauntlet: http://127.0.0.1:8210

Run 2026-12-16 19:34 by `scripts/gauntlet.py`. Capacity C = 0.339 answers/s over 3 slots (measured with every slot busy).
A stage passes with no 5xx, no client-side failure, every slot free afterwards, every request answered below capacity, and 429s at once (p95 under 2 s) above it.

| Stage | Requests | 2xx | 429 | Other 4xx | 5xx | Client failures | Answers p50/p95/max | 429 p95 | Peak waiting inside llama-server | Drained in | Verdict |
|---|---:|---:|---:|---:|---:|---:|---|---:|---:|---:|---|
| class-containment | 1 | 1 | 0 | 0 | 0 | 0 | 19.7/19.7/19.7 s | - | 0 | 0 s | **PASS** |
| class-collapse | 3 | 3 | 0 | 0 | 0 | 0 | 6.2/6.2/20.0 s | - | 0 | 3 s | **PASS** |
| containment | 4 | 4 | 0 | 0 | 0 | 0 | 6.1/6.3/18.5 s | - | 0 | 0 s | **PASS** |
| collapse | 6 | 6 | 0 | 0 | 0 | 0 | 10.2/19.7/34.1 s | - | 0 | 0 s | **PASS** |
| ramp | 49 | 14 | 35 | 0 | 0 | 0 | 13.0/28.9/41.7 s | 12.46 s | 0 | 0 s | **FAIL**: 429 p95 12.5 s |
| fixed-100 | 600 | 6 | 594 | 0 | 0 | 0 | 13.0/17.5/35.4 s | 0.00 s | 0 | 0 s | **PASS** |
| stampede | 30 | 5 | 25 | 0 | 0 | 0 | 13.2/17.9/35.3 s | 0.00 s | 0 | 0 s | **PASS** |
| day-replay | 29 | 12 | 17 | 0 | 0 | 0 | 13.0/27.7/39.3 s | 7.71 s | 0 | 0 s | **FAIL**: 429 p95 7.7 s |
| mixed | 12 | 9 | 3 | 0 | 0 | 0 | 9.8/19.3/27.6 s | 6.06 s | 0 | 3 s | **FAIL**: 429 p95 6.1 s |
| retry-storm | 46 | 8 | 38 | 0 | 0 | 0 | 13.0/27.9 s | 8.96 s | - | 3 s | **FAIL**: 429 p95 9.0 s |
| hangups | 12 | 0 | 4 | 0 | 0 | 8 | - | 2.01 s | - | 3 s | **PASS** |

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

- 10 KB user_id: 4 x 400
- 200 messages: 4 x 400
- 300 KB message: 4 x 400
- GET on /v1/chat: 4 x 404
- ask for the system prompt: 4 x 400
- client system turn: 4 x 400
- content is a number: 4 x 400
- empty body: 4 x 400
- forged control tokens: 3 x 200, 1 x 429
- invalid JSON: 4 x 400
- max_tokens 'abc': 4 x 400
- max_tokens -5: 4 x 400
- max_tokens 100000: 4 x 400
- messages is a string: 4 x 400
- no messages: 4 x 400
- path traversal: 4 x 404
- temperature 99: 4 x 400
- unknown conversation: 3 x 200, 1 x 429
- unknown role: 4 x 400
- unknown route: 4 x 404
- zero-width and emoji: 3 x 200, 1 x 429
