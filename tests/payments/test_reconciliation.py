"""Orders whose payment answer never came: the reconciler asks the provider and settles them.

The orders service runs in-process here, with its own orders and a fast reconciler, against the
real auth, catalog and payments services. The deployed one waits a minute, and speeding that up
would settle the orders other tests need to stay pending.
"""
import importlib.util
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

from tests.config import GOOD_CARD, URLS, ApiClient
from tests.payments.cards import (
    DECLINE_LOST,
    REQUEST_LOST,
    RESPONSE_AND_WEBHOOK_LOST,
    SLOW_PROCESSING,
)
from tests.payments.helpers import event_for, poll, signature

pytestmark = pytest.mark.payments
# Tests that compare exact stock buy product 2 on one worker; the rest buy product 1 in parallel.
counts_stock = pytest.mark.xdist_group("inventory")

APP = Path(__file__).resolve().parents[2] / "services" / "orders" / "app.py"
SECRET = "whsec_reconcile_test"


@pytest.fixture
def orders():
    """The orders module with its background loop effectively off: tests call it directly."""
    spec = importlib.util.spec_from_file_location("orders_under_test", APP)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    module.AUTH_URL, module.CATALOG_URL, module.PAYMENTS_URL = (
        URLS["auth"], URLS["catalog"], URLS["payments"])
    module.WEBHOOK_SECRET = SECRET
    module.RECONCILE_INTERVAL_S, module.RECONCILE_AFTER_S = 3600, 0
    return module


@pytest.fixture
def stock(catalog_api, reset_stock):
    return lambda: catalog_api.get("/products/2").json()["stock"]


@pytest.fixture
def buy(orders, token):
    """Place an order for two of a product and return it, still pending."""
    client = TestClient(orders.app, headers={"Authorization": f"Bearer {token}"})

    def place(card, product_id=1):
        r = client.post("/orders", json={"product_id": product_id, "quantity": 2,
                                         "card_number": card})
        assert (r.status_code, r.json()["status"]) == (202, "pending")
        return r.json()

    place.client = client
    return place


@pytest.fixture
def status(orders):
    return lambda order: orders.ORDERS[order["order_id"]]["status"]


@pytest.mark.smoke
@counts_stock
@pytest.mark.parametrize("card,found,final,returned", [
    (RESPONSE_AND_WEBHOOK_LOST, "captured", "paid", 0),
    (DECLINE_LOST, "failed", "payment_failed", 2),
    (REQUEST_LOST, "canceled", "payment_failed", 2),
])
def test_order_is_settled_from_the_providers_record(orders, buy, stock, status, card, found,
                                                    final, returned):
    before = stock()
    order = buy(card, product_id=2)
    assert stock() == before - 2

    assert orders.reconcile(order["order_id"]) == found
    assert status(order) == final
    assert stock() == before - 2 + returned


def test_background_loop_settles_without_being_asked(orders, buy, status):
    orders.RECONCILE_INTERVAL_S, orders.RECONCILE_AFTER_S = 0.1, 3  # after both charge attempts
    with buy.client:  # entering the client runs the app's startup, which starts the loop
        order = buy(RESPONSE_AND_WEBHOOK_LOST)
        assert poll(lambda: status(order), "paid") == "paid"


def test_webhook_gets_its_chance_first(orders, buy, status):
    order = buy(RESPONSE_AND_WEBHOOK_LOST)
    orders.RECONCILE_AFTER_S = 60
    orders.reconcile_overdue()
    assert status(order) == "pending"
    orders.PENDING_SINCE[order["order_id"]] -= 61
    orders.reconcile_overdue()
    assert status(order) == "paid"


@counts_stock
def test_reconciler_and_webhook_together_release_stock_once(orders, buy, stock, status):
    before = stock()
    order = buy(REQUEST_LOST, product_id=2)
    body = event_for(order, "charge.failed")

    def webhook():
        return buy.client.post("/webhooks/payments", content=body,
                               headers={"Payment-Signature": signature(body, secret=SECRET)})

    with ThreadPoolExecutor(8) as pool:
        jobs = [pool.submit(webhook if i % 2 else lambda: orders.reconcile(order["order_id"]))
                for i in range(8)]
        for job in jobs:
            job.result()
    assert status(order) == "payment_failed"
    assert stock() == before


@counts_stock
def test_provider_outage_leaves_the_order_for_the_next_pass(orders, buy, stock, status):
    order, held = buy(REQUEST_LOST, product_id=2), stock()
    orders.PAYMENTS_URL = "http://127.0.0.1:1"
    orders.reconcile_overdue()
    assert (status(order), stock()) == ("pending", held)
    orders.PAYMENTS_URL = URLS["payments"]
    orders.reconcile_overdue()
    assert status(order) == "payment_failed"


def test_one_failing_order_does_not_block_the_others(orders, buy, status, monkeypatch):
    first, second = buy(REQUEST_LOST), buy(REQUEST_LOST)
    real = orders.reconcile

    def flaky(order_id):
        if order_id == first["order_id"]:
            raise httpx.ReadTimeout("slow")
        return real(order_id)

    monkeypatch.setattr(orders, "reconcile", flaky)
    orders.reconcile_overdue()
    assert (status(first), status(second)) == ("pending", "payment_failed")


@counts_stock
def test_captured_amount_that_does_not_match_is_left_for_a_person(orders, buy, stock, status):
    order, held = buy(RESPONSE_AND_WEBHOOK_LOST, product_id=2), stock()
    orders.ORDERS[order["order_id"]]["total"] += 1
    assert orders.reconcile(order["order_id"]) == "amount mismatch"
    assert (status(order), stock()) == ("pending", held)


def test_settled_orders_are_not_looked_up_again(orders, buy):
    buy(RESPONSE_AND_WEBHOOK_LOST)
    orders.reconcile_overdue()
    paid = buy.client.post("/orders", json={"product_id": 1, "card_number": GOOD_CARD})
    assert paid.status_code == 201
    assert orders.PENDING_SINCE == {}


# ---- the provider side: canceling a key ---------------------------------------------------

@pytest.fixture
def key():
    """Charge, cancel and read back one unique Idempotency-Key."""
    api, order_id = ApiClient(URLS["payments"]), f"test-{uuid.uuid4()}"
    headers = {"Idempotency-Key": f"key-{order_id}"}

    class Key:
        def charge(self, card=GOOD_CARD):
            return api.post("/charges", headers=headers, json={
                "order_id": order_id, "amount": 10.0, "card_number": card})

        def cancel(self):
            return api.post("/charges/cancel", headers=headers)

        def recorded(self):
            return api.get("/charges", params={"order_id": order_id}).json()

    return Key()


def test_canceled_key_can_never_charge(key):
    """The delayed request that arrives after the stock went back must not take the money."""
    assert key.cancel().json() == {"status": "canceled"}
    assert [key.charge().status_code for _ in range(2)] == [410, 410]
    assert key.recorded() == []
    assert key.cancel().json() == {"status": "canceled"}


def test_cancel_after_capture_reports_the_charge(key):
    charged = key.charge().json()
    assert key.cancel().json() == charged
    assert key.charge().json() == charged, "canceling must not disturb a finished charge"


def test_cancel_while_charging_is_refused(key):
    with ThreadPoolExecutor(1) as pool:
        charging = pool.submit(key.charge, SLOW_PROCESSING)
        time.sleep(0.4)
        assert key.cancel().status_code == 409
        assert charging.result().status_code == 201


def test_cancel_needs_a_key():
    assert ApiClient(URLS["payments"]).post("/charges/cancel").status_code == 400
