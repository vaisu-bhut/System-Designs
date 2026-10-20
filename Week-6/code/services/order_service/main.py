"""
OrderService - Week 6 Data Storage

What changed from Week 4:
  - Database: Aurora PostgreSQL cluster (writer + reader endpoints)
    replaces plain RDS. Orders and users only - no products table.
  - Cache: ElastiCache Redis replaces in-process LRU cache.
    Redis survives instance restarts and is shared across all instances.
    This directly fixes Week 3 Scenario B (cache stampede on restart).
  - Product data: OrderService NO LONGER reads products table directly.
    All product reads go through InventoryService (GET /products/).
    All stock decrements go through InventoryService (POST /decrement).

What stayed the same:
  - HTTP calls to PaymentService and ShippingService
  - Connection pool configuration
  - Order persistence logic
  - /health endpoint structure (extended with Redis and InventoryService)

THE CONSISTENCY GAP (key Week 6 lesson):
  In Weeks 3 and 4, creating an order and decrementing stock happened
  in the same database transaction:
    BEGIN;
      INSERT INTO orders ...
      UPDATE products SET stock_count = stock_count - qty ...
    COMMIT;
  Either both happened or neither did.

  In Week 6, these are two separate operations across two services:
    1. OrderService: INSERT INTO orders (Aurora)
    2. InventoryService: UpdateItem stock_count (DynamoDB)

  If step 1 succeeds and step 2 fails, the order exists but stock
  was never decremented. The customer has a confirmed order but the
  inventory is wrong. This is the consistency gap that SAGA pattern
  (Week 11) is designed to address.

REDIS CACHE PATTERN:
  Product catalog reads:
    1. Check Redis: GET product:{product_id}
    2. On hit: return cached value (no InventoryService call)
    3. On miss: call InventoryService, cache result, return

  Cache invalidation:
    When InventoryService decrements stock, it returns the new count.
    OrderService updates the Redis entry with the new stock count.
    This is a write-through pattern - cache stays consistent with
    DynamoDB for the fields we care about (stock_count, price).

  Why this works at Week 6 scale but breaks at Week 7+ scale:
    OrderService is the ONLY writer of cache entries for products.
    This works while all product mutations go through OrderService.
    When InventoryService gets direct write traffic from other sources
    (admin tools, batch jobs), the cache can become stale.
    That's the Week 9 cache invalidation problem.
"""
import json
import logging
import os
import time
import uuid
from contextlib import asynccontextmanager

import httpx
import redis
from fastapi import FastAPI, HTTPException, Request, Depends
from fastapi.responses import JSONResponse
from pythonjsonlogger import jsonlogger
from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker, Session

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
PORT                  = int(os.getenv("PORT", "8000"))
POOL_SIZE             = int(os.getenv("DB_POOL_SIZE", "20"))
MAX_OVERFLOW          = int(os.getenv("DB_POOL_MAX_OVERFLOW", "5"))
REDIS_HOST            = os.environ.get("REDIS_HOST", "")  #os.environ["REDIS_HOST"] (make REDIS_HOST optional so the app starts even without it)
REDIS_PORT            = int(os.getenv("REDIS_PORT", "6379"))
REDIS_TTL             = int(os.getenv("REDIS_TTL_SECONDS", "300"))
INVENTORY_SERVICE_URL = os.environ["INVENTORY_SERVICE_URL"]
PAYMENT_SERVICE_URL   = os.environ["PAYMENT_SERVICE_URL"]
SHIPPING_SERVICE_URL  = os.environ["SHIPPING_SERVICE_URL"]
PAYMENT_TIMEOUT_S     = float(os.getenv("PAYMENT_TIMEOUT_S", "3.0"))
SHIPPING_TIMEOUT_S    = float(os.getenv("SHIPPING_TIMEOUT_S", "3.0"))
INVENTORY_TIMEOUT_S   = float(os.getenv("INVENTORY_TIMEOUT_S", "2.0"))

# -- Aurora PostgreSQL -------------------------------------------------------
aurora_secret = json.loads(os.environ.get("AURORA_SECRET", "{}"))
DATABASE_URL = "postgresql+psycopg2://{}:{}@{}:{}/{}".format(
    aurora_secret.get("username", "appuser"),
    aurora_secret.get("password", ""),
    aurora_secret.get("host", "localhost"),
    aurora_secret.get("port", 5432),
    aurora_secret.get("dbname", "orderdb"),
)

engine = create_engine(
    DATABASE_URL,
    pool_size=POOL_SIZE,
    max_overflow=MAX_OVERFLOW,
    pool_pre_ping=True,
    pool_timeout=5,
    pool_recycle=300,
    echo=False,
)
SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)

# -- ElastiCache Redis -------------------------------------------------------
redis_client = redis.Redis(
    host=REDIS_HOST,
    port=REDIS_PORT,
    db=0,
    decode_responses=True,
    socket_connect_timeout=2,
    socket_timeout=2,
    retry_on_timeout=True,
)

# -- Cache helpers -----------------------------------------------------------
def cache_get(key: str):
    """Get from Redis. Returns None on miss or error."""
    try:
        value = redis_client.get(key)
        if value:
            return json.loads(value)
    except redis.RedisError as e:
        log.warning("redis_get_failed", extra={"key": key, "error": str(e)})
    return None


def cache_set(key: str, value: dict, ttl: int = None):
    """Set in Redis. Silently fails if Redis is unavailable."""
    try:
        redis_client.setex(key, ttl or REDIS_TTL, json.dumps(value))
    except redis.RedisError as e:
        log.warning("redis_set_failed", extra={"key": key, "error": str(e)})


def cache_delete(key: str):
    """Delete from Redis. Silently fails if Redis is unavailable."""
    try:
        redis_client.delete(key)
    except redis.RedisError as e:
        log.warning("redis_delete_failed", extra={"key": key, "error": str(e)})


def cache_stats() -> dict:
    """Redis stats for /health endpoint."""
    try:
        info = redis_client.info()
        return {
            "status": "ok",
            "hits": info.get("keyspace_hits", 0),
            "misses": info.get("keyspace_misses", 0),
            "used_memory_human": info.get("used_memory_human", "?"),
            "connected_clients": info.get("connected_clients", 0),
        }
    except redis.RedisError as e:
        return {"status": "error", "detail": str(e)}


# -- FastAPI app -------------------------------------------------------------
@asynccontextmanager
async def lifespan(app: FastAPI):
    log.info("OrderService starting up", extra={
        "pool_size": POOL_SIZE,
        "redis_host": REDIS_HOST,
        "inventory_url": INVENTORY_SERVICE_URL,
    })
    # Create orders and users tables (Aurora)
    with engine.begin() as conn:
        #~dk The advisory lock is automatically released when the transaction commits 
        #- the second worker will block at that line until the first finishes all three 
        # CREATE TABLE statements. This is important when you have 2 uvicorn workers.
        conn.execute(text("SELECT pg_advisory_xact_lock(74375)"))
        conn.execute(text("""
            CREATE TABLE IF NOT EXISTS users (
                id VARCHAR(36) PRIMARY KEY,
                email VARCHAR(255) UNIQUE NOT NULL,
                name VARCHAR(255) NOT NULL,
                created_at TIMESTAMP DEFAULT NOW()
            )
        """))
        conn.execute(text("""
            CREATE TABLE IF NOT EXISTS orders (
                id VARCHAR(36) PRIMARY KEY,
                user_id VARCHAR(36) NOT NULL,
                status VARCHAR(50) DEFAULT 'pending',
                total_amount FLOAT NOT NULL,
                shipping_cost FLOAT NOT NULL,
                payment_provider VARCHAR(50),
                shipping_method VARCHAR(50),
                created_at TIMESTAMP DEFAULT NOW(),
                updated_at TIMESTAMP DEFAULT NOW()
            )
        """))
        conn.execute(text("""
            CREATE TABLE IF NOT EXISTS order_items (
                id VARCHAR(36) PRIMARY KEY,
                order_id VARCHAR(36) NOT NULL,
                product_id VARCHAR(36) NOT NULL,
                quantity INTEGER NOT NULL,
                unit_price FLOAT NOT NULL
            )
        """))
    log.info("Aurora tables ready")
    yield
    log.info("OrderService shutting down")


app = FastAPI(
    title="OrderService",
    description="Week 6 - Orders via Aurora, products via InventoryService, cache via Redis",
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


def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


# -- Health ------------------------------------------------------------------
@app.get("/health")
def health():
    # Aurora check
    try:
        start = time.time()
        with engine.connect() as conn:
            conn.execute(text("SELECT 1"))
        db_result = {"status": "ok",
                     "ping_ms": round((time.time() - start) * 1000, 1)}
    except Exception as e:
        db_result = {"status": "error", "detail": str(e)}

    # Redis check
    redis_result = cache_stats()

    # Downstream services
    def check(url, name):
        try:
            r = httpx.get("{}/health".format(url), timeout=2.0)
            return r.json()
        except Exception as e:
            return {"status": "error", "detail": str(e)}

    pool = engine.pool
    overall = "ok"
    if db_result.get("status") == "error":
        overall = "error"
    elif redis_result.get("status") == "error":
        overall = "degraded"

    return {
        "status": overall,
        "service": "OrderService",
        "aurora": db_result,
        "redis": redis_result,
        "connection_pool": {
            "pool_size": pool.size(),
            "checked_out": pool.checkedout(),
            "overflow": pool.overflow(),
        },
        "downstream": {
            "inventory": check(INVENTORY_SERVICE_URL, "inventory"),
            "payment":   check(PAYMENT_SERVICE_URL,   "payment"),
            "shipping":  check(SHIPPING_SERVICE_URL,   "shipping"),
        },
    }


# -- Products (proxied through InventoryService, cached in Redis) ------------
@app.get("/products/")
def list_products(category: str = None, limit: int = 20, offset: int = 0):
    """
    Product catalog reads come from InventoryService via Redis cache.

    Cache key: products:{category}:{limit}:{offset}
    On hit: return from Redis (no InventoryService call)
    On miss: call InventoryService, cache result

    This is the Scenario A setup: restart OrderService instances
    and watch Redis survive the restart. In Week 3, the in-process
    cache was lost on restart and RDS CPU spiked. Here, Redis keeps
    running and new instances get immediate cache hits.
    """
    cache_key = "products:{}:{}:{}".format(category or "all", limit, offset)
    cached = cache_get(cache_key)
    if cached is not None:
        return cached

    # Cache miss - call InventoryService
    try:
        params = {"limit": limit, "offset": offset}
        if category:
            params["category"] = category
        resp = httpx.get(
            "{}/products/".format(INVENTORY_SERVICE_URL),
            params=params,
            timeout=INVENTORY_TIMEOUT_S,
        )
        resp.raise_for_status()
        products = resp.json()
        cache_set(cache_key, products)
        return products
    except httpx.TimeoutException:
        raise HTTPException(status_code=504, detail="InventoryService timeout")
    except httpx.ConnectError:
        raise HTTPException(status_code=502, detail="InventoryService unreachable")


@app.get("/products/{product_id}")
def get_product(product_id: str):
    cache_key = "product:{}".format(product_id)
    cached = cache_get(cache_key)
    if cached is not None:
        return cached

    try:
        resp = httpx.get(
            "{}/products/{}".format(INVENTORY_SERVICE_URL, product_id),
            timeout=INVENTORY_TIMEOUT_S,
        )
        if resp.status_code == 404:
            raise HTTPException(status_code=404, detail="Product not found")
        resp.raise_for_status()
        product = resp.json()
        cache_set(cache_key, product)
        return product
    except HTTPException:
        raise
    except httpx.TimeoutException:
        raise HTTPException(status_code=504, detail="InventoryService timeout")
    except httpx.ConnectError:
        raise HTTPException(status_code=502, detail="InventoryService unreachable")


# -- Orders -------------------------------------------------------------------
@app.post("/orders/", status_code=201)
async def create_order(request: Request, db: Session = Depends(get_db)):
    """
    Create an order. Cross-service flow:

    1. Fetch products from InventoryService (or Redis cache)
    2. Get shipping quote from ShippingService
    3. Decrement stock via InventoryService POST /decrement (DynamoDB atomic)
    4. Charge payment via PaymentService
    5. Persist order in Aurora PostgreSQL

    THE CONSISTENCY GAP:
    Steps 3 and 5 are in separate storage systems. If step 5 fails
    after step 3 succeeds, stock was decremented but no order was
    created. In production: SAGA pattern with compensating transactions.
    For this lab: document the gap, don't solve it yet.
    """
    body = await request.json()
    user_id  = body.get("user_id")
    items    = body.get("items", [])
    shipping = body.get("shipping_method", "flat_rate")
    card     = body.get("card_token", "tok_test")

    if not user_id or not items:
        raise HTTPException(status_code=400, detail="user_id and items required")

    order_id = str(uuid.uuid4())

    # Fetch products from InventoryService (or Redis cache)
    products = {}
    total_weight = 0.0
    subtotal = 0.0

    for item in items:
        pid = item["product_id"]
        cache_key = "product:{}".format(pid)
        product = cache_get(cache_key)

        if product is None:
            try:
                resp = httpx.get(
                    "{}/products/{}".format(INVENTORY_SERVICE_URL, pid),
                    timeout=INVENTORY_TIMEOUT_S,
                )
                if resp.status_code == 404:
                    raise HTTPException(status_code=404,
                                        detail="Product {} not found".format(pid))
                resp.raise_for_status()
                product = resp.json()
                cache_set(cache_key, product)
            except HTTPException:
                raise
            except httpx.ConnectError:
                raise HTTPException(status_code=502,
                                    detail="InventoryService unreachable")

        qty = int(item.get("quantity", 1))
        if product["stock_count"] < qty:
            raise HTTPException(status_code=409,
                                detail="Insufficient stock for {}".format(pid))

        products[pid] = product
        subtotal     += product["price"] * qty
        total_weight += product.get("weight_kg", 1.0) * qty

    # Shipping quote
    try:
        ship_resp = httpx.post(
            "{}/quote".format(SHIPPING_SERVICE_URL),
            json={"weight_kg": total_weight,
                  "item_count": len(items),
                  "method": shipping},
            timeout=SHIPPING_TIMEOUT_S,
        )
        ship_resp.raise_for_status()
        quote = ship_resp.json()
    except httpx.TimeoutException:
        raise HTTPException(status_code=504, detail="ShippingService timeout")
    except httpx.ConnectError:
        raise HTTPException(status_code=502, detail="ShippingService unreachable")

    total_amount = round(subtotal + quote["cost"], 2)

    # Decrement stock in DynamoDB via InventoryService
    try:
        inv_resp = httpx.post(
            "{}/decrement".format(INVENTORY_SERVICE_URL),
            json={
                "order_id": order_id,
                "items": [{"product_id": i["product_id"],
                           "quantity": int(i.get("quantity", 1))}
                          for i in items],
            },
            timeout=INVENTORY_TIMEOUT_S,
        )
        if inv_resp.status_code == 409:
            raise HTTPException(status_code=409,
                                detail="Insufficient stock (confirmed by DynamoDB)")
        if inv_resp.status_code == 503:
            raise HTTPException(status_code=503,
                                detail="InventoryService throttled - try again")
        inv_resp.raise_for_status()

        # Update Redis cache with new stock counts
        decrement_result = inv_resp.json()
        for decremented in decrement_result.get("decremented", []):
            pid = decremented["product_id"]
            cache_key = "product:{}".format(pid)
            cached_product = cache_get(cache_key)
            if cached_product:
                cached_product["stock_count"] = decremented["remaining_stock"]
                cache_set(cache_key, cached_product)

    except HTTPException:
        raise
    except httpx.ConnectError:
        raise HTTPException(status_code=502, detail="InventoryService unreachable")

    # NOTE: CONSISTENCY GAP HERE
    # Stock has been decremented in DynamoDB.
    # If anything below fails, we need a compensating transaction.
    # In Week 11 (SAGA pattern) we address this properly.
    # For Week 6: document and observe this gap.
    

    # Charge payment
    try:
        pay_resp = httpx.post(
            "{}/charge".format(PAYMENT_SERVICE_URL),
            json={"amount": total_amount,
                  "card_token": card,
                  "order_id": order_id},
            timeout=PAYMENT_TIMEOUT_S,
        )
    except httpx.TimeoutException:
        raise HTTPException(status_code=504, detail="PaymentService timeout")
    except httpx.ConnectError:
        raise HTTPException(status_code=502, detail="PaymentService unreachable")

    if pay_resp.status_code == 402:
        raise HTTPException(status_code=402, detail="Payment failed")
    if pay_resp.status_code != 200:
        raise HTTPException(status_code=502, detail="PaymentService error")

    payment = pay_resp.json()

    # Persist order in Aurora
    with engine.begin() as conn:
        conn.execute(text("""
            INSERT INTO orders
            (id, user_id, status, total_amount, shipping_cost,
             payment_provider, shipping_method)
            VALUES (:id, :uid, :status, :total, :ship, :provider, :method)
        """), {
            "id": order_id, "uid": user_id, "status": "confirmed",
            "total": total_amount, "ship": quote["cost"],
            "provider": payment.get("provider", "stub"),
            "method": quote["method"],
        })
        for item in items:
            pid = item["product_id"]
            qty = int(item.get("quantity", 1))
            conn.execute(text("""
                INSERT INTO order_items
                (id, order_id, product_id, quantity, unit_price)
                VALUES (:id, :oid, :pid, :qty, :price)
            """), {
                "id": str(uuid.uuid4()), "oid": order_id,
                "pid": pid, "qty": qty,
                "price": products[pid]["price"],
            })

    log.info("order_created", extra={
        "order_id": order_id,
        "total": total_amount,
        "payment_provider": payment.get("provider"),
        "shipping_method": quote["method"],
    })

    return {
        "order_id": order_id,
        "status": "confirmed",
        "total_amount": total_amount,
        "shipping_cost": quote["cost"],
        "shipping_method": quote["method"],
        "payment_provider": payment.get("provider"),
        "transaction_id": payment.get("transaction_id"),
    }


if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="0.0.0.0", port=PORT)
