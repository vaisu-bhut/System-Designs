"""
saga.py - the SAGA orchestrator for order creation.

This is the fix for the Week 6 "NOTE: CONSISTENCY GAP HERE" comment.

## What the Week 6 gap actually was

Week 6 Scenario B demonstrated it directly: a sleep was injected
between the DynamoDB stock decrement and the Aurora order insert, and
both stores were queried during that 60-second window. Observed
result: DynamoDB showed stock_count=499 (one unit reserved) while
Aurora showed 0 orders (nothing persisted yet). The exact injection
point was a comment left in Week 6's services/order_service/main.py:

    # NOTE: CONSISTENCY GAP HERE

sitting between the InventoryService call and the Aurora insert, with
no compensating action on either side of it. If the process had
crashed in that window - or if the Aurora insert had simply failed for
any reason - that reservation would never have been released and
never associated with a real order. Stock silently vanishes with no
compensating action and no durable record that anything went wrong.
This file (saga.py, invoked from order_service/main.py) is the direct
replacement for that unguarded sequence: the same two calls
(InventoryService, then something that used to be a bare Aurora
insert) are now steps 1 and 4 of an orchestrated SAGA with real
compensations on both sides.

## The fix: two compensating transactions, not one

A single compensation is not enough. If the SAGA gets past inventory
reservation AND payment charge, and then fails at the shipping step
(the step most likely to fail, since it is called last, after two
other network calls have already succeeded), BOTH of the following
must happen, not just one:
  1. Restore the DynamoDB stock that was reserved (call InventoryService
     /release).
  2. Refund the payment that was charged (call PaymentService /refund).
Compensating only the inventory and leaving the customer charged (or
vice versa) is just a different flavor of the same Week 6 bug.

## Orchestration, not choreography

This SAGA is orchestrated: OrderService is a single coordinator that
calls each downstream service directly and decides what to do next
based on the response. The alternative - choreography, where each
service publishes an event and the next service in line reacts to it
with no central coordinator - is discussed in README.md but not
implemented here. Orchestration is more explicit and easier to reason
about for a first exposure to compensating transactions: the entire
state machine lives in one file. Choreography's advantage (no single
service knows the whole flow, so no single service is a bottleneck)
matters more at a scale this course does not need to simulate.

## Why every step call carries an idempotency key

Every forward and compensating call includes an idempotency_key
derived from (order_id, step_name). This is not optional plumbing -
it is the property that makes crash recovery (Scenario D) safe. When
OrderService crashes mid-saga and a fresh ECS task picks the saga back
up, the recovery path does not try to figure out exactly which step
was in flight when the crash happened - it just re-runs the ENTIRE
saga from step 1. Because every downstream service recognizes the
same idempotency key and returns its cached result instead of
re-applying the effect, re-running a saga that got halfway done is
safe and cheap. Idempotency is what turns "figure out exactly where
we crashed" into "just try again."
"""

import os
import time
import uuid
import httpx

INVENTORY_URL = os.environ.get("INVENTORY_URL", "http://localhost:8003")
PAYMENT_URL = os.environ.get("PAYMENT_URL", "http://localhost:8001")
SHIPPING_URL = os.environ.get("SHIPPING_URL", "http://localhost:8002")

STEP_TIMEOUT_S = float(os.environ.get("SAGA_STEP_TIMEOUT_S", "5.0"))


class SagaStepError(Exception):
    def __init__(self, step, detail):
        self.step = step
        self.detail = detail
        super().__init__("saga step '{}' failed: {}".format(step, detail))


class CrashInjection(Exception):
    """Raised, then converted to a hard process exit, to simulate an
    orchestrator crash mid-saga for Scenario D. Kept as a distinct
    exception type (rather than just calling os._exit directly inline)
    so the crash point is easy to find by searching the codebase.

    Carries the FULL steps dict as it existed at the moment of the
    crash (not just the step name) - the caller must persist this
    exact dict before exiting. A recovered saga that only remembers
    "payment happened" without the charge_id has no way to refund that
    charge if a later step fails after recovery; storing a bare `True`
    instead of the real result is a bug, not a simplification.
    """
    def __init__(self, step_name, steps_snapshot):
        self.step_name = step_name
        self.steps_snapshot = steps_snapshot
        super().__init__("crash injected after step '{}'".format(step_name))

# ~dk fix for failed compensation:
# Root cause: The orchestrator only checked whether a compensating call (like a refund)
# returned an HTTP success code, but PaymentService could return that same success code
# even when it failed to find the charge and did nothing - so a refund that silently 
# never happened was reported as a successful compensation.
# Fix: The orchestrator now also looks inside the response itself to confirm the 
# compensation actually succeeded, rather than trusting the HTTP status code alone.
# `PaymentService` keeps its record of charges (which `charge_id`s exist) in each 
# task's own memory, not in a shared database - and with `desired_count=2`, there are
# ***two*** separate running copies of `PaymentService`, each with its own separate 
# memory. When a charge is made, the load balancer sends that request to *one of the 
# two* copies, and that's the only copy that actually remembers the charge happened. 
# When the refund is attempted later, the load balancer independently picks whichever 
# copy is free at that moment - with no guarantee it's the same one. If it happens to 
# pick the other copy, that copy has never heard of the charge, so as far as it's 
# concerned, the charge genuinely doesn't exist.
def _check_compensation_response(resp):
    if resp.status_code != 200:
        return False, "status={} body={}".format(resp.status_code, resp.text)
    try:
        body = resp.json()
    except ValueError:
        return False, "non-JSON 200 response: {}".format(resp.text)
    return bool(body.get("ok")), resp.text


def _client():
    return httpx.Client(timeout=STEP_TIMEOUT_S)


def reserve_inventory(order_id, product_id, qty):
    key = "{}:reserve".format(order_id)
    with _client() as client:
        try:
            resp = client.post(
                "{}/reserve".format(INVENTORY_URL),
                json={"order_id": order_id, "product_id": product_id, "qty": qty, "idempotency_key": key},
            )
        except httpx.RequestError as e:
            raise SagaStepError("inventory", "request failed: {}".format(e))
    if resp.status_code != 200:
        raise SagaStepError("inventory", "status={} body={}".format(resp.status_code, resp.text))
    return resp.json()


def release_inventory(order_id, product_id, qty):
    key = "{}:release".format(order_id)
    with _client() as client:
        try:
            resp = client.post(
                "{}/release".format(INVENTORY_URL),
                json={"order_id": order_id, "product_id": product_id, "qty": qty, "idempotency_key": key},
            )
            # ~dk
            #return resp.status_code == 200, resp.text
            return _check_compensation_response(resp)
        except httpx.RequestError as e:
            return False, str(e)


def charge_payment(order_id, amount):
    key = "{}:charge".format(order_id)
    with _client() as client:
        try:
            resp = client.post(
                "{}/charge".format(PAYMENT_URL),
                json={"order_id": order_id, "amount": amount, "idempotency_key": key},
            )
        except httpx.RequestError as e:
            raise SagaStepError("payment", "request failed: {}".format(e))
    if resp.status_code != 200:
        raise SagaStepError("payment", "status={} body={}".format(resp.status_code, resp.text))
    return resp.json()


def refund_payment(order_id, charge_id):
    key = "{}:refund".format(order_id)
    with _client() as client:
        try:
            resp = client.post(
                "{}/refund".format(PAYMENT_URL),
                json={"order_id": order_id, "charge_id": charge_id, "idempotency_key": key},
            )
            # ~dk
            #return resp.status_code == 200, resp.text
            return _check_compensation_response(resp)
        except httpx.RequestError as e:
            return False, str(e)


def create_shipment(order_id):
    key = "{}:ship".format(order_id)
    with _client() as client:
        try:
            resp = client.post(
                "{}/shipments".format(SHIPPING_URL),
                json={"order_id": order_id, "idempotency_key": key},
            )
        except httpx.RequestError as e:
            raise SagaStepError("shipping", "request failed: {}".format(e))
    if resp.status_code != 200:
        raise SagaStepError("shipping", "status={} body={}".format(resp.status_code, resp.text))
    return resp.json()


def cancel_shipment(order_id, shipment_id):
    key = "{}:cancel-ship".format(order_id)
    with _client() as client:
        try:
            resp = client.post(
                "{}/shipments/{}/cancel".format(SHIPPING_URL, shipment_id),
                json={"idempotency_key": key},
            )
            # ~dk
            #return resp.status_code == 200, resp.text
            return _check_compensation_response(resp)
        except httpx.RequestError as e:
            return False, str(e)


def run_saga(order_id, product_id, qty, amount, completed_steps, crash_after=None):
    """
    Runs (or resumes) the order SAGA.

    completed_steps is a dict like {"inventory": {...}, "payment": {...}}
    representing steps already known to have succeeded - passed in by
    the caller (main.py) after reading persisted saga state, so a
    resumed saga does not even need to make idempotent-but-still-a-
    network-call requests for steps it can already see are done. A
    fresh saga passes in {}.

    crash_after, if set to "inventory", "payment", or "shipping",
    triggers CrashInjection immediately after that step completes and
    its state is persisted - this exists ONLY for Scenario D and must
    never be set outside a Break-phase exercise.

    Returns a dict describing the outcome: status is one of
    COMPLETED, COMPENSATED, COMPENSATION_FAILED.
    """
    steps = dict(completed_steps)

    def checkpoint(step_name, result):
        steps[step_name] = result
        if crash_after == step_name:
            raise CrashInjection(step_name, dict(steps))

    try:
        if "inventory" not in steps:
            result = reserve_inventory(order_id, product_id, qty)
            checkpoint("inventory", result)

        if "payment" not in steps:
            result = charge_payment(order_id, amount)
            checkpoint("payment", result)

        if "shipping" not in steps:
            result = create_shipment(order_id)
            checkpoint("shipping", result)

        return {"status": "COMPLETED", "steps": steps}

    except SagaStepError as e:
        compensation_results = {}
        all_ok = True

        if "shipping" in steps and steps["shipping"].get("ok"):
            ok, detail = cancel_shipment(order_id, steps["shipping"]["shipment_id"])
            compensation_results["shipping"] = {"ok": ok, "detail": detail}
            all_ok = all_ok and ok

        if "payment" in steps and steps["payment"].get("ok"):
            ok, detail = refund_payment(order_id, steps["payment"]["charge_id"])
            compensation_results["payment"] = {"ok": ok, "detail": detail}
            all_ok = all_ok and ok

        if "inventory" in steps and steps["inventory"].get("ok"):
            ok, detail = release_inventory(order_id, product_id, qty)
            compensation_results["inventory"] = {"ok": ok, "detail": detail}
            all_ok = all_ok and ok

        return {
            "status": "COMPENSATED" if all_ok else "COMPENSATION_FAILED",
            "steps": steps,
            "failed_step": e.step,
            "failure_detail": e.detail,
            "compensation_results": compensation_results,
        }
