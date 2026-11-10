"""
CatalogService - Week 7 CDN and Edge

This is the ONLY backend service this week. It is deliberately simple
(in-memory data, no database) because Week 7 is not about data storage
(that was Week 6). It is about what happens to a service's responses
once a CDN sits in front of them.

SPEC: The values below marked SPEC are placeholders. Students must
decide these values in Part 1 of the assignment BEFORE building.

Endpoints:
  GET  /health              - never cached, used by ALB health checks
  GET  /products             - product listing, SPEC: cache TTL via Cache-Control
  GET  /products/{product_id}     - single product, SPEC: cache TTL via Cache-Control
  POST /admin/price/{product_id}  - simulates a price update at the origin
  POST /admin/reset               - resets all products to seed state
  POST /admin/fail-mode           - toggles origin failure injection (Scenario B)
  POST /admin/poison-mode         - toggles bad cache-control injection (Scenario A)
"""

import os
import time
import random
from fastapi import FastAPI, HTTPException, Response
from pydantic import BaseModel

app = FastAPI(title="CatalogService")

# ---------------------------------------------------------------------------
# In-memory "database". No RDS, no DynamoDB this week on purpose - the
# lesson is entirely about the caching layer in front of this service,
# not about storage. See Week 6 for storage-per-service patterns.
# ---------------------------------------------------------------------------

SEED_PRODUCTS = {
    "p-1001": {"id": "p-1001", "name": "Trail Running Shoes", "price": 129.99, "category": "footwear"},
    "p-1002": {"id": "p-1002", "name": "Insulated Water Bottle", "price": 24.99, "category": "accessories"},
    "p-1003": {"id": "p-1003", "name": "Packable Rain Jacket", "price": 89.99, "category": "outerwear"},
    "p-1004": {"id": "p-1004", "name": "Trekking Poles (Pair)", "price": 54.99, "category": "gear"},
    "p-1005": {"id": "p-1005", "name": "Merino Wool Socks (3-Pack)", "price": 29.99, "category": "footwear"},
    "p-1006": {"id": "p-1006", "name": "Camp Stove", "price": 74.99, "category": "gear"},
    "p-1007": {"id": "p-1007", "name": "Sleeping Bag Liner", "price": 39.99, "category": "gear"},
    "p-1008": {"id": "p-1008", "name": "Headlamp", "price": 34.99, "category": "accessories"},
}

PRODUCTS = {}

# Injected-failure toggles, all controlled via env var defaults and
# overridable at runtime through /admin endpoints so break_scenarios.py
# can flip them without a redeploy.
FAIL_MODE = os.environ.get("CATALOG_FAIL_MODE", "false").lower() == "true"
POISON_MODE = os.environ.get("CATALOG_POISON_MODE", "false").lower() == "true"

# SPEC: listing TTL in seconds. Handoff plan calls for distinguishing
# "dynamic vs static content" - a listing that changes when prices change
# should NOT be cached as long as a product image.
LISTING_MAX_AGE_S = int(os.environ.get("LISTING_MAX_AGE_S", "30"))
DETAIL_MAX_AGE_S = int(os.environ.get("DETAIL_MAX_AGE_S", "30"))

# Scenario D support: an artificial per-request delay to make Lambda@Edge
# cold start effects visible against a noisy origin (0 by default).
ORIGIN_LATENCY_MS = int(os.environ.get("ORIGIN_LATENCY_MS", "0"))


def reset_products():
    global PRODUCTS
    PRODUCTS = {k: dict(v) for k, v in SEED_PRODUCTS.items()}


reset_products()


class PriceUpdate(BaseModel):
    price: float


@app.get("/health")
def health():
    # Never cache health checks. If CloudFront ever caches this response,
    # the origin health check story falls apart - the ALB target health
    # check hits this endpoint directly, bypassing CloudFront entirely,
    # but this endpoint is also useful for students probing the origin
    # directly during Scenario B.
    return Response(
        content='{"status": "ok"}',
        media_type="application/json",
        headers={"Cache-Control": "no-store"},
    )


@app.get("/products")
def list_products():
    if ORIGIN_LATENCY_MS > 0:
        time.sleep(ORIGIN_LATENCY_MS / 1000.0)

    if FAIL_MODE:
        # Scenario B: origin is unhealthy. CloudFront origin group should
        # fail over to the S3 fallback origin after enough 5xx responses.
        raise HTTPException(status_code=503, detail="origin unavailable")

    body = {"products": list(PRODUCTS.values()), "source": "origin", "generated_at": time.time()}

    if POISON_MODE:
        # Scenario A: the bug. This response is fine on THIS request but
        # the origin is (incorrectly) telling the CDN to cache it for an
        # hour, publicly, including for requests that should not have
        # been cacheable at all (e.g. this could just as easily be a
        # response containing a promo code meant for one user).
        headers = {"Cache-Control": "public, max-age=3600"}
    else:
        headers = {"Cache-Control": "public, max-age={}".format(LISTING_MAX_AGE_S)}

    import json
    return Response(content=json.dumps(body), media_type="application/json", headers=headers)


@app.get("/products/{product_id}")
def get_product(product_id: str):
    if ORIGIN_LATENCY_MS > 0:
        time.sleep(ORIGIN_LATENCY_MS / 1000.0)

    if FAIL_MODE:
        raise HTTPException(status_code=503, detail="origin unavailable")

    product = PRODUCTS.get(product_id)
    if product is None:
        # SPEC: should a 404 be cacheable? Students must decide and
        # justify. Default here is "no" - a product that starts existing
        # again (restock, republish) should not be masked by a cached 404.
        return Response(
            content='{"detail": "not found"}',
            media_type="application/json",
            status_code=404,
            headers={"Cache-Control": "no-store"},
        )

    import json
    headers = {"Cache-Control": "public, max-age={}".format(DETAIL_MAX_AGE_S)}
    return Response(content=json.dumps(product), media_type="application/json", headers=headers)


@app.post("/admin/price/{product_id}")
def update_price(product_id: str, body: PriceUpdate):
    """Simulates a price change at the origin, for Scenario C (TTL misconfig)."""
    if product_id not in PRODUCTS:
        raise HTTPException(status_code=404, detail="not found")
    PRODUCTS[product_id]["price"] = body.price
    PRODUCTS[product_id]["updated_at"] = time.time()
    return {"ok": True, "product": PRODUCTS[product_id]}


@app.post("/admin/reset")
def admin_reset():
    """Equivalent of the stock-replenishment step in prior weeks. Run this
    between Break scenarios to return the catalog to its seed state."""
    reset_products()
    global FAIL_MODE, POISON_MODE
    FAIL_MODE = False
    POISON_MODE = False
    return {"ok": True, "product_count": len(PRODUCTS)}


@app.post("/admin/fail-mode")
def set_fail_mode(enabled: bool = True):
    global FAIL_MODE
    FAIL_MODE = enabled
    return {"fail_mode": FAIL_MODE}


@app.post("/admin/poison-mode")
def set_poison_mode(enabled: bool = True):
    global POISON_MODE
    POISON_MODE = enabled
    return {"poison_mode": POISON_MODE}


@app.get("/admin/state")
def admin_state():
    return {
        "fail_mode": FAIL_MODE,
        "poison_mode": POISON_MODE,
        "listing_max_age_s": LISTING_MAX_AGE_S,
        "detail_max_age_s": DETAIL_MAX_AGE_S,
        "origin_latency_ms": ORIGIN_LATENCY_MS,
        "product_count": len(PRODUCTS),
    }
