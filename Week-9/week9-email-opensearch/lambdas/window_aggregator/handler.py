"""
WindowAggregator Lambda (Week 9 Email Server + OpenSearch Sync)
=================================================================
Preserves Week 8 DynamoDB Source-of-Truth persistence (idempotency, quarantine,
rule folders, late ledger, and per-shard watermarks), AND asynchronously
projects every valid/late email into the derived Amazon OpenSearch Service
`emails` index via SigV4-signed /_bulk requests.

Key Week 9 Invariants Enforced:
  - DynamoDB remains the authoritative Source of Truth.
  - OpenSearch `emails` uses `dynamic: "strict"` (prevents mapping explosion).
  - Document `_id` = `message_id` (re-establishes idempotency in OpenSearch).
  - Body truncated to 2,000 chars (`body[:2000]`) to bound index size.
  - Bulk responses explicitly inspect `errors: true` (never trust HTTP 200 alone).
"""
import base64
import json
import logging
import os
import re
import urllib.error
import urllib.request
from collections import defaultdict
from datetime import datetime, timedelta, timezone

import boto3
from botocore.auth import SigV4Auth
from botocore.awsrequest import AWSRequest
from botocore.exceptions import ClientError

logger = logging.getLogger()
logger.setLevel(os.getenv("LOG_LEVEL", "INFO"))

dynamodb = boto3.resource("dynamodb")
sqs_client = boto3.client("sqs")
_session = boto3.session.Session()

WINDOW_TABLE = os.environ["WINDOW_TABLE"]
WATERMARK_TABLE = os.environ["WATERMARK_TABLE"]
LATE_QUEUE_URL = os.environ["LATE_QUEUE_URL"]
WINDOW_SIZE_SECONDS = int(os.environ["WINDOW_SIZE_SECONDS"])
GRACE_PERIOD_SECONDS = int(os.environ["GRACE_PERIOD_SECONDS"])
MAX_FUTURE_SKEW_SECONDS = int(os.getenv("MAX_FUTURE_SKEW_SECONDS", "60"))

OPENSEARCH_URL = os.environ.get("OPENSEARCH_URL", "").rstrip("/")
OPENSEARCH_REGION = os.environ.get("OPENSEARCH_REGION") or os.environ.get("AWS_REGION", "us-east-1")

REQUIRED_FIELDS = ("event_id", "user_id", "event_type", "event_time")
KEYWORDS = ("invoice", "meeting", "newsletter")

window_table = dynamodb.Table(WINDOW_TABLE)
watermark_table = dynamodb.Table(WATERMARK_TABLE)

email_inbox_table = dynamodb.Table(os.environ.get("EMAIL_INBOX_TABLE", "week9-emails-inbox"))
email_late_table = dynamodb.Table(os.environ.get("EMAIL_LATE_TABLE", "week9-emails-late"))
email_quarantine_table = dynamodb.Table(os.environ.get("EMAIL_QUARANTINE_TABLE", "week9-emails-quarantine"))
email_idempotency_table = dynamodb.Table(os.environ.get("EMAIL_IDEMPOTENCY_TABLE", "week9-emails-idempotency"))

EMAILS_MAPPING = {
    "settings": {"index": {"number_of_shards": 1, "number_of_replicas": 0}},
    "mappings": {
        "dynamic": "strict",
        "properties": {
            "message_id": {"type": "keyword"},
            "mailbox": {"type": "keyword"},
            "kind": {"type": "keyword"},
            "folder": {"type": "keyword"},
            "subject": {"type": "text"},
            "body": {"type": "text"},
            "hour": {"type": "integer"},
            "received_at": {"type": "date"},
        },
    },
}

_index_verified = False


class BadRecord(Exception):
    pass


def _os_request(method: str, path: str, data: bytes | None = None, content_type: str = "application/json"):
    if not OPENSEARCH_URL:
        return 0, None
    url = f"{OPENSEARCH_URL}{path}"
    headers = {"Content-Type": content_type, "Accept": "application/json"}
    creds = _session.get_credentials().get_frozen_credentials()
    req = AWSRequest(method=method, url=url, data=data, headers=dict(headers))
    SigV4Auth(creds, "es", OPENSEARCH_REGION).add_auth(req)
    http_req = urllib.request.Request(url, data=data, method=method, headers=dict(req.headers.items()))
    try:
        with urllib.request.urlopen(http_req, timeout=15) as resp:
            raw = resp.read().decode("utf-8")
            return resp.status, (json.loads(raw) if raw[:1] in ("{", "[") else raw)
    except urllib.error.HTTPError as err:
        raw = err.read().decode("utf-8", "replace")
        return err.code, (json.loads(raw) if raw[:1] in ("{", "[") else raw)


def _ensure_emails_index():
    global _index_verified
    if _index_verified or not OPENSEARCH_URL:
        return
    status, _ = _os_request("GET", "/emails")
    if status == 404:
        c_status, c_body = _os_request("PUT", "/emails", json.dumps(EMAILS_MAPPING).encode("utf-8"))
        if c_status not in (200, 201) and "resource_already_exists_exception" not in str(c_body):
            logger.warning("opensearch_create_emails_index status=%s body=%s", c_status, str(c_body)[:200])
    _index_verified = True


def _derive_kind(subject: str) -> str:
    tokens = re.findall(r"[a-z0-9]+", (subject or "").lower())
    first = tokens[:1]
    return next((k for k in KEYWORDS if k in first), "other")


def _index_emails_to_opensearch(docs: list[dict]):
    if not docs or not OPENSEARCH_URL:
        return
    _ensure_emails_index()
    lines = []
    for d in docs:
        lines.append(json.dumps({"index": {"_index": "emails", "_id": d["message_id"]}}))
        lines.append(json.dumps(d))
    payload = ("\n".join(lines) + "\n").encode("utf-8")
    status, resp = _os_request("POST", "/_bulk?refresh=true", data=payload, content_type="application/x-ndjson")
    if status >= 400:
        logger.error("opensearch_bulk_http_error status=%s resp=%s", status, str(resp)[:300])
        return
    if isinstance(resp, dict) and resp.get("errors"):
        failures = [
            it.get("index", {}).get("error")
            for it in resp.get("items", [])
            if isinstance(it.get("index"), dict) and "error" in it["index"]
        ]
        logger.error("opensearch_bulk_item_failures count=%d first=%s", len(failures), str(failures[:1]))
    else:
        logger.info("opensearch_bulk_indexed count=%d", len(docs))


def lambda_handler(event, context):
    records_by_shard: dict[str, list[dict]] = defaultdict(list)
    bad_by_shard: dict[str, int] = defaultdict(int)

    for record in event["Records"]:
        shard_id = _extract_shard_id(record["eventID"])
        try:
            records_by_shard[shard_id].append(_decode_record(record))
        except BadRecord as exc:
            bad_by_shard[shard_id] += 1
            logger.warning("bad_record shard=%s reason=%s", shard_id, exc)

    for shard_id in set(records_by_shard) | set(bad_by_shard):
        valid = records_by_shard.get(shard_id, [])
        bad = bad_by_shard.get(shard_id, 0)
        if valid:
            _process_shard_batch(shard_id, valid, bad)

    return {"batchItemFailures": []}


def _decode_record(record: dict) -> dict:
    try:
        payload = json.loads(base64.b64decode(record["kinesis"]["data"]))
    except (ValueError, KeyError) as exc:
        raise BadRecord(f"not valid JSON: {exc}")

    if not isinstance(payload, dict):
        raise BadRecord("payload is not a JSON object")

    if payload.get("record_type") == "email" or "message_id" in payload:
        payload["_is_email"] = True
        event_time_str = payload.get("event_time") or payload.get("received_at")
        try:
            payload["_event_dt"] = datetime.fromisoformat(str(event_time_str).replace("Z", "+00:00")).astimezone(timezone.utc)
        except Exception:
            payload["_event_dt"] = datetime.now(timezone.utc)
        return payload

    for field in REQUIRED_FIELDS:
        if field not in payload:
            raise BadRecord(f"missing field {field}")

    event_time = _parse_event_time(payload["event_time"])
    payload["_event_dt"] = event_time
    payload["_is_email"] = False
    return payload


def _parse_event_time(value) -> datetime:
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
    return {k: v for k, v in record.items() if not k.startswith("_")}


def _process_shard_batch(shard_id: str, records: list[dict], bad_records: int = 0):
    email_records = [r for r in records if r.get("_is_email")]
    clickstream_records = [r for r in records if not r.get("_is_email")]

    watermark = _get_watermark(shard_id)
    max_event_time_in_batch = max(r["_event_dt"] for r in records)
    new_watermark = max(watermark, max_event_time_in_batch) if watermark else max_event_time_in_batch

    if email_records:
        _process_email_records(shard_id, email_records, watermark)
    if clickstream_records:
        _process_clickstream_records(shard_id, clickstream_records, watermark)

    _set_watermark(shard_id, new_watermark)


def _process_email_records(shard_id: str, email_records: list[dict], watermark: datetime | None):
    os_docs = []
    for r in email_records:
        message_id = r["message_id"]

        try:
            email_idempotency_table.put_item(
                Item={"message_id": message_id, "first_seen_at": r["received_at"], "shard_id": shard_id},
                ConditionExpression="attribute_not_exists(message_id)",
            )
        except ClientError as e:
            if e.response["Error"]["Code"] == "ConditionalCheckFailedException":
                logger.info("duplicate_email_collapsed message_id=%s", message_id)
                continue
            logger.error("idempotency_check_error message_id=%s: %s", message_id, e)

        if r.get("status") == "quarantine":
            email_quarantine_table.put_item(
                Item={
                    "message_id": message_id,
                    "received_at": r["received_at"],
                    "recipient": r["recipient"],
                    "sender": r["sender"],
                    "subject": r["subject"],
                    "date_raw": str(r.get("date", "")),
                    "reason": r.get("quarantine_reason", "bad_date"),
                    "shard_id": shard_id,
                }
            )
            continue

        subj_lower = r.get("subject", "").lower()
        if "newsletter" in subj_lower:
            folder = "Newsletters"
        elif "invoice" in subj_lower:
            folder = "Invoices"
        elif "meeting" in subj_lower:
            folder = "Meetings"
        else:
            folder = "Inbox"

        event_dt = r["_event_dt"]
        is_late = bool(watermark and watermark > event_dt + timedelta(seconds=GRACE_PERIOD_SECONDS))
        target_table = email_late_table if is_late else email_inbox_table
        target_folder = "LATE" if is_late else folder

        target_table.put_item(
            Item={
                "recipient": r["recipient"],
                "event_time": r["event_time"],
                "message_id": message_id,
                "sender": r["sender"],
                "subject": r["subject"],
                "body": r.get("body", "")[:65536],
                "received_at": r["received_at"],
                "folder": target_folder,
                "shard_id": shard_id,
            }
        )

        # Prepare derived OpenSearch document (strict mapping, 2000-char body cap)
        mailbox = str(r["recipient"]).split("@")[0]
        try:
            hour = int(str(r["received_at"])[11:13])
        except Exception:
            hour = 0
        os_docs.append({
            "message_id": message_id,
            "mailbox": mailbox,
            "kind": _derive_kind(r.get("subject", "")),
            "folder": target_folder,
            "subject": r.get("subject", ""),
            "body": r.get("body", "")[:2000],
            "hour": hour,
            "received_at": r["received_at"],
        })

    if os_docs:
        try:
            _index_emails_to_opensearch(os_docs)
        except Exception as exc:
            # Derived search index failure must never roll back DynamoDB source of truth
            logger.error("opensearch_sync_failed error=%s", exc)


def _process_clickstream_records(shard_id: str, clickstream_records: list[dict], watermark: datetime | None):
    on_time_aggregates: dict[tuple[str, str], dict] = defaultdict(lambda: {
        "page_views": 0, "clicks": 0, "purchases": 0, "unique_users": set(),
    })
    late_records = []

    for r in clickstream_records:
        event_time = r["_event_dt"]
        window_start = _floor_to_window(event_time)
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
            continue

        key = (window_start.isoformat(), "metrics")
        agg = on_time_aggregates[key]
        if r["event_type"] == "page_view":
            agg["page_views"] += 1
        elif r["event_type"] == "click":
            agg["clicks"] += 1
        elif r["event_type"] == "purchase":
            agg["purchases"] += 1
        agg["unique_users"].add(str(r["user_id"]))

    for (window_start, metric_name), agg in on_time_aggregates.items():
        _update_window_aggregate(window_start, metric_name, agg)

    for late in late_records:
        sqs_client.send_message(QueueUrl=LATE_QUEUE_URL, MessageBody=json.dumps(late))


def _floor_to_window(dt: datetime) -> datetime:
    epoch = int(dt.timestamp())
    floored = epoch - (epoch % WINDOW_SIZE_SECONDS)
    return datetime.fromtimestamp(floored, tz=timezone.utc)


def _parse_stored_watermark(text: str) -> datetime:
    parsed = datetime.fromisoformat(text)
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed


def _get_watermark(shard_id: str) -> datetime | None:
    response = watermark_table.get_item(Key={"shard_id": shard_id})
    if "Item" in response:
        return _parse_stored_watermark(response["Item"]["watermark"])
    return None


def _set_watermark(shard_id: str, watermark: datetime):
    watermark_table.put_item(
        Item={"shard_id": shard_id, "watermark": watermark.isoformat(), "updated_at": datetime.now(timezone.utc).isoformat()}
    )


def _update_window_aggregate(window_start: str, metric_name: str, agg: dict):
    window_table.update_item(
        Key={"window_start": window_start, "metric_name": metric_name},
        UpdateExpression=(
            "SET page_views = if_not_exists(page_views, :zero) + :pv, "
            "    clicks     = if_not_exists(clicks, :zero) + :c, "
            "    purchases  = if_not_exists(purchases, :zero) + :p, "
            "    updated_at = :ts "
            "ADD unique_users :users"
        ),
        ExpressionAttributeValues={
            ":zero": 0,
            ":pv": agg["page_views"],
            ":c": agg["clicks"],
            ":p": agg["purchases"],
            ":users": set(agg["unique_users"]) if agg["unique_users"] else {"__none__"},
            ":ts": datetime.now(timezone.utc).isoformat(),
        },
    )


def _extract_shard_id(event_id: str) -> str:
    return event_id.split(":")[0]
