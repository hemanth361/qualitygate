"""Idempotency-Key on POST /orders: a repeated request must not place a second order."""
import uuid
from concurrent.futures import ThreadPoolExecutor

import httpx
import pytest
from fastapi.testclient import TestClient

from tests.config import DECLINED_CARD, GOOD_CARD, URLS, ApiClient
from tests.payments.cards import OUTAGE, RESPONSE_LOST, SLOW_PROCESSING
from tests.payments.helpers import load_service, poll

pytestmark = pytest.mark.payments
# Tests that compare exact stock buy product 2 on one worker; the rest buy product 1 in parallel.
counts_stock = pytest.mark.xdist_group("inventory")


@pytest.fixture
def stock(catalog_api, reset_stock):
    return lambda: catalog_api.get("/products/2").json()["stock"]


@pytest.fixture
def order(orders_api):
    """Place an order; repeated calls in one test reuse the same key."""
    test_key = f"test-{uuid.uuid4()}"

    def send(card=GOOD_CARD, product_id=1, quantity=1, key=test_key):
        return orders_api.post(
            "/orders", headers={} if key is None else {"Idempotency-Key": key},
            json={"product_id": product_id, "quantity": quantity, "card_number": card})

    return send


def charge_count(order_id: str) -> int:
    return len(ApiClient(URLS["payments"]).get("/charges", params={"order_id": order_id}).json())


@counts_stock
@pytest.mark.smoke
def test_repeated_request_returns_the_first_order(order, stock):
    before = stock()
    first, second = order(product_id=2), order(product_id=2)
    assert (first.status_code, second.status_code) == (201, 201)
    assert second.json() == first.json()
    assert "Idempotency-Replayed" not in first.headers
    assert second.headers["Idempotency-Replayed"] == "true"
    assert charge_count(first.json()["order_id"]) == 1
    assert stock() == before - 1


@counts_stock
def test_without_a_key_each_request_is_an_order(order, stock):
    """Guards the test above: proves a second order would show up in the stock."""
    before = stock()
    ids = {order(product_id=2, key=None).json()["order_id"] for _ in range(2)}
    assert len(ids) == 2
    assert stock() == before - 2


@counts_stock
def test_simultaneous_requests_place_one_order(order, stock):
    before = stock()
    with ThreadPoolExecutor(5) as pool:
        responses = list(pool.map(lambda _: order(SLOW_PROCESSING, product_id=2), range(5)))
    assert sorted(r.status_code for r in responses) == [201] + [409] * 4
    assert all("Retry-After" in r.headers for r in responses if r.status_code == 409)
    assert stock() == before - 1


@pytest.mark.parametrize("changed", [{"product_id": 2}, {"quantity": 3}, {"card": DECLINED_CARD}])
def test_key_reuse_for_a_different_order_is_rejected(order, changed):
    first = order()
    assert order(**changed).status_code == 422
    assert order().json() == first.json()


def test_replay_shows_a_payment_settled_since(order):
    """Repeating the stored 202 forever would leave the customer waiting on a paid order."""
    first = order(RESPONSE_LOST)
    assert (first.status_code, first.json()["status"]) == (202, "pending")
    assert order(RESPONSE_LOST).status_code == 202
    assert poll(lambda: order(RESPONSE_LOST).status_code, 201) == 201
    settled = order(RESPONSE_LOST).json()
    assert settled == first.json() | {"status": "paid"}
    assert charge_count(settled["order_id"]) == 1


@pytest.mark.parametrize("key", ["", "k" * 256])
def test_empty_or_oversized_key_is_rejected(order, key):
    assert order(key=key).status_code == 400


def test_provider_outage_does_not_burn_the_key(order):
    assert order(OUTAGE).status_code == 503
    assert order().status_code == 201


@counts_stock
def test_sold_out_does_not_burn_the_key(order, reset_stock):
    sold_out = order(product_id=3)
    assert sold_out.status_code == 409
    assert "Retry-After" not in sold_out.headers, "waiting will not bring the stock back"
    assert order().status_code == 201


# ---- in-process: these need to look inside the service, or to break its surroundings -------

@pytest.fixture
def service(token):
    module = load_service("orders")
    module.AUTH_URL, module.CATALOG_URL, module.PAYMENTS_URL = (
        URLS["auth"], URLS["catalog"], URLS["payments"])
    client = TestClient(module.app, raise_server_exceptions=False,
                        headers={"Authorization": f"Bearer {token}", "Idempotency-Key": "k"})
    module.send = lambda card=GOOD_CARD: client.post(
        "/orders", json={"product_id": 1, "card_number": card})
    return module


def test_decline_is_replayed_without_a_second_attempt(service):
    first, second = service.send(DECLINED_CARD), service.send(DECLINED_CARD)
    assert (first.status_code, second.status_code) == (402, 402)
    assert second.json() == first.json() == {"detail": "payment failed"}
    assert second.headers["Idempotency-Replayed"] == "true"
    assert len(service.ORDERS) == 1


def test_customers_with_the_same_key_get_their_own_orders(service, monkeypatch):
    ids = set()
    for email in ("a@example.com", "b@example.com"):
        monkeypatch.setattr(service, "_user", lambda _, email=email: email)
        r = service.send()
        assert (r.status_code, r.json()["email"]) == (201, email)
        ids.add(r.json()["order_id"])
    assert len(ids) == 2


def test_catalog_failure_does_not_burn_the_key(service, monkeypatch):
    with monkeypatch.context() as m:
        m.setattr(service, "CATALOG_URL", "http://127.0.0.1:1")
        assert service.send().status_code == 500
    assert service.send().status_code == 201


def test_crash_after_the_order_exists_keeps_the_key(service, monkeypatch):
    """The payment may have gone through, so a retry must find that order, not make another."""
    def crash(*_):
        raise httpx.InvalidURL("unexpected")

    with monkeypatch.context() as m:
        m.setattr(service, "_charge", crash)
        assert service.send().status_code == 500
    r = service.send()
    assert (r.status_code, r.json()["status"]) == (202, "pending")
    assert len(service.ORDERS) == 1
