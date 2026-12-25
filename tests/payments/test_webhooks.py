"""Webhook receiver: only authentic, fresh, first-time events may change an order.

The order under test was charged but nobody was told, so it stays pending until a test sends
an event itself.
"""
import json
from concurrent.futures import ThreadPoolExecutor

import pytest

from tests.payments.cards import RESPONSE_AND_WEBHOOK_LOST
from tests.payments.helpers import event_for, send_webhook, signature

# These buy product 1, whose stock no test counts; the one stock test joins the inventory group.
pytestmark = pytest.mark.payments


@pytest.fixture
def order(orders_api):
    r = orders_api.post("/orders", json={"product_id": 1, "card_number": RESPONSE_AND_WEBHOOK_LOST})
    assert r.status_code == 202
    return r.json()


@pytest.fixture
def status(orders_api, order):
    return lambda: orders_api.get(f"/orders/{order['order_id']}").json()["status"]


def swap_timestamp(body):
    """A captured signature with a fresher timestamp pasted in."""
    old = signature(body, age=3600)
    return signature(body).split(",")[0] + "," + old.split(",")[1]


FORGERIES = {
    "no signature": lambda body: "",
    "garbage": lambda body: "not-a-signature",
    "timestamp only": lambda body: signature(body).split(",")[0],
    "wrong secret": lambda body: signature(body, secret="whsec_attacker"),
    "empty secret": lambda body: signature(body, secret=""),
    "signed for another body": lambda body: signature(body + b" "),
    "swapped timestamp": swap_timestamp,
    "unknown scheme": lambda body: signature(body).replace("v1=", "v0="),
    "non-ascii": lambda body: "t=\u00b2,v1=\u00e9",
    "too old": lambda body: signature(body, age=310),
    "from the future": lambda body: signature(body, age=-310),
}


@pytest.mark.smoke
def test_forged_events_never_change_the_order(order, status):
    for name, forge in FORGERIES.items():
        body = event_for(order)
        r = send_webhook(body, forge(body).encode("latin-1"))
        assert r.status_code == 400, f"{name}: accepted with {r.status_code}"
        assert status() == "pending", name
    # The same kind of event with a real signature works, so the rejections above mean something.
    assert send_webhook(event_for(order)).json() == {"result": "applied"}
    assert status() == "paid"


def test_reserialised_body_is_rejected(order, status):
    """Same JSON, different bytes: the signature covers what was sent, not what it parses to."""
    body = event_for(order)
    compact = json.dumps(json.loads(body), separators=(",", ":")).encode()
    assert compact != body
    assert send_webhook(compact, signature(body)).status_code == 400
    assert status() == "pending"


def test_secret_rotation_accepts_either_signature(order, status):
    body = event_for(order)
    old, new = signature(body, secret="whsec_previous"), signature(body)
    assert send_webhook(body, f"{old},{new.split(',')[1]}").json() == {"result": "applied"}
    assert status() == "paid"


def test_late_but_tolerated_event_is_accepted(order):
    body = event_for(order)
    assert send_webhook(body, signature(body, age=280)).json() == {"result": "applied"}


def test_concurrent_redelivery_is_applied_once(order, status):
    body = event_for(order)
    with ThreadPoolExecutor(8) as pool:
        results = sorted(r.json()["result"] for r in pool.map(lambda _: send_webhook(body), range(8)))
    assert results == ["applied"] + ["duplicate"] * 7
    assert status() == "paid"


@pytest.mark.parametrize("first,second,final", [
    ("charge.succeeded", "charge.failed", "paid"),
    ("charge.failed", "charge.succeeded", "payment_failed"),
])
def test_settled_order_ignores_a_contradicting_event(order, status, first, second, final):
    assert send_webhook(event_for(order, first)).json() == {"result": "applied"}
    assert send_webhook(event_for(order, second)).json() == {"result": "ignored"}
    assert status() == final


@pytest.mark.parametrize("kind,data", [
    ("charge.succeeded", {"amount": 0.01}),
    ("charge.succeeded", {"order_id": "no-such-order"}),
    ("charge.disputed", {}),
])
def test_event_that_does_not_fit_is_acknowledged_but_ignored(order, status, kind, data):
    r = send_webhook(event_for(order, kind, **data))
    assert (r.status_code, r.json()) == (200, {"result": "ignored"})
    assert status() == "pending"


@pytest.mark.parametrize("body", [b"", b"not json", b"[]", b"{}", b'{"id": "evt_1"}'])
def test_signed_but_malformed_body_is_400(body):
    assert send_webhook(body).status_code == 400


@pytest.mark.xdist_group("inventory")
def test_redelivered_failure_releases_stock_once(orders_api, catalog_api, reset_stock):
    def stock():
        return catalog_api.get("/products/2").json()["stock"]

    before = stock()
    order = orders_api.post("/orders", json={"product_id": 2, "quantity": 2,
                                             "card_number": RESPONSE_AND_WEBHOOK_LOST}).json()
    assert stock() == before - 2
    body = event_for(order, "charge.failed")
    for event in (body, body, event_for(order, "charge.failed")):
        send_webhook(event)
    assert stock() == before
