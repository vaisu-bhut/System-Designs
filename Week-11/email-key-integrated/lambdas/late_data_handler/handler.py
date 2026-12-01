"""
LateDataHandler Lambda - email edition: delivery to the LATE folder
====================================================================
Triggered by: SQS late queue (batch_size=10). The delivery agent sent here every email that arrived after its window had closed.

What it does: files the email into the SAME mail table as on-time mail, with folder = "late", using the same CONDITIONAL write:
  - the same email delivered twice (a duplicate, a retried batch, a redelivered SQS message) is stored once, and counted in the mailbox's
    "#stats" item as a duplicate;
  - a late copy of an email that was already delivered on time collapses into the original, which stays in the inbox.
It also stores how late the email was (lateness_seconds) and keeps the largest lateness per mailbox, which is the number to look at when tuning
GRACE_PERIOD_SECONDS.

THE LATE FOLDER IS A PLACEMENT, NOT A DELETION. Nothing late is dropped and no number that was already reported is rewritten: the email is simply
filed somewhere a person can see it. That is the architectural answer to "what do you do with late data?".

KEPT FROM THE ORIGINAL: lambda_handler (unchanged: one failed message must not fail the batch) and the maximum-lateness idea, including the Decimal
conversion (the boto3 resource rejects a Python float).
COPIED, UNCHANGED, FROM THE DELIVERY AGENT: BadRecord, _parse_event_time, folders_for, build_item, put_mail. Each Lambda is packaged alone, so they
are copies; tests/test_late.py checks that the copies have not drifted.
"""
import json
import logging
import os
from datetime import datetime, timezone
from decimal import Decimal

import boto3
from botocore.exceptions import ClientError

logger = logging.getLogger()
logger.setLevel(os.getenv("LOG_LEVEL", "INFO"))

dynamodb = boto3.resource("dynamodb")
MAIL_TABLE = os.environ["MAIL_TABLE"]
mail_table = dynamodb.Table(MAIL_TABLE)

FOLDER_RULES = ("invoice", "meeting", "newsletter")     # the same rule words as the delivery agent


def lambda_handler(event, context):
    batch_item_failures = []

    for record in event["Records"]:
        message_id = record["messageId"]
        try:
            _process_late_record(record)
        except Exception as exc:
            logger.error("late_record_processing_failed message_id=%s error=%s", message_id, exc,
                         extra={"message_id": message_id, "error": str(exc)})
            batch_item_failures.append({"itemIdentifier": message_id})

    return {"batchItemFailures": batch_item_failures}


def _process_late_record(record: dict):
    late = json.loads(record["body"])
    event        = late["event"]
    window_start = late["window_start"]
    lateness_s   = late["lateness_seconds"]

    item = build_item({**event, "_event_dt": _parse_event_time(event["event_time"])}, "late", datetime.fromisoformat(window_start))
    item["lateness_seconds"] = Decimal(str(lateness_s))      # DynamoDB numbers must be Decimal, never float

    if put_mail(mail_table, item):
        logger.info("late_mail_filed message_id=%s mailbox=%s lateness_seconds=%s", event["message_id"], event["mailbox"], lateness_s,
                    extra={"message_id": event["message_id"], "mailbox": event["mailbox"], "lateness_seconds": lateness_s})
        _record_max_lateness(event["mailbox"], lateness_s)
    else:
        mail_table.update_item(Key={"mailbox": event["mailbox"], "sk": "#stats"}, UpdateExpression="ADD duplicates :one",
                               ExpressionAttributeValues={":one": 1})
        logger.info("late_mail_duplicate message_id=%s mailbox=%s", event["message_id"], event["mailbox"],
                    extra={"message_id": event["message_id"], "mailbox": event["mailbox"]})


def _record_max_lateness(mailbox: str, lateness_s):
    """
    Keep the LARGEST lateness seen for this mailbox, in its "#stats" item.

    DynamoDB has no MAX() inside an UpdateExpression, but a conditional write does the job without a read-then-write race: set the new value only
    if there is no stored value yet or the stored one is smaller. If the stored maximum is already at least as large, DynamoDB rejects the write with
    ConditionalCheckFailedException, which here simply means "nothing to do".

    DynamoDB numbers must be Decimal: the boto3 resource rejects a Python float.
    """
    lateness = Decimal(str(lateness_s))
    try:
        mail_table.update_item(
            Key={"mailbox": mailbox, "sk": "#stats"},
            UpdateExpression="SET max_lateness_seconds = :lateness",
            ConditionExpression=("attribute_not_exists(max_lateness_seconds) OR "
                                 "max_lateness_seconds < :lateness"),
            ExpressionAttributeValues={":lateness": lateness},
        )
    except ClientError as exc:
        if exc.response["Error"]["Code"] != "ConditionalCheckFailedException":
            raise


class BadRecord(Exception):
    """A record that can never be processed: skip it, log it, keep going."""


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
