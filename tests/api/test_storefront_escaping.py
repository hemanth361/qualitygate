"""Text the storefront did not write itself must reach the page as text, never as markup.

The storefront runs in-process, so hostile upstream answers can be scripted.
"""
import uuid

import httpx
import pytest
from fastapi.testclient import TestClient

from tests.config import GOOD_CARD
from tests.payments.helpers import load_service

pytestmark = pytest.mark.api

HOSTILE = "<script>alert('x')</script>"
ESCAPED = "&lt;script&gt;alert(&#x27;x&#x27;)&lt;/script&gt;"


def storefront(status: int, body) -> TestClient:
    web = load_service("web")
    web.http = httpx.Client(transport=httpx.MockTransport(
        lambda _: httpx.Response(status, json=body)))
    return TestClient(web.app, cookies={"token": "t"})


def buy(shop: TestClient) -> httpx.Response:
    return shop.post("/buy/1", data={"card_number": GOOD_CARD,
                                     "idempotency_key": str(uuid.uuid4())})


@pytest.mark.parametrize("open_page", [
    pytest.param(lambda: storefront(200, {}).get("/", params={"error": HOSTILE}),
                 id="login error taken from the URL"),
    pytest.param(lambda: storefront(200, [{"id": 1, "name": HOSTILE, "price": 1.0,
                                           "stock": 1}]).get("/products"), id="product name"),
    pytest.param(lambda: buy(storefront(409, {"detail": HOSTILE})), id="order error"),
    pytest.param(lambda: buy(storefront(201, {"order_id": HOSTILE, "total": 1.0})),
                 id="confirmed order id"),
    pytest.param(lambda: buy(storefront(202, {"order_id": HOSTILE, "total": 1.0})),
                 id="pending order id"),
])
def test_foreign_text_is_escaped(open_page):
    html = open_page().text
    assert HOSTILE not in html
    assert ESCAPED in html
