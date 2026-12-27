"""What the Buy button does when the orders service is slow, busy or gone.

The storefront runs in-process against a scripted orders service, so each failure is exact.
"""
import uuid

import httpx
import pytest
from fastapi.testclient import TestClient

from tests.config import GOOD_CARD
from tests.payments.helpers import load_service

pytestmark = pytest.mark.payments

PLACED = httpx.Response(201, json={"order_id": "o-1", "total": 49.99})
BUSY = httpx.Response(409, headers={"Retry-After": "1"}, json={"detail": "still in progress"})
SOLD_OUT = httpx.Response(409, json={"detail": "insufficient stock"})
KEY_REUSED = httpx.Response(422, json={"detail": "Idempotency-Key was already used"})
TIMEOUT = httpx.ReadTimeout("no answer")
REFUSED = httpx.ConnectError("refused")


@pytest.fixture
def buy():
    """Press Buy once while the orders service gives these answers; the last one repeats."""
    def press(*answers):
        web, keys, script = load_service("web"), [], list(answers)
        web.ORDER_WAIT_S, web.ORDER_POLL_S = 0.2, 0.01

        def respond(request):
            keys.append(request.headers["Idempotency-Key"])
            answer = script.pop(0) if len(script) > 1 else script[0]
            if isinstance(answer, Exception):
                raise answer
            return answer

        web.http = httpx.Client(transport=httpx.MockTransport(respond))
        form_key = str(uuid.uuid4())
        page = TestClient(web.app).post(
            "/buy/1", data={"card_number": GOOD_CARD, "idempotency_key": form_key})
        assert set(keys) == {form_key}, "every attempt must carry the form's own key"
        return page, len(keys)

    return press


@pytest.mark.parametrize("first", [TIMEOUT, BUSY])
def test_waits_for_the_order_already_being_placed(buy, first):
    page, attempts = buy(first, PLACED)
    assert "order-confirmation" in page.text
    assert attempts == 2


@pytest.mark.parametrize("answers", [(TIMEOUT,), (BUSY,), (TIMEOUT, REFUSED)])
def test_never_invites_a_second_payment_when_the_order_may_exist(buy, answers):
    page, attempts = buy(*answers)
    assert "do not pay again" in page.text
    assert attempts > 1


def test_unreachable_service_says_please_retry(buy):
    page, attempts = buy(REFUSED)
    assert (page.status_code, attempts) == (503, 1)
    assert "please retry" in page.text


@pytest.mark.parametrize("answer,message", [
    (SOLD_OUT, "insufficient stock"), (KEY_REUSED, "please start again")])
def test_final_answers_are_shown_at_once(buy, answer, message):
    page, attempts = buy(answer)
    assert message in page.text
    assert attempts == 1


def test_each_form_has_its_own_key_and_is_not_cached():
    web = load_service("web")
    items = [{"id": i, "name": "x", "price": 1.0, "stock": 1} for i in (1, 2)]
    web.http = httpx.Client(transport=httpx.MockTransport(
        lambda _: httpx.Response(200, json=items)))
    client = TestClient(web.app, cookies={"token": "t"})
    pages = [client.get("/products") for _ in range(2)]
    keys = [part.split('"')[0] for page in pages
            for part in page.text.split('name="idempotency_key" value="')[1:]]
    assert len(keys) == len(set(keys)) == 4
    assert all(page.headers["Cache-Control"] == "no-store" for page in pages)
