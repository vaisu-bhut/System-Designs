"""
InventoryService - Week 6 Data Storage

NEW this week. Owns all product and stock data exclusively.
OrderService NEVER touches the DynamoDB table directly.
All product reads and stock decrements go through this service.

Storage: DynamoDB (week6-inventory table)
  - PK: product_id
  - Attributes: name, description, price, stock_count, category, weight_kg
  - GSI: category-index (for browsing by category)
  - Atomic decrements via UpdateItem conditional expressions

WHY DYNAMODB FOR INVENTORY:
  - Stock decrements are the highest-frequency write in e-commerce
  - DynamoDB's conditional UpdateItem is atomic per-item with no locks
  - No transaction coordinator needed for single-product decrements
  - Single-digit millisecond latency at any scale
  - On-demand billing means no capacity planning for lab spikes

  Compare to Week 3/4 where stock decrements went through SQLAlchemy:
    - Required a SELECT then UPDATE (two round-trips)
    - Needed a transaction to prevent race conditions
    - Shared the same connection pool as all other queries

  DynamoDB conditional expression:
    UpdateExpression: SET stock_count = stock_count - :qty
    ConditionExpression: stock_count >= :qty
  This is atomic - no race condition possible, no locks needed.

BREAK SCENARIO D instrument:
  DYNAMODB_MAX_RETRIES env var controls retry behavior.
  When DynamoDB throttles (provisioned capacity exceeded),
  boto3 retries with exponential backoff. Students observe
  the latency impact in CloudWatch and logs.
"""
import json
import logging
import os
import time
from contextlib import asynccontextmanager
from decimal import Decimal

import boto3
from botocore.exceptions import ClientError
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse
from pythonjsonlogger import jsonlogger

# -- Logging ----------------------------------------------------------------
logger = logging.getLogger()
handler = logging.StreamHandler()
handler.setFormatter(jsonlogger.JsonFormatter(
    "%(asctime)s %(levelname)s %(name)s %(message)s"
))
logger.addHandler(handler)
logger.setLevel(os.getenv("LOG_LEVEL", "INFO"))
log = logging.getLogger(__name__)

# -- Config -----------------------------------------------------------------
PORT              = int(os.getenv("PORT", "8003"))
INVENTORY_TABLE   = os.environ["INVENTORY_TABLE"]
INVENTORY_GSI     = os.getenv("INVENTORY_TABLE_GSI", "category-index")
MAX_RETRIES       = int(os.getenv("DYNAMODB_MAX_RETRIES", "3"))

dynamodb = boto3.resource(
    "dynamodb",
    config=boto3.session.Config(
        retries={"max_attempts": MAX_RETRIES, "mode": "adaptive"}
    )
)
# Break scenario D
#dynamodb = boto3.resource(
#    "dynamodb",
#    config=boto3.session.Config(
#        retries={"max_attempts": 0, "mode": "standard"}
#    )
#)
table = dynamodb.Table(INVENTORY_TABLE)


@asynccontextmanager
async def lifespan(app: FastAPI):
    log.info("InventoryService starting up",
             extra={"table": INVENTORY_TABLE, "gsi": INVENTORY_GSI})
    yield
    log.info("InventoryService shutting down")


app = FastAPI(
    title="InventoryService",
    description="Week 6 - Product catalog and stock management via DynamoDB",
    version="1.0.0",
    lifespan=lifespan,
)


@app.middleware("http")
async def log_requests(request: Request, call_next):
    start = time.time()
    response = await call_next(request)
    log.info("http_request", extra={
        "method": request.method,
        "path": request.url.path,
        "status": response.status_code,
        "duration_ms": round((time.time() - start) * 1000, 1),
    })
    return response


@app.get("/health")
def health():
    # Quick DynamoDB connectivity check
    try:
        start = time.time()
        table.load()
        ping_ms = round((time.time() - start) * 1000, 1)
        return {
            "status": "ok",
            "service": "InventoryService",
            "storage": "DynamoDB",
            "table": INVENTORY_TABLE,
            "dynamo_ping_ms": ping_ms,
        }
    except Exception as e:
        return JSONResponse(status_code=503, content={
            "status": "error",
            "service": "InventoryService",
            "detail": str(e),
        })


@app.get("/products/")
def list_products(
    category: str = None,
    limit: int = 20,
    offset: int = 0,
):
    """
    List products from DynamoDB.
    Uses category-index GSI when category filter is provided.
    Falls back to a table scan for unfiltered listing (acceptable for lab).
    In production: use sparse index or ElastiSearch for full-text browse.
    """
    start = time.time()
    try:
        if category:
            from boto3.dynamodb.conditions import Key
            response = table.query(
                IndexName=INVENTORY_GSI,
                KeyConditionExpression=Key("category").eq(category),
                Limit=limit,
            )
        else:
            response = table.scan(Limit=limit)

        items = response.get("Items", [])
        # Convert Decimal to float for JSON serialization
        items = _deserialize_items(items)

        log.info("products_listed", extra={
            "count": len(items),
            "category": category,
            "duration_ms": round((time.time() - start) * 1000, 1),
        })
        return items

    except ClientError as e:
        code = e.response["Error"]["Code"]
        log.error("dynamo_list_failed", extra={"error": code})
        if code == "ProvisionedThroughputExceededException":
            # Scenario D: throttling visible here
            raise HTTPException(status_code=503,
                                detail="DynamoDB throttled - try again")
        raise HTTPException(status_code=500, detail="Storage error")


@app.get("/products/{product_id}")
def get_product(product_id: str):
    """Get a single product by ID."""
    start = time.time()
    try:
        response = table.get_item(Key={"product_id": product_id})
        item = response.get("Item")
        if not item:
            raise HTTPException(status_code=404, detail="Product not found")

        item = _deserialize_item(item)
        log.info("product_fetched", extra={
            "product_id": product_id,
            "duration_ms": round((time.time() - start) * 1000, 1),
        })
        return item

    except HTTPException:
        raise
    except ClientError as e:
        code = e.response["Error"]["Code"]
        if code == "ProvisionedThroughputExceededException":
            raise HTTPException(status_code=503, detail="DynamoDB throttled")
        raise HTTPException(status_code=500, detail="Storage error")


@app.post("/decrement")
async def decrement_stock(request: Request):
    """
    Atomically decrement stock for a list of items.

    This is the critical Week 6 operation. DynamoDB's conditional
    UpdateItem provides atomic check-and-decrement:

      ConditionExpression: stock_count >= :qty
      UpdateExpression: SET stock_count = stock_count - :qty

    If stock_count < qty, DynamoDB raises ConditionalCheckFailedException
    and the update does NOT happen. No partial updates, no races.

    Compare to Week 3/4 SQLAlchemy approach:
      - SELECT stock_count FROM products WHERE id = ?
      - if stock_count >= qty: UPDATE products SET stock_count -= qty
      - Required a transaction to be safe (two round-trips + lock)

    Request body:
      items: [{"product_id": str, "quantity": int}]
      order_id: str  (for idempotency logging)
    """
    start = time.time()
    body = await request.json()
    items = body.get("items", [])
    order_id = body.get("order_id", "unknown")

    if not items:
        raise HTTPException(status_code=400, detail="items required")

    decremented = []
    stock_outs = []

    for item in items:
        product_id = item["product_id"]
        quantity   = int(item["quantity"])

        try:
            response = table.update_item(
                Key={"product_id": product_id},
                # Atomic: only decrement if enough stock exists
                UpdateExpression="SET stock_count = stock_count - :qty, "
                                 "updated_at = :ts",
                ConditionExpression="stock_count >= :qty",
                ExpressionAttributeValues={
                    ":qty": Decimal(str(quantity)),
                    ":ts": str(int(time.time())),
                },
                ReturnValues="UPDATED_NEW",
            )
            new_stock = int(response["Attributes"]["stock_count"])
            decremented.append({
                "product_id": product_id,
                "quantity": quantity,
                "remaining_stock": new_stock,
            })
            log.info("stock_decremented", extra={
                "product_id": product_id,
                "quantity": quantity,
                "remaining": new_stock,
                "order_id": order_id,
            })

        except ClientError as e:
            code = e.response["Error"]["Code"]
            if code == "ConditionalCheckFailedException":
                # Insufficient stock - not a system error
                stock_outs.append(product_id)
                log.warning("stock_out", extra={
                    "product_id": product_id,
                    "quantity": quantity,
                    "order_id": order_id,
                })
            elif code == "ProvisionedThroughputExceededException":
                # Scenario D: DynamoDB throttling
                log.error("dynamo_throttled", extra={
                    "product_id": product_id,
                    "order_id": order_id,
                })
                raise HTTPException(status_code=503,
                                    detail="DynamoDB throttled - retry with backoff")
            else:
                log.error("dynamo_update_failed", extra={
                    "product_id": product_id,
                    "error": code,
                    "order_id": order_id,
                })
                raise HTTPException(status_code=500, detail="Storage error")

    duration_ms = round((time.time() - start) * 1000, 1)

    if stock_outs:
        # Partial success - some items out of stock
        return JSONResponse(status_code=409, content={
            "status": "partial",
            "decremented": decremented,
            "stock_outs": stock_outs,
            "duration_ms": duration_ms,
        })

    return {
        "status": "ok",
        "decremented": decremented,
        "duration_ms": duration_ms,
    }


# -- Helpers ----------------------------------------------------------------
def _deserialize_item(item: dict) -> dict:
    """Convert DynamoDB Decimal types to float for JSON."""
    result = {}
    for k, v in item.items():
        if isinstance(v, Decimal):
            result[k] = float(v)
        else:
            result[k] = v
    return result


def _deserialize_items(items: list) -> list:
    return [_deserialize_item(item) for item in items]


if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="0.0.0.0", port=PORT)
