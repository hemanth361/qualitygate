import hashlib
import hmac
import json
import time
import uuid

from tests.config import URLS, WEBHOOK_SECRET, ApiClient


def poll(probe, want, timeout: float = 8):
    """Call probe() until it returns `want`; return the last value seen."""
    deadline = time.monotonic() + timeout
    while (got := probe()) != want and time.monotonic() < deadline:
        time.sleep(0.1)
    return got


def signature(body: bytes, *, secret: str = WEBHOOK_SECRET, age: int = 0) -> str:
    """Written from the documented scheme, not imported from the service, so a bug can't hide
    by being on both sides."""
    t = int(time.time()) - age
    return f"t={t},v1={hmac.new(secret.encode(), b'%d.' % t + body, hashlib.sha256).hexdigest()}"


def event_for(order: dict, kind: str = "charge.succeeded", **data) -> bytes:
    return json.dumps({
        "id": f"evt_{uuid.uuid4().hex}", "type": kind, "created": int(time.time()),
        "data": {"charge_id": str(uuid.uuid4()), "order_id": order["order_id"],
                 "amount": order["total"], "status": "captured"} | data}).encode()


def send_webhook(body: bytes, header: str | None = None):
    header = signature(body) if header is None else header
    return ApiClient(URLS["orders"]).post(
        "/webhooks/payments", data=body,
        headers={"Content-Type": "application/json", "Payment-Signature": header})
