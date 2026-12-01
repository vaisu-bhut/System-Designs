# INFO7375 - Week 8: Stream Processing Lab

## Architecture

```
POST /events
     |
     v
API Gateway -> EventProducer Lambda -> Kinesis: clickstream (2 shards)
                                              |
                                 Kinesis Event Source (Lambda)
                                              |
                                              v
                                   WindowAggregator Lambda
                                   (tumbling 60s windows,
                                    per-shard watermark)
                                              |
                              +---------------+----------------+
                              v                                  v
                   DynamoDB: window_aggregates         SQS: late-events
                   (closed-window results,                     |
                    immutable once written)                     v
                                                       LateDataHandler Lambda
                                                                 |
                                                                 v
                                                    DynamoDB: late_aggregates
                                                    (separate table - audit trail)
```

## Repo structure

```
week8-stream-processing/
  cdk/
    app.py
    stack.py            - Kinesis, Lambdas, DynamoDB x3, SQS, API GW, alarms
    cdk.json
    requirements.txt
  lambdas/
    event_producer/      - event_time vs ingested_at distinction
    window_aggregator/    - tumbling windows + watermark + late routing
    late_data_handler/    - writes to separate late_aggregates table
  scripts/
    generate_events.py    - normal / late / mixed traffic generators
    break_scenarios.py    - show_windows, show_watermarks, etc.
  load-test/
    load-test.yml         - sustained throughput for iterator-age test
  RUNBOOK.md
```

## The central concept: watermarks

Every event carries two timestamps:
- `event_time` - when the click happened (caller-supplied)
- `ingested_at` - when the server received it

Windowing buckets by `event_time`. A 60-second tumbling window
`[W_start, W_end)` is considered CLOSED once the per-shard watermark
(max `event_time` seen so far) passes `W_end + GRACE_PERIOD_SECONDS`
(30s) - i.e. 90 seconds after the window starts.

Events arriving for an already-closed window go to a separate SQS queue
and land in a separate DynamoDB table (`late_aggregates`) - they never
silently mutate `window_aggregates`. This is the answer to "what do you
do with late data": record it transparently, don't silently rewrite
history.

## Lab rhythm

```
Architect  ->  read event_producer and window_aggregator handlers -
               understand event_time vs ingested_at and the watermark formula
Build      ->  cdk deploy -> baseline on-time traffic -> verify windowing
Break      ->  4 scenarios: true late data, watermark stall,
               throughput vs iterator age, parallelization race
Defend     ->  completeness vs latency tradeoff; ordering guarantees;
               iterator age mitigations
```

## Key instrument: Iterator Age

Unlike Week 3 (`/health` + connection pool) or Week 5 (DLQ depth),
Week 8's primary signal is IteratorAge - how far behind the consumer is
from the stream's tip. Near-zero is healthy; growth means the consumer
cannot keep pace with the producer.

## Cost estimate

| Resource | Cost/day (idle) |
|---|---|
| Kinesis (2 shards) | ~$0.72 |
| Lambda x3, DynamoDB x3, SQS, API GW | ~$0.02 |
| Total | ~$0.74 |

Kinesis bills per shard-hour regardless of traffic - `cdk destroy` after
every session.
