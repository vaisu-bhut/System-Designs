"""
STATUS  (GET /waiting-room/status/{visitor_id})  -  OPTION C (Redis/ElastiCache)
================================================================================
Answers exactly as CONTRACT.md section 4 says:
    - 200 {"status": "waiting"}
    - 200 {"status": "admitted", "admission_token": "<token>", "expires_at": <epoch>}
    - 200 {"status": "admitted", "order_placed": true}   (after order was placed; token hidden)
    - 400 for malformed visitor_id

Option C behavior:
    Checks DynamoDB for existing admission or spent token first.
    If not admitted, compares visitor's Redis ticket against the rate-controlled
    Redis serving counter. When eligible, generates a secure token, writes the
    admission record to DynamoDB, and emits telemetry.admitted() + telemetry.time_in_line().
"""
import json
import logging
import os
import secrets
import time
import uuid

import boto3
from botocore.exceptions import ClientError
from redis_client import get_redis_client
import telemetry

logger = logging.getLogger(__name__)

# Boto3 client initialized once per Lambda execution environment
_ddb_resource = boto3.resource("dynamodb")
_table_name = os.environ.get("ADMISSIONS_TABLE", "wr-admissions")
_admissions_table = _ddb_resource.Table(_table_name)


def lambda_handler(event, context):
    # Extract visitor_id from pathParameters
    path_params = event.get("pathParameters") or {}
    visitor_id = path_params.get("visitor_id", "").strip()

    # 1. Malformed UUID validation -> HTTP 400
    try:
        parsed_uuid = uuid.UUID(visitor_id)
        if str(parsed_uuid).lower() != visitor_id.lower():
            raise ValueError("UUID mismatch")
    except (ValueError, AttributeError, TypeError):
        return {
            "statusCode": 400,
            "headers": {"Content-Type": "application/json"},
            "body": json.dumps({
                "error": "malformed_visitor_id",
                "message": "visitor_id must be a valid UUID",
            }),
        }

    # 2. Check if visitor is already admitted in DynamoDB
    try:
        resp = _admissions_table.get_item(Key={"visitor_id": visitor_id})
        item = resp.get("Item")
        if item:
            if item.get("used", False):
                # Spent token - gate has already consumed it for an order
                return {
                    "statusCode": 200,
                    "headers": {"Content-Type": "application/json"},
                    "body": json.dumps({
                        "status": "admitted",
                        "order_placed": True,
                    }),
                }
            # Active admission token
            return {
                "statusCode": 200,
                "headers": {"Content-Type": "application/json"},
                "body": json.dumps({
                    "status": "admitted",
                    "admission_token": item["admission_token"],
                    "expires_at": int(item["expires_at"]),
                }),
            }
    except Exception as e:
        logger.error(f"Error reading DynamoDB admissions table: {e}")

    # 3. Check Redis queue position
    rate = float(os.environ.get("ADMIT_PER_SECOND", "10"))
    now = time.time()
    now_int = int(now)
    valid_seconds = int(os.environ.get("ADMISSION_VALID_SECONDS", "600"))

    try:
        redis = get_redis_client()
        ticket_val = redis.get(f"wr:ticket:{visitor_id}")
        if not ticket_val:
            # Visitor has not joined yet or expired from cache
            return {
                "statusCode": 200,
                "headers": {"Content-Type": "application/json"},
                "body": json.dumps({"status": "waiting"}),
            }

        ticket = float(ticket_val)
        current_serving = redis.advance_serving_counter(
            "wr:joined_count",
            "wr:serving_counter",
            "wr:last_tick_time",
            rate,
            now,
        )

        # Check if turn has arrived
        if ticket <= current_serving:
            token = secrets.token_hex(16)
            expires_at = now_int + valid_seconds

            try:
                # Atomically record admission in DynamoDB
                _admissions_table.put_item(
                    Item={
                        "visitor_id": visitor_id,
                        "admission_token": token,
                        "used": False,
                        "expires_at": expires_at,
                        "ttl": expires_at,
                    },
                    ConditionExpression="attribute_not_exists(visitor_id)",
                )

                # Telemetry: emitted once at admission
                telemetry.admitted()
                joined_at_val = redis.get(f"wr:joined_at:{visitor_id}")
                if joined_at_val:
                    telemetry.time_in_line(max(0, now_int - int(joined_at_val)))

                return {
                    "statusCode": 200,
                    "headers": {"Content-Type": "application/json"},
                    "body": json.dumps({
                        "status": "admitted",
                        "admission_token": token,
                        "expires_at": expires_at,
                    }),
                }
            except ClientError as ce:
                # Concurrent poll won the race to admit
                if ce.response["Error"]["Code"] == "ConditionalCheckFailedException":
                    r = _admissions_table.get_item(Key={"visitor_id": visitor_id})
                    existing = r.get("Item")
                    if existing:
                        if existing.get("used"):
                            return {
                                "statusCode": 200,
                                "headers": {"Content-Type": "application/json"},
                                "body": json.dumps({"status": "admitted", "order_placed": True}),
                            }
                        return {
                            "statusCode": 200,
                            "headers": {"Content-Type": "application/json"},
                            "body": json.dumps({
                                "status": "admitted",
                                "admission_token": existing["admission_token"],
                                "expires_at": int(existing["expires_at"]),
                            }),
                        }
                raise ce
    except Exception as ex:
        logger.warning(f"Error in status handler processing: {ex}")

    # Still waiting
    return {
        "statusCode": 200,
        "headers": {"Content-Type": "application/json"},
        "body": json.dumps({"status": "waiting"}),
    }
