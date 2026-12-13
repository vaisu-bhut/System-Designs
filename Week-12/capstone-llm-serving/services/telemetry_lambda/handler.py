"""Async SQS consumer Lambda for usage metering and safety audit logs.

Reports partial batch failures (the event source has
report_batch_item_failures enabled): only the messages that failed are
retried, so one failed DynamoDB write does not count the rest of the batch
twice. A message that keeps failing goes to the dead-letter queue after
three receives. A message that is not valid JSON can never succeed, so it is
logged and dropped instead of retried.
"""
import json
import os

import boto3

TABLE_NAME = os.environ.get("CONVERSATIONS_TABLE", "")
_ddb = boto3.resource("dynamodb") if TABLE_NAME else None
_table = _ddb.Table(TABLE_NAME) if _ddb else None


def log(**fields):
    print(json.dumps({"component": "telemetry_lambda", **fields}, default=str))


def handler(event, context):
    processed = 0
    failures = []
    for record in event.get("Records", []):
        message_id = record.get("messageId")
        try:
            body = json.loads(record["body"])
            if not isinstance(body, dict):
                raise ValueError("message body is not a JSON object")
        except (KeyError, TypeError, ValueError) as exc:
            log(event="bad_message_dropped", message_id=message_id, error=repr(exc))
            continue
        try:
            user_id = str(body.get("user_id", "anonymous"))[:128]
            tokens = int(body.get("output_tokens") or 0)
            log(**body)
            if _table and tokens > 0:
                _table.update_item(
                    Key={"pk": user_id, "sk": "usage#totals"},
                    UpdateExpression="ADD total_tokens :t, total_requests :r",
                    ExpressionAttributeValues={":t": tokens, ":r": 1},
                )
            processed += 1
        except Exception as exc:  # noqa: BLE001 - retry this message only
            log(event="message_failed", message_id=message_id, error=repr(exc))
            failures.append({"itemIdentifier": message_id})
    return {"processed": processed, "batchItemFailures": failures}
