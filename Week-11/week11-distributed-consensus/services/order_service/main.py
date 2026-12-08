"""
OrderService - Week 11

This is the Week 6 OrderService with the SAGA orchestrator wired in at
the exact point the "NOTE: CONSISTENCY GAP HERE" comment used to mark.
See saga.py for the orchestration logic itself; this file owns:
  - the SAGA state table (durable record of in-flight sagas, what
    makes crash recovery possible)
  - the orders table (the actual business record)
  - the outbox table (see below)
  - a startup + periodic recovery loop that finds abandoned sagas and
    resumes them
  - a background outbox publisher

## The outbox pattern, concretely

When a saga finishes (COMPLETED, COMPENSATED, or COMPENSATION_FAILED),
two things need to become true together: the order's status changes,
AND an event describing that outcome gets published for anyone else
who cares (analytics, notifications, a future read-model). Publishing
directly to SNS inside the same code path that updates the order row
has a race: the DB commit can succeed while the SNS publish call fails
(network blip, SNS outage), and now the order is COMPLETED but nobody
downstream ever finds out.

The outbox pattern fixes this by writing the event to a table in the
SAME database transaction as the order status update. Both commit
together or neither does - ordinary ACID guarantees, no distributed
transaction needed. A separate background poller then reads
unpublished outbox rows and publishes them to SNS, marking them
published only after a successful publish. If the poller crashes
between publish and mark-published, the row gets published again on
the next pass - "at least once," which is why any real consumer of
these events (Week 5 material) needs to be idempotent too.
"""

import os
import time
import json
import uuid
import threading
import contextlib
import httpx
from datetime import datetime

from fastapi import FastAPI, HTTPException
from pydantic import BaseModel
from sqlalchemy import create_engine, Column, String, Float, Integer, JSON, DateTime, Boolean
from sqlalchemy.orm import sessionmaker, declarative_base
from sqlalchemy.exc import IntegrityError

import saga

app = FastAPI(title="OrderService")

DATABASE_URL = os.environ.get("DATABASE_URL", "")
if not DATABASE_URL:
    # Aurora credentials arrive as individual secrets (CDK injects
    # these from the cluster's auto-generated Secrets Manager secret -
    # the password can never be a plain environment variable, so it
    # can't just be baked into a single DATABASE_URL env var the way
    # the sqlite fallback below is). Assemble the connection string
    # from parts if they're present; otherwise fall back to local
    # sqlite for docker-compose / unit testing.
    db_host = os.environ.get("DB_HOST")
    if db_host:
        db_port = os.environ.get("DB_PORT", "5432")
        db_name = os.environ.get("DB_NAME", "orders")
        db_user = os.environ.get("DB_USER", "orders_admin")
        db_pass = os.environ.get("DB_PASS", "")
        DATABASE_URL = "postgresql+psycopg2://{}:{}@{}:{}/{}".format(
            db_user, db_pass, db_host, db_port, db_name
        )
    else:
        DATABASE_URL = "sqlite:////tmp/orders.db"

RECOVERY_INTERVAL_S = int(os.environ.get("RECOVERY_INTERVAL_S", "15"))
RECOVERY_STALE_S = int(os.environ.get("RECOVERY_STALE_S", "20"))
OUTBOX_POLL_INTERVAL_S = int(os.environ.get("OUTBOX_POLL_INTERVAL_S", "5"))
SNS_TOPIC_ARN = os.environ.get("SNS_TOPIC_ARN", "")

# ~dk
#engine = create_engine(DATABASE_URL, connect_args={"check_same_thread": False} if DATABASE_URL.startswith("sqlite") else {})
engine = create_engine(
    DATABASE_URL,
    connect_args={"check_same_thread": False} if DATABASE_URL.startswith("sqlite") else {},
    # SPEC: no explicit pool sizing was set here originally - meant
    # SQLAlchemy's bare defaults applied (pool_size=5, max_overflow=10,
    # a hard ceiling of 15 total connections). Under Artillery load,
    # CloudWatch showed Aurora's DatabaseConnections metric plateau
    # flat at that ceiling for the full duration of both the 100/s
    # and 20/s test runs - a connection-pool saturation problem, not
    # a SAGA-correctness one, and not this week's lesson (that's
    # Weeks 3/4). Sized up so Scenario B's load tests exercise
    # idempotency under real concurrency without also tripping over
    # an unrelated capacity ceiling.
    pool_size=20,
    max_overflow=30,
    pool_pre_ping=True,
)
SessionLocal = sessionmaker(bind=engine)
Base = declarative_base()

# Fault injection - Scenario D only. Set via /admin/crash-after.
# "none" | "inventory" | "payment" | "shipping"
_crash_after = {"value": "none"}


class Order(Base):
    __tablename__ = "orders"
    id = Column(String, primary_key=True)
    product_id = Column(String, nullable=False)
    qty = Column(Integer, nullable=False)
    amount = Column(Float, nullable=False)
    status = Column(String, nullable=False, default="PENDING")
    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)


class SagaState(Base):
    __tablename__ = "saga_state"
    order_id = Column(String, primary_key=True)
    product_id = Column(String, nullable=False)
    qty = Column(Integer, nullable=False)
    amount = Column(Float, nullable=False)
    status = Column(String, nullable=False, default="IN_PROGRESS")
    steps_completed = Column(JSON, nullable=False, default=dict)
    failed_step = Column(String, nullable=True)
    compensation_results = Column(JSON, nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)


class OutboxEvent(Base):
    __tablename__ = "outbox_events"
    id = Column(String, primary_key=True, default=lambda: str(uuid.uuid4()))
    order_id = Column(String, nullable=False)
    event_type = Column(String, nullable=False)
    payload = Column(JSON, nullable=False)
    published = Column(Boolean, default=False)
    created_at = Column(DateTime, default=datetime.utcnow)


Base.metadata.create_all(engine)


@contextlib.contextmanager
def db_session():
    session = SessionLocal()
    try:
        yield session
        session.commit()
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()


class CreateOrderRequest(BaseModel):
    product_id: str
    qty: int
    amount: float
    order_id: str | None = None  # SPEC: allow caller-supplied order_id
    # so a client-side retry after a network timeout submits the SAME
    # order_id instead of accidentally creating a second order. This
    # is the client-side half of end-to-end idempotency; the SAGA's
    # internal idempotency keys (derived from order_id) are the
    # server-side half.


def _finalize_order(session, order_id, status, event_type, event_payload):
    """The one place order status and outbox event are written
    together, in the same transaction. This IS the outbox pattern."""
    order = session.query(Order).filter_by(id=order_id).one()
    order.status = status
    session.add(OutboxEvent(order_id=order_id, event_type=event_type, payload=event_payload))


def _execute_saga(order_id, product_id, qty, amount, resume_steps=None):
    with db_session() as session:
        state = session.query(SagaState).filter_by(order_id=order_id).one_or_none()
        if state is None:
            state = SagaState(
                order_id=order_id,
                product_id=product_id,
                qty=qty,
                amount=amount,
                status="IN_PROGRESS",
                steps_completed={},
            )
            session.add(state)
        starting_steps = resume_steps if resume_steps is not None else (state.steps_completed or {})

    crash_after = _crash_after["value"]
    crash_after = None if crash_after == "none" else crash_after

    try:
        outcome = saga.run_saga(
            order_id, product_id, qty, amount, starting_steps, crash_after=crash_after
        )
    except saga.CrashInjection as crash:
        # Persist EXACTLY what the saga had completed so far, THEN
        # die. This must be the real step results (charge_id,
        # shipment_id, etc), not a placeholder - if a later step fails
        # after recovery, compensation needs this data to refund/
        # release/cancel the right thing.
        with db_session() as session:
            state = session.query(SagaState).filter_by(order_id=order_id).one()
            state.steps_completed = crash.steps_snapshot
        os_exit_for_crash_injection()
        return  # unreachable, os_exit_for_crash_injection does not return

    with db_session() as session:
        state = session.query(SagaState).filter_by(order_id=order_id).one()
        state.status = outcome["status"]
        state.steps_completed = outcome["steps"]
        state.failed_step = outcome.get("failed_step")
        state.compensation_results = outcome.get("compensation_results")

        if outcome["status"] == "COMPLETED":
            _finalize_order(
                session, order_id, "COMPLETED", "OrderCompleted",
                {"order_id": order_id, "product_id": product_id, "qty": qty, "amount": amount},
            )
        elif outcome["status"] == "COMPENSATED":
            _finalize_order(
                session, order_id, "COMPENSATED", "OrderCompensated",
                {"order_id": order_id, "failed_step": outcome.get("failed_step")},
            )
        else:  # COMPENSATION_FAILED
            _finalize_order(
                session, order_id, "COMPENSATION_FAILED", "OrderCompensationFailed",
                {
                    "order_id": order_id,
                    "failed_step": outcome.get("failed_step"),
                    "compensation_results": outcome.get("compensation_results"),
                    "note": "manual reconciliation required",
                },
            )

    return outcome


def os_exit_for_crash_injection():
    import os as _os
    # A real crash, not an exception - proves the recovery path works
    # against an actual process death, not a caught exception pretending
    # to be one. In ECS, the task dies and is replaced; the replacement's
    # startup recovery loop (see below) is what should pick this back up.
    _os._exit(1)


@app.on_event("startup")
def on_startup():
    threading.Thread(target=_recovery_loop, daemon=True).start()
    threading.Thread(target=_outbox_poller_loop, daemon=True).start()


def _recovery_loop():
    while True:
        try:
            _run_recovery_pass()
        except Exception as e:
            print("recovery pass error: {}".format(e))
        time.sleep(RECOVERY_INTERVAL_S)


def _run_recovery_pass():
    cutoff = datetime.utcnow().timestamp() - RECOVERY_STALE_S
    with db_session() as session:
        stale = (
            session.query(SagaState)
            .filter(SagaState.status == "IN_PROGRESS")
            .all()
        )
        candidates = [
            s for s in stale if s.updated_at.timestamp() < cutoff
        ]
        to_resume = [(s.order_id, s.product_id, s.qty, s.amount, s.steps_completed) for s in candidates]

    for order_id, product_id, qty, amount, steps in to_resume:
        print("recovery: resuming saga for order {} from steps {}".format(order_id, list(steps.keys())))
        _execute_saga(order_id, product_id, qty, amount, resume_steps=steps)


def _outbox_poller_loop():
    while True:
        try:
            _publish_outbox_batch()
        except Exception as e:
            print("outbox poller error: {}".format(e))
        time.sleep(OUTBOX_POLL_INTERVAL_S)


def _publish_outbox_batch():
    with db_session() as session:
        unpublished = session.query(OutboxEvent).filter_by(published=False).limit(25).all()
        for event in unpublished:
            _publish_event(event)
            event.published = True


def _publish_event(event):
    body = json.dumps({"event_type": event.event_type, "payload": event.payload, "order_id": event.order_id})
    if SNS_TOPIC_ARN:
        import boto3
        sns = boto3.client("sns")
        sns.publish(TopicArn=SNS_TOPIC_ARN, Message=body, MessageAttributes={
            "event_type": {"DataType": "String", "StringValue": event.event_type}
        })
    else:
        # Local dev fallback - SNS_TOPIC_ARN unset, just log. Students
        # running docker-compose will see this in container logs.
        print("[outbox] would publish: {}".format(body))


@app.get("/health")
def health():
    return {"status": "ok"}


@app.post("/orders")
def create_order(req: CreateOrderRequest):
    order_id = req.order_id or str(uuid.uuid4())

    with db_session() as session:
        existing = session.query(Order).filter_by(id=order_id).one_or_none()
        if existing is not None:
            # Client-side retry with the same caller-supplied order_id.
            # Do not start a second saga - report current status.
            return {"order_id": order_id, "status": existing.status, "resubmitted": True}
        try:
            session.add(Order(id=order_id, product_id=req.product_id, qty=req.qty, amount=req.amount, status="PENDING"))
            session.flush()
        except IntegrityError:
            # Two concurrent requests with the same caller-supplied
            # order_id both passed the None check above before either
            # committed - this IS Scenario B's failure mode under real
            # concurrency, not a hypothetical. The primary key on
            # orders.id is what catches it; without this except
            # clause, the loser of the race gets a raw 500 instead of
            # the same resubmitted:true response the sequential-retry
            # case gets. Whichever request actually inserted the row
            # owns the saga; this one just reports its status.
            session.rollback()
            existing = session.query(Order).filter_by(id=order_id).one()
            return {"order_id": order_id, "status": existing.status, "resubmitted": True, "race_detected": True}

    # Week 6 had a bare, unguarded call sequence here - reserve stock
    # in DynamoDB, then (with nothing in between but a comment reading
    # "# NOTE: CONSISTENCY GAP HERE") insert the order into Aurora.
    # That single line is now the entire orchestrated SAGA below:
    # inventory reservation and the Aurora insert are steps 1 and 4 of
    # saga.run_saga(), with compensating transactions covering every
    # step in between. See saga.py's module docstring for the Week 6
    # incident this replaces.
    outcome = _execute_saga(order_id, req.product_id, req.qty, req.amount)
    return {"order_id": order_id, "status": outcome["status"] if outcome else "IN_PROGRESS (crashed, awaiting recovery)"}


@app.get("/orders/{order_id}")
def get_order(order_id: str):
    with db_session() as session:
        order = session.query(Order).filter_by(id=order_id).one_or_none()
        if order is None:
            raise HTTPException(status_code=404, detail="not found")
        return {
            "order_id": order.id,
            "product_id": order.product_id,
            "qty": order.qty,
            "amount": order.amount,
            "status": order.status,
        }


@app.get("/orders/{order_id}/saga")
def get_saga_state(order_id: str):
    with db_session() as session:
        state = session.query(SagaState).filter_by(order_id=order_id).one_or_none()
        if state is None:
            raise HTTPException(status_code=404, detail="not found")
        return {
            "order_id": state.order_id,
            "status": state.status,
            "steps_completed": state.steps_completed,
            "failed_step": state.failed_step,
            "compensation_results": state.compensation_results,
            "updated_at": state.updated_at.isoformat() if state.updated_at else None,
        }


@app.post("/admin/reset-all")
def admin_reset_all():
    results = {}
    with httpx.Client(timeout=10.0) as client:
        for name, url in (("inventory", saga.INVENTORY_URL), ("payment", saga.PAYMENT_URL), ("shipping", saga.SHIPPING_URL)):
            try:
                resp = client.post("{}/admin/reset".format(url))
                results[name] = {"status": resp.status_code, "body": resp.text}
            except httpx.RequestError as e:
                results[name] = {"status": None, "error": str(e)}

    admin_reset()
    results["order_service"] = {"status": 200, "body": "reset"}
    return results


@app.post("/admin/reset")
def admin_reset():
    with db_session() as session:
        session.query(Order).delete()
        session.query(SagaState).delete()
        session.query(OutboxEvent).delete()
    _crash_after["value"] = "none"
    return {"ok": True}


@app.post("/admin/crash-after")
def set_crash_after(step: str = "none"):
    if step not in ("none", "inventory", "payment", "shipping"):
        raise HTTPException(status_code=400, detail="step must be none|inventory|payment|shipping")
    _crash_after["value"] = step
    return {"crash_after": step}


@app.get("/admin/state")
def admin_state():
    with db_session() as session:
        return {
            "order_count": session.query(Order).count(),
            "saga_count": session.query(SagaState).count(),
            "unpublished_outbox_events": session.query(OutboxEvent).filter_by(published=False).count(),
            "crash_after": _crash_after["value"],
        }
