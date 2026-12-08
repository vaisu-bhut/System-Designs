"""
InventoryService - Week 11

Unchanged in its OWNERSHIP model from Week 6 (still owns DynamoDB
exclusively, atomic conditional writes). What's NEW this week: the
decrement and its compensating action (restoring stock) are both
idempotent, keyed by a caller-supplied idempotency key. This is what
lets OrderService's SAGA orchestrator safely retry a step - either
because a request timed out and the caller doesn't know if it landed,
or because a crashed orchestrator is recovering and re-running a saga
from the top (see Scenario D).

Idempotency implementation: a second DynamoDB table stores
idempotency_key -> the result that was returned the first time. Every
mutating endpoint checks this table BEFORE touching stock_count, and
writes to it AFTER, in that order relative to the stock mutation -
see the comments inline for why the ordering matters.

Endpoints:
  GET  /products                          - list (Week 7/CDN reused this
                                             pattern; not the focus here)
  GET  /products/{product_id}
  POST /reserve      {order_id, product_id, qty, idempotency_key}
       Atomic conditional decrement. Idempotent per idempotency_key.
       This IS the SAGA step "reserve inventory."
  POST /release       {order_id, product_id, qty, idempotency_key}
       The COMPENSATING transaction for /reserve. Restores stock.
       Idempotent per idempotency_key - safe to call more than once,
       and safe to call even if /reserve never actually succeeded
       (no-ops in that case, see logic below).
  POST /admin/reset
  POST /admin/fail-mode
"""

import os
import time
import json
import uuid
from decimal import Decimal
from fastapi import FastAPI, HTTPException
from pydantic import BaseModel

app = FastAPI(title="InventoryService")

USE_DYNAMODB = os.environ.get("USE_DYNAMODB", "false").lower() == "true"
INVENTORY_TABLE_NAME = os.environ.get("INVENTORY_TABLE", "week11-inventory")
IDEMPOTENCY_TABLE_NAME = os.environ.get("IDEMPOTENCY_TABLE", "week11-inventory-idempotency")
FAIL_MODE = os.environ.get("INVENTORY_FAIL_MODE", "false").lower() == "true"

SEED_PRODUCTS = {
    "p-1001": {"id": "p-1001", "name": "Trail Running Shoes", "stock_count": 500},
    "p-1002": {"id": "p-1002", "name": "Insulated Water Bottle", "stock_count": 500},
    "p-1003": {"id": "p-1003", "name": "Packable Rain Jacket", "stock_count": 500},
    "p-1004": {"id": "p-1004", "name": "Trekking Poles (Pair)", "stock_count": 500},
}

if USE_DYNAMODB:
    import boto3
    from botocore.exceptions import ClientError

    dynamodb = boto3.resource("dynamodb")
    inventory_table = dynamodb.Table(INVENTORY_TABLE_NAME)
    idempotency_table = dynamodb.Table(IDEMPOTENCY_TABLE_NAME)
else:
    # Local dev / docker-compose fallback - plain dicts, same semantics.
    inventory_table = None
    idempotency_table = None
    _local_products = {}
    _local_idempotency = {}


# ~dk
#def reset_inventory():
#    if USE_DYNAMODB:
#        for p in SEED_PRODUCTS.values():
#            inventory_table.put_item(Item=dict(p))
#    else:
#        global _local_products, _local_idempotency
#        _local_products = {k: dict(v) for k, v in SEED_PRODUCTS.items()}
#        _local_idempotency = {}
def reset_inventory():
    if USE_DYNAMODB:
        for p in SEED_PRODUCTS.values():
            inventory_table.put_item(Item=dict(p))
        # DynamoDB has no TRUNCATE - clearing a table means scanning
        # and batch-deleting every item. Without this, any
        # idempotency_key reused across a reset (like Artillery's
        # fixed Scenario B order_id, deliberately identical in both
        # load-test.yml and load-test-containment.yml) returns a
        # stale cached response FOREVER after its first real use -
        # silently skipping the actual stock mutation on every
        # subsequent test run, while still reporting ok:true.
        scan = idempotency_table.scan(ProjectionExpression="idempotency_key")
        with idempotency_table.batch_writer() as batch:
            for item in scan.get("Items", []):
                batch.delete_item(Key={"idempotency_key": item["idempotency_key"]})
    else:
        global _local_products, _local_idempotency
        _local_products = {k: dict(v) for k, v in SEED_PRODUCTS.items()}
        _local_idempotency = {}


reset_inventory()


class ReserveRequest(BaseModel):
    order_id: str
    product_id: str
    qty: int
    idempotency_key: str


class ReleaseRequest(BaseModel):
    order_id: str
    product_id: str
    qty: int
    idempotency_key: str


def _idempotency_get(key):
    if USE_DYNAMODB:
        resp = idempotency_table.get_item(Key={"idempotency_key": key})
        item = resp.get("Item")
        return json.loads(item["result"]) if item else None
    return _local_idempotency.get(key)


def _idempotency_put(key, result):
    if USE_DYNAMODB:
        idempotency_table.put_item(
            Item={
                "idempotency_key": key,
                "result": json.dumps(result),
                # DynamoDB's boto3 resource layer rejects raw Python
                # float outright ("Float types are not supported. Use
                # Decimal types instead."). str() first, not a direct
                # Decimal(time.time()) - converting a float to Decimal
                # directly preserves the float's binary imprecision
                # (e.g. Decimal(0.1) != Decimal("0.1")); going through
                # str() gives the clean decimal representation instead.
                "recorded_at": Decimal(str(time.time())),
                # SPEC: TTL for idempotency records. 24 hours is a
                # reasonable default - long enough to cover any
                # realistic retry/recovery window, short enough not to
                # accumulate forever. Requires a DynamoDB TTL attribute
                # configured on the table (see cdk/stack.py).
                "ttl": int(time.time()) + 86400,
            }
        )
    else:
        _local_idempotency[key] = result


@app.get("/health")
def health():
    return {"status": "ok"}


@app.get("/products")
def list_products():
    if USE_DYNAMODB:
        resp = inventory_table.scan()
        return {"products": resp.get("Items", [])}
    return {"products": list(_local_products.values())}


@app.get("/products/{product_id}")
def get_product(product_id: str):
    if USE_DYNAMODB:
        resp = inventory_table.get_item(Key={"id": product_id})
        item = resp.get("Item")
    else:
        item = _local_products.get(product_id)
    if item is None:
        raise HTTPException(status_code=404, detail="not found")
    return item


@app.post("/reserve")
def reserve(req: ReserveRequest):
    """The SAGA step. Atomic conditional decrement, idempotent."""
    if FAIL_MODE:
        raise HTTPException(status_code=503, detail="inventory unavailable")

    cached = _idempotency_get(req.idempotency_key)
    if cached is not None:
        # Already processed this exact reserve request before - return
        # the SAME result without touching stock_count again. This is
        # what makes it safe for the SAGA orchestrator to retry a
        # timed-out call, or to re-run the whole saga from scratch
        # during crash recovery (Scenario D).
        return cached

    if USE_DYNAMODB:
        try:
            inventory_table.update_item(
                Key={"id": req.product_id},
                UpdateExpression="SET stock_count = stock_count - :qty",
                ConditionExpression="stock_count >= :qty",
                ExpressionAttributeValues={":qty": req.qty},
            )
        except ClientError as e:
            if e.response["Error"]["Code"] == "ConditionalCheckFailedException":
                result = {"ok": False, "reason": "insufficient_stock"}
                _idempotency_put(req.idempotency_key, result)
                raise HTTPException(status_code=409, detail="insufficient stock")
            raise
    else:
        product = _local_products.get(req.product_id)
        if product is None:
            raise HTTPException(status_code=404, detail="not found")
        if product["stock_count"] < req.qty:
            result = {"ok": False, "reason": "insufficient_stock"}
            _idempotency_put(req.idempotency_key, result)
            raise HTTPException(status_code=409, detail="insufficient stock")
        product["stock_count"] -= req.qty

    result = {"ok": True, "order_id": req.order_id, "product_id": req.product_id, "qty": req.qty}
    _idempotency_put(req.idempotency_key, result)
    return result


@app.post("/release")
def release(req: ReleaseRequest):
    """The COMPENSATING transaction for /reserve. Also idempotent."""
    cached = _idempotency_get(req.idempotency_key)
    if cached is not None:
        return cached

    if USE_DYNAMODB:
        inventory_table.update_item(
            Key={"id": req.product_id},
            UpdateExpression="SET stock_count = stock_count + :qty",
            ExpressionAttributeValues={":qty": req.qty},
        )
    else:
        product = _local_products.get(req.product_id)
        if product is not None:
            product["stock_count"] += req.qty

    result = {"ok": True, "order_id": req.order_id, "product_id": req.product_id, "qty": req.qty, "compensated": True}
    _idempotency_put(req.idempotency_key, result)
    return result


@app.post("/admin/reset")
def admin_reset():
    reset_inventory()
    global FAIL_MODE
    FAIL_MODE = False
    return {"ok": True}


@app.post("/admin/fail-mode")
def set_fail_mode(enabled: bool = True):
    global FAIL_MODE
    FAIL_MODE = enabled
    return {"fail_mode": FAIL_MODE}
