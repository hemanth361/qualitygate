"""End-to-end order flow across auth -> catalog -> payments, verified at the API layer."""
import pytest

from tests.api.helpers import assert_schema
from tests.config import DECLINED_CARD, GOOD_CARD, ApiClient, URLS

pytestmark = pytest.mark.api


@pytest.mark.smoke
def test_create_order_happy_path(orders_api):
    r = orders_api.post("/orders", json={"product_id": 1, "quantity": 2, "card_number": GOOD_CARD})
    assert r.status_code == 201
    order = r.json()
    assert_schema(order, "order")
    assert order["status"] == "paid"
    assert order["total"] == pytest.approx(99.98)


def test_order_is_readable_by_owner(orders_api):
    created = orders_api.post("/orders", json={"product_id": 1, "card_number": GOOD_CARD}).json()
    r = orders_api.get(f"/orders/{created['order_id']}")
    assert r.status_code == 200
    assert r.json() == created


def test_order_requires_auth():
    anon = ApiClient(URLS["orders"])
    r = anon.post("/orders", json={"product_id": 1, "card_number": GOOD_CARD})
    assert r.status_code == 401


def test_declined_card_returns_402(orders_api):
    r = orders_api.post("/orders", json={"product_id": 1, "card_number": DECLINED_CARD})
    assert r.status_code == 402


@pytest.mark.xdist_group("inventory")
def test_out_of_stock_returns_409(orders_api, reset_stock):
    r = orders_api.post("/orders", json={"product_id": 3, "card_number": GOOD_CARD})
    assert r.status_code == 409


def test_unknown_product_returns_404(orders_api):
    r = orders_api.post("/orders", json={"product_id": 9999, "card_number": GOOD_CARD})
    assert r.status_code == 404


@pytest.mark.xdist_group("inventory")
def test_stock_is_consumed_by_order(orders_api, catalog_api, reset_stock):
    before = catalog_api.get("/products/2").json()["stock"]
    orders_api.post("/orders", json={"product_id": 2, "quantity": 1, "card_number": GOOD_CARD})
    assert catalog_api.get("/products/2").json()["stock"] == before - 1
