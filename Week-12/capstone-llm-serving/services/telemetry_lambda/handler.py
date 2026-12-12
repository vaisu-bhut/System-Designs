"""Async SQS consumer Lambda for usage metering and safety audit logs."""
import json
import os
import boto3

TABLE_NAME = os.environ.get("CONVERSATIONS_TABLE", "")
_ddb = boto3.resource("dynamodb") if TABLE_NAME else None
_table = _ddb.Table(TABLE_NAME) if _ddb else None


def handler(event, context):
    processed = 0
    for record in event.get("Records", []):
        try:
            body = json.loads(record["body"])
        except Exception:
            continue
        processed += 1
        user_id = body.get("user_id", "anonymous")
        tokens = int(body.get("output_tokens", 0))
        print(json.dumps({"component": "telemetry_lambda", **body}))
        if _table and tokens > 0:
            _table.update_item(
                Key={"pk": user_id, "sk": "usage#totals"},
                UpdateExpression="ADD total_tokens :t, total_requests :r",
                ExpressionAttributeValues={":t": tokens, ":r": 1},
            )
    return {"processed": processed}
