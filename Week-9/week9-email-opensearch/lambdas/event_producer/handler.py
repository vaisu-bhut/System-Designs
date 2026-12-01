"""
EventProducer Lambda (Week 9 Email Server + OpenSearch)
=======================================================
Preserves Week 8 POST /emails and POST /events ingestion into Kinesis,
with CORS headers so the browser UI can also send test emails directly.
"""
import json
import logging
import os
import uuid
from datetime import datetime, timedelta, timezone

import boto3
from botocore.exceptions import ClientError

logger = logging.getLogger()
logger.setLevel(os.getenv("LOG_LEVEL", "INFO"))

kinesis_client = boto3.client("kinesis")
CLICKSTREAM_NAME = os.environ["CLICKSTREAM_NAME"]

REQUIRED_FIELDS = {"user_id", "event_type"}
VALID_EVENT_TYPES = {"page_view", "click", "purchase", "scroll"}
MAX_USER_ID_LENGTH = 256
MAX_FUTURE_SKEW_SECONDS = int(os.getenv("MAX_FUTURE_SKEW_SECONDS", "60"))


def lambda_handler(event, context):
    try:
        body = json.loads(event.get("body") or "{}")
    except json.JSONDecodeError:
        return _response(400, {"error": "Request body is not valid JSON"})

    if not isinstance(body, dict):
        return _response(400, {"error": "Request body must be a JSON object"})

    path = event.get("path") or event.get("resource") or ""
    if "message_id" in body or "to" in body or "emails" in path:
        return _handle_email(event, body)

    return _handle_clickstream(body)


def _handle_email(event, body):
    headers = event.get("headers") or {}
    hdr_map = {k.lower(): v for k, v in headers.items()}
    received_at_raw = hdr_map.get("x-received-at")
    seq_raw = hdr_map.get("x-replay-seq", "")

    now_utc = datetime.now(timezone.utc)
    if received_at_raw:
        try:
            server_clock = datetime.fromisoformat(received_at_raw.replace("Z", "+00:00")).astimezone(timezone.utc)
        except Exception:
            server_clock = now_utc
    else:
        server_clock = now_utc

    message_id = body.get("message_id") or f"m-{uuid.uuid4().hex[:10]}@mail.example.test"
    recipient = body.get("to") or "unknown@example.test"
    sender = body.get("from") or body.get("sender") or "unknown@example.test"
    subject = body.get("subject") or ""
    email_body = (body.get("body") or "")[:65536]
    date_raw = body.get("date") or server_clock.isoformat()

    is_quarantine = False
    quarantine_reason = None
    event_time = None

    if not date_raw:
        is_quarantine = True
        quarantine_reason = "missing_date"
    else:
        try:
            parsed_dt = datetime.fromisoformat(str(date_raw).replace("Z", "+00:00"))
            if parsed_dt.tzinfo is None or parsed_dt.utcoffset() is None:
                is_quarantine = True
                quarantine_reason = "missing_timezone"
            else:
                event_time_utc = parsed_dt.astimezone(timezone.utc)
                if event_time_utc > server_clock + timedelta(seconds=MAX_FUTURE_SKEW_SECONDS):
                    is_quarantine = True
                    quarantine_reason = f"future_date_skew (ahead by {(event_time_utc - server_clock).total_seconds():.0f}s)"
                else:
                    event_time = event_time_utc
        except Exception as e:
            is_quarantine = True
            quarantine_reason = f"unparseable_date ({str(e)})"

    record = {
        "record_type":       "email",
        "message_id":        message_id,
        "recipient":         recipient,
        "sender":            sender,
        "subject":           subject,
        "body":              email_body,
        "date":              str(date_raw),
        "event_time":        event_time.isoformat() if event_time else server_clock.isoformat(),
        "received_at":       server_clock.isoformat(),
        "seq":               seq_raw,
        "status":            "quarantine" if is_quarantine else "valid",
        "quarantine_reason": quarantine_reason,
    }

    try:
        kinesis_client.put_record(
            StreamName=CLICKSTREAM_NAME,
            Data=json.dumps(record).encode(),
            PartitionKey=recipient,
        )
    except ClientError as e:
        logger.error("kinesis_put_record_failed", extra={"error": str(e)})
        return _response(500, {"error": "Failed to write email to stream"})

    return _response(202, {
        "message_id": message_id,
        "status":     "accepted",
        "quarantine": is_quarantine,
    })


def _handle_clickstream(body):
    now = datetime.now(timezone.utc)
    errors, event_time = _validate(body, now)
    if errors:
        return _response(400, {"error": "Validation failed", "details": errors})

    event_time = event_time or now
    record = {
        "event_id":    str(uuid.uuid4()),
        "user_id":     body["user_id"],
        "event_type":  body["event_type"],
        "page":        body.get("page", "/"),
        "event_time":  event_time.isoformat(),
        "ingested_at": now.isoformat(),
    }

    try:
        kinesis_client.put_record(
            StreamName=CLICKSTREAM_NAME,
            Data=json.dumps(record).encode(),
            PartitionKey=body["user_id"],
        )
    except ClientError as e:
        logger.error("kinesis_put_record_failed", extra={"error": str(e)})
        return _response(500, {"error": "Failed to write event"})

    return _response(202, {
        "event_id":   record["event_id"],
        "event_time": record["event_time"],
        "status":     "accepted",
    })


def _validate(body: dict, now: datetime):
    missing = REQUIRED_FIELDS - set(body.keys())
    if missing:
        return [f"Missing required fields: {sorted(missing)}"], None

    errors = []
    user_id = body["user_id"]
    if not isinstance(user_id, str) or not user_id or len(user_id) > MAX_USER_ID_LENGTH:
        errors.append(f"user_id must be a non-empty string of at most {MAX_USER_ID_LENGTH} characters")

    event_type = body["event_type"]
    if not isinstance(event_type, str) or event_type not in VALID_EVENT_TYPES:
        errors.append(f"event_type must be one of {sorted(VALID_EVENT_TYPES)}")

    event_time = None
    if "event_time" in body:
        event_time, problem = _parse_event_time(body["event_time"], now)
        if problem:
            errors.append(problem)

    return errors, event_time


def _parse_event_time(value, now: datetime):
    if not isinstance(value, str):
        return None, "event_time must be an ISO 8601 string"
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None, "event_time must be ISO 8601 format"

    if parsed.tzinfo is None or parsed.utcoffset() is None:
        return None, "event_time must include a timezone"

    parsed = parsed.astimezone(timezone.utc)
    if parsed > now + timedelta(seconds=MAX_FUTURE_SKEW_SECONDS):
        return None, f"event_time is more than {MAX_FUTURE_SKEW_SECONDS} seconds in the future"

    return parsed, None


def _response(status_code: int, body: dict) -> dict:
    return {
        "statusCode": status_code,
        "headers": {
            "Content-Type": "application/json",
            "Access-Control-Allow-Origin": "*",
            "Access-Control-Allow-Headers": "Content-Type,X-Received-At,X-Replay-Seq",
            "Access-Control-Allow-Methods": "GET,POST,OPTIONS",
        },
        "body": json.dumps(body),
    }
