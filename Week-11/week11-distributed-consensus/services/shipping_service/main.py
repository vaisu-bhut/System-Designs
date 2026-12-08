"""
ShippingService - Week 11

Same stub role as Week 4/6 (SHIPPING_LATENCY_MS injection). New this
week: /shipments (create) and /shipments/{id}/cancel (the compensating
transaction), both idempotent. This is deliberately the LAST forward
step in the SAGA before OrderService finalizes the order - it is the
step most likely to fail in Scenario A (partial failure mid-SAGA),
since by the time we get here, inventory is already reserved and
payment is already charged, so a shipping failure is the one that
actually exercises both compensations at once.

Endpoints:
  POST /shipments               {order_id, idempotency_key}
  POST /shipments/{id}/cancel   {idempotency_key}
  POST /admin/reset
  POST /admin/fail-mode
  POST /admin/latency
"""

import os
import time
import uuid
from fastapi import FastAPI, HTTPException
from pydantic import BaseModel

app = FastAPI(title="ShippingService")

SHIPPING_FAIL_MODE = os.environ.get("SHIPPING_FAIL_MODE", "false").lower() == "true"
SHIPPING_LATENCY_MS = int(os.environ.get("SHIPPING_LATENCY_MS", "0"))

SHIPMENTS = {}
IDEMPOTENCY = {}


class CreateShipmentRequest(BaseModel):
    order_id: str
    idempotency_key: str


class CancelShipmentRequest(BaseModel):
    idempotency_key: str


@app.get("/health")
def health():
    return {"status": "ok"}


@app.post("/shipments")
def create_shipment(req: CreateShipmentRequest):
    if SHIPPING_LATENCY_MS > 0:
        time.sleep(SHIPPING_LATENCY_MS / 1000.0)

    cached = IDEMPOTENCY.get(req.idempotency_key)
    if cached is not None:
        return cached

    if SHIPPING_FAIL_MODE:
        raise HTTPException(status_code=503, detail="shipping unavailable")

    shipment_id = str(uuid.uuid4())
    SHIPMENTS[shipment_id] = {"order_id": req.order_id, "status": "created"}
    result = {"ok": True, "shipment_id": shipment_id}
    IDEMPOTENCY[req.idempotency_key] = result
    return result


@app.post("/shipments/{shipment_id}/cancel")
def cancel_shipment(shipment_id: str, req: CancelShipmentRequest):
    """The COMPENSATING transaction for /shipments."""
    cached = IDEMPOTENCY.get(req.idempotency_key)
    if cached is not None:
        return cached

    shipment = SHIPMENTS.get(shipment_id)
    if shipment is None:
        result = {"ok": False, "reason": "shipment_not_found"}
        IDEMPOTENCY[req.idempotency_key] = result
        return result

    shipment["status"] = "cancelled"
    result = {"ok": True, "shipment_id": shipment_id, "compensated": True}
    IDEMPOTENCY[req.idempotency_key] = result
    return result


@app.post("/admin/reset")
def admin_reset():
    global SHIPMENTS, IDEMPOTENCY, SHIPPING_FAIL_MODE, SHIPPING_LATENCY_MS
    SHIPMENTS = {}
    IDEMPOTENCY = {}
    SHIPPING_FAIL_MODE = False
    SHIPPING_LATENCY_MS = 0
    return {"ok": True}


@app.post("/admin/fail-mode")
def set_fail_mode(enabled: bool = True):
    global SHIPPING_FAIL_MODE
    SHIPPING_FAIL_MODE = enabled
    return {"shipping_fail_mode": SHIPPING_FAIL_MODE}


@app.post("/admin/latency")
def set_latency(ms: int = 0):
    global SHIPPING_LATENCY_MS
    SHIPPING_LATENCY_MS = ms
    return {"shipping_latency_ms": SHIPPING_LATENCY_MS}
