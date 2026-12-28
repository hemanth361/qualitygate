"""Critical user journeys. Run per browser: pytest tests/ui --browser chromium|firefox|webkit"""
import re

import pytest
import requests
from playwright.sync_api import expect

from tests.config import DECLINED_CARD, DEMO_USER, GOOD_CARD, URLS
from tests.payments.cards import RESPONSE_LOST, SLOW_PROCESSING
from tests.ui.pages.catalog_page import CatalogPage
from tests.ui.pages.login_page import LoginPage

pytestmark = pytest.mark.ui


@pytest.fixture
def catalog(page) -> CatalogPage:
    return LoginPage(page).open().login(DEMO_USER["email"], DEMO_USER["password"])


@pytest.mark.smoke
def test_login_lands_on_catalog(catalog):
    expect(catalog.page).to_have_url(re.compile(r"/products$"))
    expect(catalog.product(1)).to_contain_text("Smart Meter Mini")


def test_invalid_login_shows_error(page):
    login = LoginPage(page).open()
    login.login(DEMO_USER["email"], "wrong-password")
    expect(login.error).to_have_text("Invalid email or password")


def test_catalog_requires_login(page):
    page.goto(f"{URLS['web']}/products")
    expect(page).to_have_url(re.compile(r"/$"))


@pytest.mark.smoke
def test_purchase_shows_confirmation_and_total(catalog):
    result = catalog.buy(1)
    expect(result.confirmation).to_be_visible()
    expect(result.total).to_have_text("$49.99")


def test_declined_card_shows_payment_error(catalog):
    result = catalog.buy(1, card_number=DECLINED_CARD)
    expect(result.error).to_contain_text("payment failed")


def test_unconfirmed_payment_tells_customer_not_to_pay_again(catalog, orders_api):
    result = catalog.buy(1, card_number=RESPONSE_LOST)
    expect(result.pending).to_contain_text("do not pay again")
    order_id = result.order_id.inner_text()
    assert orders_api.get(f"/orders/{order_id}").json()["total"] == 49.99


@pytest.mark.xdist_group("inventory")
def test_double_click_on_buy_places_one_order(catalog, reset_stock):
    def stock():
        return requests.get(f"{URLS['catalog']}/products/2", timeout=10).json()["stock"]

    before, sent = stock(), []
    catalog.page.on("request", lambda r: sent.append(r) if "/buy/" in r.url else None)
    result = catalog.buy(2, card_number=SLOW_PROCESSING, clicks=2)
    expect(result.confirmation).to_be_visible()
    assert len(sent) == 2, "the browser must really submit twice for this test to mean anything"
    assert stock() == before - 1


def test_going_back_after_a_decline_allows_another_card(catalog):
    expect(catalog.buy(1, card_number=DECLINED_CARD).error).to_be_visible()
    catalog.page.go_back()
    expect(catalog.buy(1, card_number=GOOD_CARD).confirmation).to_be_visible()
