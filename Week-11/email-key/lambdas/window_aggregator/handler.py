"""
WindowAggregator Lambda - email edition: the delivery agent
============================================================
Triggered by: Kinesis (one shard per batch). The records are the emails the front door accepted.

WHAT IS KEPT FROM THE ORIGINAL (this is what the reuse gate looks for):
  - the tumbling window:   _floor_to_window()      now ONE DAY (WINDOW_SIZE_SECONDS = 86400)
  - the per-shard watermark: _get_watermark() / _set_watermark()   the largest event_time seen on the shard
  - the late rule:          a window is CLOSED once  watermark >= window_end + GRACE_PERIOD_SECONDS  (grace = 1 hour)
  - the late path:          late mail goes to the SQS late queue, and the late handler files it
  - bad records are skipped and logged, never allowed to block a shard

WHAT IS NEW:
  - On-time mail is written to the MAIL table: partition key = mailbox, sort key = event_time#message_id.
    The write is CONDITIONAL (attribute_not_exists), so delivering the same email twice changes nothing.
    A duplicate delivery, and a retried batch, are therefore harmless. That answers the original's open
    question about at-least-once delivery.
  - The sort key starts with the event time, so a mailbox reads back already ordered by when mail was SENT.
  - Rule folders (invoice, meeting, newsletter) are worked out from the subject at delivery time.
  - A duplicate that finds the email already there bumps a counter in the mailbox's "#stats" item.

THE CLOCK. Lateness comes from the watermark, which is built from event_time only. Nothing here reads the wall clock
or the Kinesis arrival time: the replay compresses time, so both would be meaningless. The only other time used is the
record's received_at (X-Received-At), for one sanity check: an email cannot be dated after it was received.

THE LATE RULE, in plain words. With a one-day window and a one-hour grace, yesterday's window closes about 01:00 today
(by the watermark). Mail dated yesterday that arrives before that is delivered normally. Mail dated yesterday that
arrives after it is LATE. Mail dated today is never late.

KNOWN LIMITS (Defend questions): the per-shard watermark is kept separately for each shard (production engines take the
minimum across shards); one DynamoDB put per email, sequentially, which may fall behind at the 50,000-email peak
(watch iterator age); the unconditional watermark write is deliberately left as in the original (see SCENARIO D there).
"""
import base64
import json
import logging
import os
from collections import Counter, defaultdict
from datetime import datetime, timezone, timedelta

import boto3
from botocore.exceptions import ClientError

logger = logging.getLogger()
logger.setLevel(os.getenv("LOG_LEVEL", "INFO"))

dynamodb = boto3.resource("dynamodb")
sqs_client = boto3.client("sqs")

MAIL_TABLE            = os.environ["MAIL_TABLE"]
WATERMARK_TABLE       = os.environ["WATERMARK_TABLE"]
LATE_QUEUE_URL        = os.environ["LATE_QUEUE_URL"]
WINDOW_SIZE_SECONDS   = int(os.environ["WINDOW_SIZE_SECONDS"])
GRACE_PERIOD_SECONDS  = int(os.environ["GRACE_PERIOD_SECONDS"])
MAX_FUTURE_SKEW_SECONDS = int(os.getenv("MAX_FUTURE_SKEW_SECONDS", "60"))

FOLDER_RULES = ("invoice", "meeting", "newsletter")     # a rule folder holds delivered mail whose subject contains the word
REQUIRED_FIELDS = ("message_id", "mailbox", "event_time", "received_at")

mail_table      = dynamodb.Table(MAIL_TABLE)
watermark_table = dynamodb.Table(WATERMARK_TABLE)


class BadRecord(Exception):
    """A record that can never be processed: skip it, log it, keep going."""


def lambda_handler(event, context):
    records_by_shard: dict[str, list[dict]] = defaultdict(list)
    bad_by_shard: dict[str, int] = defaultdict(int)

    for record in event["Records"]:
        shard_id = _extract_shard_id(record["eventID"])
        try:
            records_by_shard[shard_id].append(_decode_record(record))
        except BadRecord as exc:
            bad_by_shard[shard_id] += 1
            logger.warning("bad_record shard=%s sequence=%s reason=%s", shard_id, record["kinesis"].get("sequenceNumber"), exc,
                           extra={"shard_id": shard_id, "sequence_number": record["kinesis"].get("sequenceNumber"), "reason": str(exc)})

    for shard_id in set(records_by_shard) | set(bad_by_shard):
        valid, bad = records_by_shard.get(shard_id, []), bad_by_shard.get(shard_id, 0)
        if valid:
            _process_shard_batch(shard_id, valid, bad)
        else:
            logger.info("batch_processed shard=%s records=0 bad_records=%d", shard_id, bad,
                        extra={"shard_id": shard_id, "records": 0, "bad_records": bad})
    # Only infrastructure errors are raised (they retry the whole batch, which is safe: the writes are idempotent).
    return {"batchItemFailures": []}


def _decode_record(record: dict) -> dict:
    try:
        payload = json.loads(base64.b64decode(record["kinesis"]["data"]))
    except (ValueError, KeyError) as exc:
        raise BadRecord(f"not valid JSON: {exc}")
    if not isinstance(payload, dict):
        raise BadRecord("payload is not a JSON object")
    for field in REQUIRED_FIELDS:
        if not isinstance(payload.get(field), str) or not payload[field]:
            raise BadRecord(f"missing field {field}")
    event_time, received_at = _parse_event_time(payload["event_time"]), _parse_event_time(payload["received_at"])
    if event_time > received_at + timedelta(seconds=MAX_FUTURE_SKEW_SECONDS):
        raise BadRecord(f"event_time {event_time.isoformat()} is after received_at {received_at.isoformat()}")
    payload["_event_dt"] = event_time
    return payload


def _parse_event_time(value) -> datetime:
    """ISO 8601 with a timezone -> timezone-aware UTC datetime. Anything else is bad data."""
    if not isinstance(value, str):
        raise BadRecord("event_time is not a string")
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        raise BadRecord(f"event_time is not ISO 8601: {value!r}")
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise BadRecord(f"event_time has no timezone: {value!r}")
    return parsed.astimezone(timezone.utc)


def _public(record: dict) -> dict:
    """The record as it was sent, without our internal parsed fields."""
    return {k: v for k, v in record.items() if not k.startswith("_")}


def _process_shard_batch(shard_id: str, records: list[dict], bad_records: int = 0):
    # -- Step 1: the watermark for this shard, as it stood BEFORE this batch --------------------
    watermark = _get_watermark(shard_id)

    # -- Step 2: the new watermark candidate: the largest event_time seen ------------------------
    max_event_time_in_batch = max(r["_event_dt"] for r in records)
    new_watermark = max(watermark, max_event_time_in_batch) if watermark else max_event_time_in_batch

    # -- Step 3: which window does each email belong to, and is that window already closed? ------
    on_time, late_records = [], []
    for r in records:
        window_start = _floor_to_window(r["_event_dt"])
        window_end = window_start + timedelta(seconds=WINDOW_SIZE_SECONDS)
        window_close_threshold = window_end + timedelta(seconds=GRACE_PERIOD_SECONDS)
        if watermark and watermark >= window_close_threshold:
            late_records.append({
                "event": _public(r),
                "window_start": window_start.isoformat(),
                "window_end": window_end.isoformat(),
                "watermark_at_arrival": watermark.isoformat(),
                "lateness_seconds": (watermark - window_close_threshold).total_seconds(),
            })
            logger.warning("late_event message_id=%s window_start=%s watermark=%s", r["message_id"], window_start.isoformat(), watermark.isoformat(),
                           extra={"message_id": r["message_id"], "event_time": r["event_time"], "window_start": window_start.isoformat(),
                                  "watermark": watermark.isoformat()})
        else:
            on_time.append((r, window_start))

    # -- Step 4: deliver the on-time mail (idempotent) ------------------------------------------
    duplicates = Counter()
    for r, window_start in on_time:
        if not put_mail(mail_table, build_item(r, "inbox", window_start)):
            duplicates[r["mailbox"]] += 1
    for mailbox, n in duplicates.items():
        mail_table.update_item(Key={"mailbox": mailbox, "sk": "#stats"}, UpdateExpression="ADD duplicates :n",
                               ExpressionAttributeValues={":n": n})

    # -- Step 5: hand the late mail to the late queue --------------------------------------------
    for late in late_records:
        sqs_client.send_message(QueueUrl=LATE_QUEUE_URL, MessageBody=json.dumps(late))

    # -- Step 6: remember the new watermark -------------------------------------------------------
    _set_watermark(shard_id, new_watermark)

    logger.info("batch_processed shard=%s records=%d delivered=%d duplicates=%d late_records=%d bad_records=%d watermark=%s",
                shard_id, len(records), len(on_time) - sum(duplicates.values()), sum(duplicates.values()), len(late_records), bad_records,
                new_watermark.isoformat(),
                extra={"shard_id": shard_id, "records": len(records), "delivered": len(on_time) - sum(duplicates.values()),
                       "duplicates": sum(duplicates.values()), "late_records": len(late_records), "bad_records": bad_records,
                       "watermark": new_watermark.isoformat()})


def folders_for(subject: str) -> list:
    lowered = (subject or "").lower()
    return sorted(word for word in FOLDER_RULES if word in lowered)


def build_item(r: dict, folder: str, window_start: datetime) -> dict:
    """One row of the mail table. The same function is used by the late handler (copy it there: each Lambda is packaged alone)."""
    subject = r.get("subject") or ""
    item = {
        "mailbox":      r["mailbox"],
        "sk":           f'{r["_event_dt"].isoformat()}#{r["message_id"]}',
        "message_id":   r["message_id"],
        "from":         r.get("from") or "",
        "subject":      subject,
        "subject_lc":   subject.lower(),
        "body":         r.get("body") or "",
        "body_chars":   len(r.get("body") or ""),     # so the read API can report the size without ever reading the body
        "event_time":   r["_event_dt"].isoformat(),
        "received_at":  r["received_at"],
        "folder":       folder,
        "window_start": window_start.isoformat(),
    }
    rules = folders_for(subject)
    if rules:
        item["folders"] = set(rules)       # DynamoDB does not allow an empty set, so the attribute is left out when there is none
    return item


def put_mail(table, item: dict) -> bool:
    """Idempotent delivery. True if the email was new, False if it was already there (a duplicate or a retry)."""
    try:
        table.put_item(Item=item, ConditionExpression="attribute_not_exists(mailbox)")
        return True
    except ClientError as exc:
        if exc.response["Error"]["Code"] == "ConditionalCheckFailedException":
            return False
        raise


def _floor_to_window(dt: datetime) -> datetime:
    """Round down to the nearest WINDOW_SIZE_SECONDS boundary."""
    epoch = int(dt.timestamp())
    floored = epoch - (epoch % WINDOW_SIZE_SECONDS)
    return datetime.fromtimestamp(floored, tz=timezone.utc)


def _parse_stored_watermark(text: str) -> datetime:
    parsed = datetime.fromisoformat(text)
    if parsed.tzinfo is None:
        # Written by an older version of this handler that accepted timestamps
        # without a timezone: read it as UTC rather than crash.
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed


def _get_watermark(shard_id: str) -> datetime | None:
    try:
        response = watermark_table.get_item(Key={"shard_id": shard_id})
    except ClientError as e:
        logger.error("watermark_read_failed shard=%s error=%s", shard_id, e,
                     extra={"shard_id": shard_id, "error": str(e)})
        # Fail the batch. Pretending there is no watermark would classify every
        # record in the batch as on time and could lower the stored watermark.
        raise
    if "Item" in response:
        return _parse_stored_watermark(response["Item"]["watermark"])
    return None


def _set_watermark(shard_id: str, watermark: datetime):
    # An UNCONDITIONAL put, as in the original (see SCENARIO D there); ReturnValues shows a regression in the log.
    response = watermark_table.put_item(
        Item={"shard_id": shard_id, "watermark": watermark.isoformat(), "updated_at": datetime.now(timezone.utc).isoformat()},
        ReturnValues="ALL_OLD",
    )
    old = response.get("Attributes")
    if old and "watermark" in old:
        old_watermark = _parse_stored_watermark(old["watermark"])
        if old_watermark > watermark:
            regressed_by = (old_watermark - watermark).total_seconds()
            logger.warning("watermark_regressed shard=%s old=%s new=%s regressed_by_seconds=%.1f", shard_id, old_watermark.isoformat(), watermark.isoformat(), regressed_by,
                           extra={"shard_id": shard_id, "old_watermark": old_watermark.isoformat(), "new_watermark": watermark.isoformat(),
                                  "regressed_by_seconds": regressed_by})


def _extract_shard_id(event_id: str) -> str:
    """
    Kinesis eventID format: "shardId-000000000001:49590...sequence..."
    We use the shard portion as our watermark partition key.
    """
    return event_id.split(":")[0]
