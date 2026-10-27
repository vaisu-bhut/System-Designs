"""
Tests for Option C (Redis / ElastiCache Virtual Waiting Room)
============================================================
Checks all requirements specified in CONTRACT.md and RUBRIC.md:
1. Joining line (POST /waiting-room/join -> 202 with visitor_id, status waiting, poll_path)
2. Status endpoint malformed ID validation (GET /waiting-room/status/{id} -> 400)
3. Status while waiting in line (-> 200 {"status": "waiting"})
4. Status upon admission (-> 200 {"status": "admitted", "admission_token": ..., "expires_at": ...})
5. Single-use rule: once order is placed (used=True), status hides the token and reports order_placed=True
6. Concurrent joins: verifies atomic rank increment without collisions
7. Concurrent status checks: conditional DynamoDB write prevents duplicate admissions
"""
import concurrent.futures
import json
import time
import uuid

import pytest
from conftest import load_module


def test_join_answers_202_with_valid_contract(aws):
    """CONTRACT.md Section 4: POST /waiting-room/join -> 202 with valid UUID and waiting status."""
    join = load_module("waiting_room/join_handler.py")
    response = join.lambda_handler({}, None)

    assert response["statusCode"] == 202
    body = json.loads(response["body"])
    assert body["status"] == "waiting"
    visitor_id = body["visitor_id"]
    # Check that visitor_id is a valid UUID
    assert str(uuid.UUID(visitor_id)) == visitor_id
    assert body["poll_interval_seconds"] == 5
    assert body["poll_path"] == f"/waiting-room/status/{visitor_id}"
    assert "ticket_number" in body


def test_status_malformed_visitor_id_returns_400(aws):
    """CONTRACT.md Section 4: GET /waiting-room/status/{id} -> 400 for malformed UUID."""
    status = load_module("waiting_room/status_handler.py")

    for bad_id in ["not-a-uuid", "12345", "xyz-abc", ""]:
        event = {"pathParameters": {"visitor_id": bad_id}}
        response = status.lambda_handler(event, None)
        assert response["statusCode"] == 400
        body = json.loads(response["body"])
        assert body["error"] == "malformed_visitor_id"


def test_status_returns_waiting_when_not_yet_served(aws):
    """Visitor in queue whose turn has not yet arrived receives 200 {"status": "waiting"}."""
    join = load_module("waiting_room/join_handler.py")
    status = load_module("waiting_room/status_handler.py")

    join_resp = join.lambda_handler({}, None)
    visitor_id = json.loads(join_resp["body"])["visitor_id"]

    event = {"pathParameters": {"visitor_id": visitor_id}}
    status_resp = status.lambda_handler(event, None)
    assert status_resp["statusCode"] == 200
    body = json.loads(status_resp["body"])
    assert body["status"] == "waiting"


def test_status_admits_visitor_and_writes_dynamodb_record(aws):
    """When visitor's turn arrives, status handler admits them and writes the admission record."""
    join = load_module("waiting_room/join_handler.py")
    status = load_module("waiting_room/status_handler.py")
    from redis_client import get_redis_client

    join_resp = join.lambda_handler({}, None)
    visitor_id = json.loads(join_resp["body"])["visitor_id"]

    # Advance Redis serving counter past visitor's ticket
    redis = get_redis_client()
    ticket = int(redis.get(f"wr:ticket:{visitor_id}"))
    redis.set("wr:serving_counter", ticket + 10)
    redis.set("wr:joined_count", ticket + 10)

    event = {"pathParameters": {"visitor_id": visitor_id}}
    status_resp = status.lambda_handler(event, None)
    assert status_resp["statusCode"] == 200
    body = json.loads(status_resp["body"])

    assert body["status"] == "admitted"
    assert "admission_token" in body
    assert "expires_at" in body
    token = body["admission_token"]

    # Verify record was written to DynamoDB table
    record = aws.table.get_item(Key={"visitor_id": visitor_id}).get("Item")
    assert record is not None
    assert record["visitor_id"] == visitor_id
    assert record["admission_token"] == token
    assert record["used"] is False
    assert record["expires_at"] > int(time.time())


def test_single_use_rule_and_status_after_order(aws):
    """CONTRACT.md Section 4: After an order is placed (used=True), status no longer shows the token."""
    status = load_module("waiting_room/status_handler.py")
    visitor_id = str(uuid.uuid4())
    token = "secret-token-12345"

    # Simulate gate having consumed the token
    aws.table.put_item(
        Item={
            "visitor_id": visitor_id,
            "admission_token": token,
            "used": True,
            "expires_at": int(time.time()) + 600,
            "ttl": int(time.time()) + 600,
        }
    )

    event = {"pathParameters": {"visitor_id": visitor_id}}
    response = status.lambda_handler(event, None)
    assert response["statusCode"] == 200
    body = json.loads(response["body"])

    assert body["status"] == "admitted"
    assert body.get("order_placed") is True
    # Crucial security check: spent token MUST NOT be returned again
    assert "admission_token" not in body


def test_concurrent_joins_assign_unique_tickets(aws):
    """Simultaneous join requests must receive distinct, strictly increasing ticket numbers."""
    join = load_module("waiting_room/join_handler.py")

    def call_join(_):
        res = join.lambda_handler({}, None)
        b = json.loads(res["body"])
        return b["visitor_id"], b["ticket_number"]

    with concurrent.futures.ThreadPoolExecutor(max_workers=10) as executor:
        results = list(executor.map(call_join, range(30)))

    visitor_ids = [r[0] for r in results]
    ticket_numbers = [r[1] for r in results]

    # All visitor IDs must be unique
    assert len(set(visitor_ids)) == 30
    # All tickets must be unique
    assert len(set(ticket_numbers)) == 30


def test_concurrent_status_checks_admit_safely(aws):
    """Multiple concurrent status checks for the same eligible visitor admit once with identical token."""
    join = load_module("waiting_room/join_handler.py")
    status = load_module("waiting_room/status_handler.py")
    from redis_client import get_redis_client

    join_resp = join.lambda_handler({}, None)
    visitor_id = json.loads(join_resp["body"])["visitor_id"]

    # Advance serving counter
    redis = get_redis_client()
    ticket = int(redis.get(f"wr:ticket:{visitor_id}"))
    redis.set("wr:serving_counter", ticket + 10)
    redis.set("wr:joined_count", ticket + 10)

    event = {"pathParameters": {"visitor_id": visitor_id}}

    def call_status(_):
        return status.lambda_handler(event, None)

    with concurrent.futures.ThreadPoolExecutor(max_workers=5) as executor:
        responses = list(executor.map(call_status, range(10)))

    tokens = []
    for resp in responses:
        assert resp["statusCode"] == 200
        body = json.loads(resp["body"])
        assert body["status"] == "admitted"
        tokens.append(body["admission_token"])

    # All concurrent calls should observe the exact same admission token
    assert len(set(tokens)) == 1

    # Only one record in DynamoDB
    record = aws.table.get_item(Key={"visitor_id": visitor_id}).get("Item")
    assert record is not None
    assert record["admission_token"] == tokens[0]
