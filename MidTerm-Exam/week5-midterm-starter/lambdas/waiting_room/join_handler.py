"""
JOIN  (POST /waiting-room/join)  -  OPTION C (Redis/ElastiCache)
================================================================
Answers exactly as CONTRACT.md section 4 says:

    202  {"visitor_id": "<uuid>", "status": "waiting", "poll_interval_seconds": <n>, "poll_path": "..."}

Environment variables:
    ADMISSIONS_TABLE, ADMIT_PER_SECOND, POLL_INTERVAL_SECONDS, ADMISSION_VALID_SECONDS, REDIS_HOST, REDIS_PORT

Option C behavior:
    Atomically increments Redis counter 'wr:joined_count', stores visitor's ticket position,
    and records arrival timestamp for telemetry.
"""
import json
import os
import time
import uuid

from redis_client import get_redis_client
import telemetry


def lambda_handler(event, context):
    visitor_id = str(uuid.uuid4())
    poll_interval = int(os.environ.get("POLL_INTERVAL_SECONDS", "5"))

    try:
        redis = get_redis_client()
        ticket_number = redis.incr("wr:joined_count")
        now = int(time.time())
        # Cache ticket and join timestamp with 1-hour TTL
        redis.set(f"wr:ticket:{visitor_id}", ticket_number, ex=3600)
        redis.set(f"wr:joined_at:{visitor_id}", now, ex=3600)
    except Exception as e:
        # Graceful fallback: ticket based on timestamp if Redis is degraded
        ticket_number = int(time.time() * 1000)

    # Telemetry: emit joined count once per visitor
    try:
        telemetry.joined()
    except Exception:
        pass

    return {
        "statusCode": 202,
        "headers": {
            "Content-Type": "application/json",
            "Access-Control-Allow-Origin": "*",
        },
        "body": json.dumps({
            "visitor_id": visitor_id,
            "status": "waiting",
            "poll_interval_seconds": poll_interval,
            "poll_path": f"/waiting-room/status/{visitor_id}",
            "ticket_number": ticket_number,
        }),
    }
