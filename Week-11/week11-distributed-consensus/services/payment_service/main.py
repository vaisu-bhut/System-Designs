"""
PaymentService - Week 11

Same "stub" role it has had since Week 3 (PAYMENT_STUB_FAIL_RATE) -
this was never a real payment processor and still isn't. What's new
is a /refund endpoint (the compensating transaction for /charge) and
idempotency on both.

Two independent failure injections this week, because Scenario C
needs to distinguish "the forward step failed" (ordinary SAGA trigger,
handled every day) from "the COMPENSATION failed" (the harder case -
what do you do when undoing the thing also breaks?):
  PAYMENT_FAIL_RATE     - /charge fails at this rate (0.0-1.0)
  REFUND_FAIL_MODE       - /refund fails outright when true (Scenario C)

Endpoints:
  POST /charge   {order_id, amount, idempotency_key}
  POST /refund   {order_id, charge_id, idempotency_key}
  POST /admin/reset
  POST /admin/fail-rate
  POST /admin/refund-fail-mode
"""

import os
import random
import time
import uuid
from fastapi import FastAPI, HTTPException
from pydantic import BaseModel

app = FastAPI(title="PaymentService")

PAYMENT_FAIL_RATE = float(os.environ.get("PAYMENT_FAIL_RATE", "0.0"))
REFUND_FAIL_MODE = os.environ.get("REFUND_FAIL_MODE", "false").lower() == "true"

# charge_id -> {order_id, amount, refunded}
CHARGES = {}
# idempotency_key -> cached response
IDEMPOTENCY = {}


class ChargeRequest(BaseModel):
    order_id: str
    amount: float
    idempotency_key: str


class RefundRequest(BaseModel):
    order_id: str
    charge_id: str
    idempotency_key: str


@app.get("/health")
def health():
    return {"status": "ok"}


@app.post("/charge")
def charge(req: ChargeRequest):
    cached = IDEMPOTENCY.get(req.idempotency_key)
    if cached is not None:
        return cached

    if random.random() < PAYMENT_FAIL_RATE:
        raise HTTPException(status_code=402, detail="payment declined")

    charge_id = str(uuid.uuid4())
    CHARGES[charge_id] = {"order_id": req.order_id, "amount": req.amount, "refunded": False}
    result = {"ok": True, "charge_id": charge_id, "amount": req.amount}
    IDEMPOTENCY[req.idempotency_key] = result
    return result


@app.post("/refund")
def refund(req: RefundRequest):
    """The COMPENSATING transaction for /charge."""
    cached = IDEMPOTENCY.get(req.idempotency_key)
    if cached is not None:
        return cached

    if REFUND_FAIL_MODE:
        # Scenario C: the compensation itself fails. No idempotency
        # record is written here on purpose - a failed refund attempt
        # should NOT be remembered as "already handled," it should be
        # retryable (or escalated) the next time someone calls this.
        raise HTTPException(status_code=503, detail="refund service unavailable")

    charge = CHARGES.get(req.charge_id)
    if charge is None:
        # Nothing to refund - either the charge never actually
        # succeeded (orchestrator is compensating a step that failed
        # before it got a charge_id) or this is a genuinely bad
        # charge_id. Either way, respond ok:false rather than raising,
        # so the orchestrator's compensation logic doesn't have to
        # special-case "there was nothing to undo."
        result = {"ok": False, "reason": "charge_not_found"}
        IDEMPOTENCY[req.idempotency_key] = result
        return result

    charge["refunded"] = True
    result = {"ok": True, "charge_id": req.charge_id, "refunded_amount": charge["amount"]}
    IDEMPOTENCY[req.idempotency_key] = result
    return result


@app.post("/admin/reset")
def admin_reset():
    global CHARGES, IDEMPOTENCY, PAYMENT_FAIL_RATE, REFUND_FAIL_MODE
    CHARGES = {}
    IDEMPOTENCY = {}
    PAYMENT_FAIL_RATE = 0.0
    REFUND_FAIL_MODE = False
    return {"ok": True}


@app.post("/admin/fail-rate")
def set_fail_rate(rate: float = 0.0):
    global PAYMENT_FAIL_RATE
    PAYMENT_FAIL_RATE = rate
    return {"payment_fail_rate": PAYMENT_FAIL_RATE}


@app.post("/admin/refund-fail-mode")
def set_refund_fail_mode(enabled: bool = True):
    global REFUND_FAIL_MODE
    REFUND_FAIL_MODE = enabled
    return {"refund_fail_mode": REFUND_FAIL_MODE}
