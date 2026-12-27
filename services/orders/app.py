"""Orders service: orchestrates auth -> catalog -> payments, and settles orders from webhooks,
or by asking the payment provider when no webhook comes."""
import hashlib
import hmac
import json
import logging
import os
import secrets
import threading
import time
import uuid
from contextlib import asynccontextmanager
from dataclasses import dataclass

import httpx
from fastapi import Depends, FastAPI, Header, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field


@asynccontextmanager
async def lifespan(_: FastAPI):
    stop = threading.Event()
    threading.Thread(target=_reconcile_loop, args=(stop,), daemon=True).start()
    yield
    stop.set()


app = FastAPI(title="orders", lifespan=lifespan)
log = logging.getLogger("uvicorn.error")

AUTH_URL = os.getenv("AUTH_URL", "http://127.0.0.1:8001")
CATALOG_URL = os.getenv("CATALOG_URL", "http://127.0.0.1:8002")
PAYMENTS_URL = os.getenv("PAYMENTS_URL", "http://127.0.0.1:8004")

# One pooled client with an explicit timeout: downstream calls fail fast and predictably
# instead of hanging on httpx's implicit default.
TIMEOUT = float(os.getenv("DOWNSTREAM_TIMEOUT_S", "3"))
http = httpx.Client(timeout=TIMEOUT)

# Two short attempts fit inside the storefront's own 3 s timeout.
PAYMENT_TIMEOUT_S = float(os.getenv("PAYMENT_TIMEOUT_S", "1"))
PAYMENT_ATTEMPTS = 2
PAYMENT_BACKOFF_S = 0.1

WEBHOOK_SECRET = os.getenv("WEBHOOK_SECRET", "")
WEBHOOK_TOLERANCE_S = 300

# How often to look for orders no webhook has settled, and how long to give the webhook first.
RECONCILE_INTERVAL_S = float(os.getenv("RECONCILE_INTERVAL_S", "30"))
RECONCILE_AFTER_S = float(os.getenv("RECONCILE_AFTER_S", "60"))

ORDERS: dict[str, dict] = {}
PENDING_SINCE: dict[str, float] = {}  # order id -> monotonic time, only while pending
SEEN_EVENTS: set[str] = set()
LOCK = threading.Lock()


@dataclass
class KeyRecord:
    """What one customer's Idempotency-Key is buying."""
    fingerprint: str
    order: dict | None = None
    in_flight: bool = True


ORDER_KEYS: dict[tuple[str, str], KeyRecord] = {}  # (email, key): customers can't collide
# Fingerprints cover the card number, so they are keyed: a plain hash of a PAN can be brute-forced.
FINGERPRINT_KEY = secrets.token_bytes(32)


class OrderRequest(BaseModel):
    product_id: int
    quantity: int = Field(default=1, ge=1)
    card_number: str


@app.exception_handler(RequestValidationError)
def validation_error(_: Request, exc: RequestValidationError):
    """FastAPI's default 422 echoes the rejected input, which here can be a card number."""
    return JSONResponse(status_code=422, content={
        "detail": [{k: e[k] for k in ("type", "loc", "msg")} for e in exc.errors()]})


@app.get("/health")
def health():
    return {"status": "ok"}


def _user(authorization: str) -> str:
    r = http.get(f"{AUTH_URL}/validate", headers={"Authorization": authorization})
    if r.status_code != 200:
        raise HTTPException(status_code=401, detail="unauthorized")
    return r.json()["email"]


def _settle(order_id: str, status: str) -> bool:
    """Move a pending order to its final status, once. The API call, the webhook and the
    reconciler race for this, and only the winner of a failed payment gives the stock back."""
    with LOCK:
        order = ORDERS[order_id]
        if order["status"] != "pending":
            return False
        order["status"] = status
        PENDING_SINCE.pop(order_id, None)
    if status == "payment_failed":
        try:
            http.post(f"{CATALOG_URL}/products/{order['product_id']}/release",
                      params={"quantity": order["quantity"]}).raise_for_status()
        except httpx.HTTPError as exc:
            log.error("stock not released for order %s: %s", order_id, type(exc).__name__)
    return True


def _payment_key(order_id: str) -> str:
    return f"order-{order_id}"


def _charge(order: dict, card_number: str) -> str:
    """Return paid, declined, unavailable (certainly not charged) or unknown (maybe charged).

    Every attempt carries the same Idempotency-Key, so retrying after a timeout can't charge twice.
    """
    maybe_charged = False
    for attempt in range(PAYMENT_ATTEMPTS):
        if attempt:
            time.sleep(PAYMENT_BACKOFF_S)
        try:
            r = http.post(f"{PAYMENTS_URL}/charges", timeout=PAYMENT_TIMEOUT_S,
                          headers={"Idempotency-Key": _payment_key(order["order_id"])},
                          json={"order_id": order["order_id"], "amount": order["total"],
                                "card_number": card_number})
        except (httpx.ConnectError, httpx.ConnectTimeout):
            continue  # the request never left, so nothing was charged
        except httpx.TransportError:
            maybe_charged = True
            continue
        if r.status_code == 201:
            return "paid"
        if r.status_code in (400, 402, 422):
            return "declined"
        if r.status_code != 503:  # 409: an earlier attempt is still running
            maybe_charged = True
    return "unknown" if maybe_charged else "unavailable"


@app.post("/orders", status_code=201)
def create_order(req: OrderRequest, authorization: str = Header(default=""),
                 idempotency_key: str | None = Header(default=None)):
    """Place an order. With an Idempotency-Key, repeating the request can't place a second one."""
    email = _user(authorization)
    if idempotency_key is None:
        return _order_response(_place_order(req, email))
    if not 1 <= len(idempotency_key) <= 255:
        raise HTTPException(status_code=400, detail="Idempotency-Key must be 1-255 characters")

    key = (email, idempotency_key)
    fingerprint = hmac.new(FINGERPRINT_KEY, req.model_dump_json().encode(),
                           hashlib.sha256).hexdigest()
    with LOCK:
        record = ORDER_KEYS.get(key)
        owner = record is None
        if owner:
            record = ORDER_KEYS[key] = KeyRecord(fingerprint)
        elif record.fingerprint != fingerprint:
            raise HTTPException(status_code=422, detail="Idempotency-Key was already used with "
                                                        "different parameters")
        elif record.in_flight:
            # Retry-After tells this 409 apart from "insufficient stock".
            raise HTTPException(status_code=409, headers={"Retry-After": "1"},
                                detail="a request with this Idempotency-Key is still in progress")
    if not owner:
        return _order_response(record.order, replayed=True)

    try:
        _place_order(req, email, record)
    finally:
        with LOCK:
            record.in_flight = False
            if record.order is None:  # nothing was bought, so the key must stay usable
                del ORDER_KEYS[key]
    return _order_response(record.order)


def _order_response(order: dict, replayed: bool = False) -> JSONResponse:
    """Answer with the order as it is now, so a replay reports a payment settled since."""
    with LOCK:
        order = dict(order)
    headers = {"Idempotency-Replayed": "true"} if replayed else {}
    if order["status"] == "payment_failed":
        return JSONResponse(status_code=402, content={"detail": "payment failed"}, headers=headers)
    return JSONResponse(status_code=202 if order["status"] == "pending" else 201, content=order,
                        headers=headers)


def _place_order(req: OrderRequest, email: str, record: KeyRecord | None = None) -> dict:
    """Reserve, charge and settle one new order. An HTTPException means nothing was bought."""
    product = http.get(f"{CATALOG_URL}/products/{req.product_id}")
    if product.status_code == 404:
        raise HTTPException(status_code=404, detail="product not found")
    price = product.json()["price"]

    reserve = http.post(f"{CATALOG_URL}/products/{req.product_id}/reserve",
                         params={"quantity": req.quantity})
    if reserve.status_code == 409:
        raise HTTPException(status_code=409, detail="insufficient stock")

    # Stored before charging: the webhook can arrive before the charge response does.
    order_id = str(uuid.uuid4())
    order = {"order_id": order_id, "email": email, "product_id": req.product_id,
             "quantity": req.quantity, "total": round(price * req.quantity, 2),
             "status": "pending"}
    with LOCK:
        ORDERS[order_id] = order
        PENDING_SINCE[order_id] = time.monotonic()
        if record:  # before charging: from here on, a retry must find this order
            record.order = order

    outcome = _charge(order, req.card_number)
    if outcome == "paid":
        _settle(order_id, "paid")
    elif outcome in ("declined", "unavailable"):
        _settle(order_id, "payment_failed")
    if outcome == "unavailable":
        if record:  # certainly not charged: let the customer try again with the same key
            record.order = None
        raise HTTPException(status_code=503, detail="payment provider unavailable")
    # With an unknown outcome the webhook may still have settled the order by now.
    return order


def reconcile(order_id: str) -> str:
    """Settle one pending order from the provider's own record, and return what was found.

    Canceling the payment key gives a final answer either way: the charge that was made, or a
    promise that none can be made any more. Only then is it safe to give the stock back.
    """
    r = http.post(f"{PAYMENTS_URL}/charges/cancel",
                  headers={"Idempotency-Key": _payment_key(order_id)})
    if r.status_code == 409:
        return "in progress"
    r.raise_for_status()
    charge = r.json()
    found = charge["status"]
    if found == "captured" and charge["amount"] != ORDERS[order_id]["total"]:
        log.error("reconcile: charged %s does not match order %s", charge["amount"], order_id)
        return "amount mismatch"  # neither shipping nor refunding is safe: leave it to a person
    status = {"captured": "paid", "failed": "payment_failed", "canceled": "payment_failed"}[found]
    if _settle(order_id, status):
        log.warning("reconcile: order %s is %s (charge %s)", order_id, status, found)
    return found


def reconcile_overdue() -> None:
    cutoff = time.monotonic() - RECONCILE_AFTER_S
    with LOCK:
        overdue = [oid for oid, since in PENDING_SINCE.items() if since <= cutoff]
    for order_id in overdue:
        try:
            reconcile(order_id)
        except Exception as exc:  # noqa: BLE001 - one bad order must not stop the rest
            log.error("reconcile: order %s left pending: %s", order_id, type(exc).__name__)


def _reconcile_loop(stop: threading.Event) -> None:
    while not stop.wait(RECONCILE_INTERVAL_S):
        reconcile_overdue()


@app.get("/orders/{order_id}")
def get_order(order_id: str, authorization: str = Header(default="")):
    email = _user(authorization)
    order = ORDERS.get(order_id)
    if not order or order["email"] != email:
        raise HTTPException(status_code=404, detail="order not found")
    return order


async def raw_body(request: Request) -> bytes:
    return await request.body()


def _verify_signature(body: bytes, header: str) -> None:
    """Check `t=<unix>,v1=<hmac>[,v1=<hmac>]` over the exact bytes received."""
    pairs = [part.strip().partition("=") for part in header.split(",")]
    timestamp = next((v for k, _, v in pairs if k == "t"), "")
    if not (timestamp.isascii() and timestamp.isdigit()):
        raise HTTPException(status_code=400, detail="invalid signature")
    expected = hmac.new(WEBHOOK_SECRET.encode(), f"{timestamp}.".encode() + body,
                        hashlib.sha256).hexdigest().encode()
    # Several v1 values are allowed so the sender can rotate secrets without downtime.
    if not any(hmac.compare_digest(expected, v.encode()) for k, _, v in pairs if k == "v1"):
        raise HTTPException(status_code=400, detail="invalid signature")
    if abs(time.time() - int(timestamp)) > WEBHOOK_TOLERANCE_S:
        raise HTTPException(status_code=400, detail="timestamp outside tolerance")


@app.post("/webhooks/payments")
def payment_webhook(body: bytes = Depends(raw_body), payment_signature: str = Header(default="")):
    if not WEBHOOK_SECRET:  # fail closed: an unset secret must not mean "accept anything"
        raise HTTPException(status_code=503, detail="webhooks are not configured")
    _verify_signature(body, payment_signature)
    try:
        event = json.loads(body)
        event_id, kind, data = event["id"], event["type"], event["data"]
        order_id, amount = data["order_id"], data["amount"]
    except (ValueError, KeyError, TypeError) as exc:
        raise HTTPException(status_code=400, detail="malformed event") from exc

    with LOCK:
        if event_id in SEEN_EVENTS:
            return {"result": "duplicate"}
        SEEN_EVENTS.add(event_id)

    # Anything we can't act on is still acknowledged, or the provider would retry it for nothing.
    status = {"charge.succeeded": "paid", "charge.failed": "payment_failed"}.get(kind)
    order = ORDERS.get(order_id)
    if not status or not order:
        return {"result": "ignored"}
    if amount != order["total"]:
        log.error("webhook %s: amount %s does not match order %s", event_id, amount, order_id)
        return {"result": "ignored"}
    return {"result": "applied" if _settle(order_id, status) else "ignored"}
