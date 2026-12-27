"""Payments service: a sandbox charge processor with idempotency keys and signed webhooks.

Nothing here talks to a card network. The card number picks a scenario (see SCENARIOS), the way
real providers' test modes work, so every failure path can be reproduced on demand.
"""
import hashlib
import hmac
import json
import logging
import os
import secrets
import threading
import time
import uuid
from dataclasses import dataclass, field

import httpx
from fastapi import FastAPI, Header, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

app = FastAPI(title="payments")
log = logging.getLogger("uvicorn.error")

WEBHOOK_URL = os.getenv("WEBHOOK_URL", "")
WEBHOOK_SECRET = os.getenv("WEBHOOK_SECRET", "")
WEBHOOK_ATTEMPTS = 4
WEBHOOK_BACKOFF_S = 0.25
# Longer than the orders service waits, so a stalled response is a lost one from its side.
STALL_S = 2.5


@dataclass(frozen=True)
class Scenario:
    decline_code: str | None = None
    processing_s: float = 0  # time spent before the charge is decided
    outages: int = 0         # first N requests per key get a 503 and nothing is charged
    stalls: int = 0          # first N responses per key arrive too late to be read
    drops: int = 0           # first N requests per key time out before a charge is even attempted
    webhook: bool = True
    webhook_delay_s: float = 0


ALWAYS = 1_000_000
SCENARIOS = {
    # Declines: Stripe's published test numbers.
    "4000000000000002": Scenario(decline_code="generic_decline"),
    "4000000000009995": Scenario(decline_code="insufficient_funds"),
    "4000000000000069": Scenario(decline_code="expired_card"),
    # Infrastructure failures: numbers made up for this sandbox.
    "4000990000000010": Scenario(processing_s=0.8),
    "4000990000000028": Scenario(outages=1),
    "4000990000000036": Scenario(outages=ALWAYS),
    "4000990000000044": Scenario(stalls=1, webhook=False),
    "4000990000000051": Scenario(stalls=ALWAYS, webhook_delay_s=3),
    "4000990000000069": Scenario(stalls=ALWAYS, webhook_delay_s=3, decline_code="generic_decline"),
    "4000990000000077": Scenario(stalls=ALWAYS, webhook=False),
    "4000990000000085": Scenario(drops=ALWAYS),
}


class Charge(BaseModel):
    order_id: str
    amount: float = Field(gt=0)
    card_number: str = Field(min_length=12, max_length=19)


@dataclass
class KeyRecord:
    """What one Idempotency-Key has done so far. `response` stays None while in flight."""
    fingerprint: str | None  # None: canceled before any charge used the key
    response: tuple[int, dict] | None = None
    charge: dict | None = None


@dataclass
class State:
    keys: dict[str, KeyRecord] = field(default_factory=dict)
    requests: dict[str, int] = field(default_factory=dict)
    charges: list[dict] = field(default_factory=list)


STATE = State()
LOCK = threading.Lock()
# Fingerprints cover the card number, so they are keyed: a plain hash of a PAN can be brute-forced.
FINGERPRINT_KEY = secrets.token_bytes(32)
http = httpx.Client(timeout=3)


@app.exception_handler(RequestValidationError)
def validation_error(_: Request, exc: RequestValidationError):
    """FastAPI's default 422 echoes the rejected input, which here can be a card number."""
    return JSONResponse(status_code=422, content={
        "detail": [{k: e[k] for k in ("type", "loc", "msg")} for e in exc.errors()]})


@app.get("/health")
def health():
    return {"status": "ok"}


@app.post("/charges", status_code=201)
def create_charge(charge: Charge, idempotency_key: str = Header(default="")):
    _require_key(idempotency_key)
    scenario = SCENARIOS.get(charge.card_number, Scenario())
    fingerprint = hmac.new(FINGERPRINT_KEY, charge.model_dump_json().encode(),
                           hashlib.sha256).hexdigest()

    with LOCK:
        nth = STATE.requests[idempotency_key] = STATE.requests.get(idempotency_key, 0) + 1
        dropped = nth <= scenario.drops
        record = STATE.keys.get(idempotency_key)
        owner = record is None and not dropped
        if owner:
            record = STATE.keys[idempotency_key] = KeyRecord(fingerprint)
        elif record is None:
            pass  # dropped: leaves no trace of the key
        elif record.fingerprint not in (None, fingerprint):
            raise HTTPException(status_code=422, detail="Idempotency-Key was already used with "
                                                        "different parameters")
        elif record.response is None:
            raise HTTPException(status_code=409, detail="a request with this Idempotency-Key "
                                                        "is still in progress")

    if record is None:
        time.sleep(STALL_S)
        return JSONResponse(status_code=504, content={"detail": "processor timed out"})

    if owner:
        if nth <= scenario.outages:
            with LOCK:  # nothing was charged, so the key must stay usable for the retry
                del STATE.keys[idempotency_key]
            return JSONResponse(status_code=503, content={"detail": "processor unavailable"})
        _process(charge, scenario, record)

    if nth <= scenario.stalls:
        time.sleep(STALL_S)
    status, body = record.response
    return JSONResponse(status_code=status, content=body,
                        headers={} if owner else {"Idempotency-Replayed": "true"})


@app.post("/charges/cancel")
def cancel_charge(idempotency_key: str = Header(default="")):
    """Close a key for good and report what it did: the charge, or `canceled` if there is none.

    Looking and closing happen under one lock. A caller that only looked could find no charge,
    give the goods back, and then have a delayed request with the same key take the money.
    """
    _require_key(idempotency_key)
    with LOCK:
        record = STATE.keys.get(idempotency_key)
        if record is None:
            record = STATE.keys[idempotency_key] = KeyRecord(
                None, (410, {"detail": "this Idempotency-Key was canceled"}))
        elif record.response is None:
            raise HTTPException(status_code=409, detail="a request with this Idempotency-Key "
                                                        "is still in progress")
        return record.charge or {"status": "canceled"}


@app.get("/charges")
def list_charges(order_id: str):
    """Every charge attempt recorded for an order, for reconciliation."""
    with LOCK:
        return [c for c in STATE.charges if c["order_id"] == order_id]


def _require_key(key: str) -> None:
    if not 1 <= len(key) <= 255:
        raise HTTPException(status_code=400, detail="Idempotency-Key header of 1-255 characters "
                                                    "is required")


def _process(charge: Charge, scenario: Scenario, record: KeyRecord) -> None:
    """Decide the charge once and store the response every retry of this key will get."""
    time.sleep(scenario.processing_s)
    entry = {"charge_id": str(uuid.uuid4()), "order_id": charge.order_id,
             "amount": round(charge.amount, 2),
             "status": "failed" if scenario.decline_code else "captured"}
    if scenario.decline_code:
        response = (402, {"detail": "card declined", "decline_code": scenario.decline_code})
    else:
        response = (201, entry)
    with LOCK:
        STATE.charges.append(entry)
        record.charge = entry
        record.response = response
    if WEBHOOK_URL and scenario.webhook:
        event = {"id": f"evt_{uuid.uuid4().hex}", "created": int(time.time()), "data": entry,
                 "type": "charge.failed" if scenario.decline_code else "charge.succeeded"}
        threading.Thread(target=deliver, args=(event, scenario.webhook_delay_s),
                         daemon=True).start()


def sign(body: bytes, timestamp: int) -> str:
    mac = hmac.new(WEBHOOK_SECRET.encode(), f"{timestamp}.".encode() + body, hashlib.sha256)
    return f"t={timestamp},v1={mac.hexdigest()}"


def deliver(event: dict, delay_s: float = 0) -> bool:
    """At-least-once delivery: retry with backoff until the receiver answers 2xx."""
    time.sleep(delay_s)
    body = json.dumps(event).encode()
    for attempt in range(WEBHOOK_ATTEMPTS):
        if attempt:
            time.sleep(WEBHOOK_BACKOFF_S * 2 ** (attempt - 1))
        try:  # signed per attempt, so a late retry isn't rejected as a stale replay
            r = http.post(WEBHOOK_URL, content=body, headers={
                "Content-Type": "application/json",
                "Payment-Signature": sign(body, int(time.time()))})
            if r.is_success:
                return True
            reason = f"HTTP {r.status_code}"
        except httpx.HTTPError as exc:
            reason = type(exc).__name__
        log.warning("webhook %s attempt %d failed: %s", event["id"], attempt + 1, reason)
    return False
