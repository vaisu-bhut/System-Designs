"""
EventProducer Lambda - email edition: the front door of the mail server
========================================================================
Triggered by: API Gateway POST /emails

An email arrives as JSON: message_id, to, from, subject, body, date.
The replay engine also sends the header X-Received-At: when this server received the email, in the SIMULATED
day. The replay compresses time, so the wall clock is meaningless and X-Received-At is the clock. Without the
header (a real deployment) the wall clock is used.

THE POLICY (the same numbers are declared in manifest.json):
  1. Not JSON, not an object, or no message_id / to / from  -> HTTP 400. We cannot even say which mail it was.
  2. Anything else is ACCEPTED (HTTP 202) and ends up in exactly one place: the mailbox stream, or quarantine.
  3. QUARANTINE, with a reason, when the mail cannot be delivered safely:
       no_date, unparseable_date   the date is missing, or is not an ISO 8601 date
       no_timezone                 the date has no timezone (whose local time? we do not guess)
       future_date                 the date is later than received_at plus 60 seconds: a wrong clock
       body_too_large              the body is over 200,000 characters (one DynamoDB item must stay under 400 KB)
       bad_recipient               the recipient is not an address
  4. An empty subject or an empty body is NOT a reason to refuse mail. It is delivered as it is.
  5. Everything else goes to Kinesis with the RECIPIENT'S MAILBOX as the partition key: all the mail for one mailbox
     stays in order, and the mailboxes spread across the shards.

WHY QUARANTINE HERE AND NOT LATER: the watermark trusts event_time. One email dated next year would drag a shard's
watermark forward, and every normal email after it would be judged late. So the date is checked at the door.
event_time is stored normalized to UTC, so the rest of the system never meets a timezone.
"""
import json
import logging
import os
from datetime import datetime, timedelta, timezone

import boto3
from botocore.exceptions import ClientError

logger = logging.getLogger()
logger.setLevel(os.getenv("LOG_LEVEL", "INFO"))

kinesis_client = boto3.client("kinesis")
dynamodb = boto3.resource("dynamodb")

CLICKSTREAM_NAME = os.environ["CLICKSTREAM_NAME"]
QUARANTINE_TABLE = os.environ["QUARANTINE_TABLE"]
quarantine_table = dynamodb.Table(QUARANTINE_TABLE)

MAX_FUTURE_SKEW_SECONDS = int(os.getenv("MAX_FUTURE_SKEW_SECONDS", "60"))
MAX_BODY_CHARS = int(os.getenv("MAX_BODY_CHARS", "200000"))


def lambda_handler(event, context):
    try:
        mail = json.loads(event.get("body") or "{}")
    except (TypeError, ValueError):
        return _response(400, {"error": "Request body is not valid JSON"})
    if not isinstance(mail, dict):
        return _response(400, {"error": "Request body must be a JSON object"})

    missing = [f for f in ("message_id", "to", "from") if not isinstance(mail.get(f), str) or not mail[f]]
    if missing:
        return _response(400, {"error": "Missing or empty required fields", "details": missing})

    headers = {str(k).lower(): v for k, v in (event.get("headers") or {}).items()}
    received_at = _received_at(headers)

    mailbox = _mailbox(mail["to"])
    subject, body = str(mail.get("subject") or ""), str(mail.get("body") or "")

    reason, event_time = None, None
    if mailbox is None:
        reason = "bad_recipient"
    else:
        reason, event_time = _check_date(mail.get("date"), received_at)
        if reason is None and len(body) > MAX_BODY_CHARS:
            reason = "body_too_large"

    if reason:
        return _quarantine(mail, subject, body, reason, received_at)

    record = {
        "message_id":  mail["message_id"],
        "mailbox":     mailbox,
        "from":        mail["from"],
        "subject":     subject,
        "body":        body,
        "event_time":  event_time.isoformat(),   # when the sender says it was sent (UTC): the windowing key
        "received_at": received_at.isoformat(),  # when this server received it (UTC)
    }
    try:
        kinesis_client.put_record(
            StreamName=CLICKSTREAM_NAME,
            Data=json.dumps(record).encode(),
            PartitionKey=mailbox,                # per-mailbox ordering, not global
        )
    except ClientError as e:
        logger.error("kinesis_put_record_failed message_id=%s error=%s", mail["message_id"], e,
                     extra={"message_id": mail["message_id"], "error": str(e)})
        return _response(500, {"error": "Failed to accept the email"})
    return _response(202, {"status": "accepted", "message_id": mail["message_id"]})


def _received_at(headers: dict) -> datetime:
    """The replay's simulated receipt time if X-Received-At is present and valid, otherwise the wall clock."""
    value = headers.get("x-received-at")
    if value:
        try:
            parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
            if parsed.tzinfo is not None:
                return parsed.astimezone(timezone.utc)
        except ValueError:
            pass
        logger.warning("bad_x_received_at value=%s", value, extra={"value": str(value)})
    return datetime.now(timezone.utc)


def _mailbox(to: str):
    local, at, domain = to.strip().partition("@")
    return local.strip().lower() if at and local.strip() and domain.strip() else None


def _check_date(text, received_at: datetime):
    """Return (None, utc_datetime) if the date is usable, or (reason, None) if the mail goes to quarantine."""
    if not isinstance(text, str) or not text.strip():
        return "no_date", None
    try:
        parsed = datetime.fromisoformat(text.strip().replace("Z", "+00:00"))
    except ValueError:
        return "unparseable_date", None
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        return "no_timezone", None
    parsed = parsed.astimezone(timezone.utc).replace(microsecond=0)
    if parsed > received_at + timedelta(seconds=MAX_FUTURE_SKEW_SECONDS):
        return "future_date", None
    return None, parsed


def _quarantine(mail: dict, subject: str, body: str, reason: str, received_at: datetime) -> dict:
    """Keep the metadata, never the body (a body can be too large to store). The write is idempotent: the key is the message_id."""
    item = {
        "message_id":  mail["message_id"],
        "reason":      reason,
        "to":          mail["to"][:320],
        "from":        mail["from"][:320],
        "subject":     subject[:1000],
        "date_raw":    str(mail.get("date"))[:200],
        "received_at": received_at.isoformat(),
        "body_chars":  len(body),
    }
    try:
        quarantine_table.put_item(Item=item)
    except ClientError as e:
        logger.error("quarantine_write_failed message_id=%s error=%s", mail["message_id"], e,
                     extra={"message_id": mail["message_id"], "error": str(e)})
        return _response(500, {"error": "Failed to quarantine the email"})
    logger.info("quarantined message_id=%s reason=%s", mail["message_id"], reason,
                extra={"message_id": mail["message_id"], "reason": reason})
    return _response(202, {"status": "quarantined", "reason": reason, "message_id": mail["message_id"]})


def _response(status_code: int, body: dict) -> dict:
    return {
        "statusCode": status_code,
        "headers": {"Content-Type": "application/json"},
        "body": json.dumps(body),
    }
