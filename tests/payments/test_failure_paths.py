"""What an order does when the payment fails, stalls or can't be reached.

Each test checks three things that must agree: the order, the charges recorded, and the stock.
"""
import pytest

from tests.api.helpers import assert_schema
from tests.config import URLS, ApiClient
from tests.payments.cards import (DECLINE_LOST, DECLINES, OUTAGE, OUTAGE_ONCE, RESPONSE_LOST,
                                  RESPONSE_LOST_ONCE)
from tests.payments.helpers import poll

# One worker for all of them: they compare exact stock of product 2.
pytestmark = [pytest.mark.payments, pytest.mark.xdist_group("inventory")]


@pytest.fixture
def stock(catalog_api, reset_stock):
    return lambda: catalog_api.get("/products/2").json()["stock"]


@pytest.fixture
def buy(orders_api, stock):
    return lambda card: orders_api.post(
        "/orders", json={"product_id": 2, "quantity": 2, "card_number": card})


def charges(order_id: str) -> list[str]:
    r = ApiClient(URLS["payments"]).get("/charges", params={"order_id": order_id})
    return [c["status"] for c in r.json()]


@pytest.mark.parametrize("card", DECLINES)
def test_declined_payment_gives_the_stock_back(buy, stock, card):
    before = stock()
    r = buy(card)
    assert (r.status_code, r.json()["detail"]) == (402, "payment failed")
    assert stock() == before


def test_unreachable_provider_is_503_and_gives_the_stock_back(buy, stock):
    before = stock()
    assert buy(OUTAGE).status_code == 503
    assert stock() == before


def test_brief_outage_is_retried(buy, stock):
    before = stock()
    r = buy(OUTAGE_ONCE)
    assert (r.status_code, r.json()["status"]) == (201, "paid")
    assert charges(r.json()["order_id"]) == ["captured"]
    assert stock() == before - 2


@pytest.mark.smoke
def test_timeout_after_capture_is_retried_without_double_charge(buy, stock):
    """The classic double-charge bug: the money moved, but the response never arrived."""
    before = stock()
    r = buy(RESPONSE_LOST_ONCE)
    assert (r.status_code, r.json()["status"]) == (201, "paid")
    assert charges(r.json()["order_id"]) == ["captured"]
    assert stock() == before - 2


@pytest.mark.parametrize("card,charge,final,returned", [
    (RESPONSE_LOST, "captured", "paid", 0),
    (DECLINE_LOST, "failed", "payment_failed", 2),
])
def test_unknown_outcome_stays_pending_until_the_webhook(buy, stock, orders_api, card, charge,
                                                         final, returned):
    before = stock()
    r = buy(card)
    order = r.json()
    assert (r.status_code, order["status"]) == (202, "pending")
    assert_schema(order, "order")
    assert stock() == before - 2, "stock must stay reserved while the payment may have succeeded"

    assert poll(lambda: orders_api.get(f"/orders/{order['order_id']}").json()["status"],
                final) == final
    assert charges(order["order_id"]) == [charge]
    assert poll(stock, before - 2 + returned) == before - 2 + returned
