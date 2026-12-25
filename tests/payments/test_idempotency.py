"""Idempotency keys: a retried or duplicated charge request must never charge twice."""
import uuid
from concurrent.futures import ThreadPoolExecutor

import pytest

from tests.config import DECLINED_CARD, GOOD_CARD, URLS, ApiClient
from tests.payments.cards import DECLINES, OUTAGE_ONCE, SLOW_PROCESSING

pytestmark = pytest.mark.payments


@pytest.fixture
def charge():
    """Send a charge for one unique order; repeated calls reuse its order id and key."""
    api, order_id = ApiClient(URLS["payments"]), f"test-{uuid.uuid4()}"

    def send(card=GOOD_CARD, amount=10.0, key=f"key-{order_id}"):
        return api.post("/charges", headers={} if key is None else {"Idempotency-Key": key},
                        json={"order_id": order_id, "amount": amount, "card_number": card})

    send.recorded = lambda: api.get("/charges", params={"order_id": order_id}).json()
    return send


@pytest.mark.smoke
def test_same_key_replays_the_first_response(charge):
    first, second = charge(), charge()
    assert (first.status_code, second.status_code) == (201, 201)
    assert second.json() == first.json()
    assert "Idempotency-Replayed" not in first.headers
    assert second.headers["Idempotency-Replayed"] == "true"
    assert len(charge.recorded()) == 1


def test_new_key_is_a_new_charge(charge):
    """Guards the test above: proves the ledger would show a second charge if one happened."""
    assert charge(key=str(uuid.uuid4())).json() != charge(key=str(uuid.uuid4())).json()
    assert len(charge.recorded()) == 2


@pytest.mark.parametrize("changed", [{"amount": 99.0}, {"card": DECLINED_CARD}])
def test_key_reuse_with_different_parameters_is_rejected(charge, changed):
    original = charge()
    assert charge(**changed).status_code == 422
    assert charge().json() == original.json()
    assert len(charge.recorded()) == 1


def test_concurrent_duplicates_charge_once(charge):
    with ThreadPoolExecutor(10) as pool:
        codes = sorted(r.status_code for r in pool.map(lambda _: charge(SLOW_PROCESSING), range(10)))
    assert codes == [201] + [409] * 9
    assert charge(SLOW_PROCESSING).headers["Idempotency-Replayed"] == "true"
    assert len(charge.recorded()) == 1


@pytest.mark.parametrize("card,code", DECLINES.items())
def test_decline_is_replayed_with_its_reason(charge, card, code):
    first, second = charge(card), charge(card)
    assert (first.status_code, second.status_code) == (402, 402)
    assert first.json() == second.json() == {"detail": "card declined", "decline_code": code}
    assert [c["status"] for c in charge.recorded()] == ["failed"]


def test_outage_does_not_burn_the_key(charge):
    """A 503 charged nothing. Replaying it would make the order impossible to pay for."""
    assert charge(OUTAGE_ONCE).status_code == 503
    assert charge.recorded() == []
    assert charge(OUTAGE_ONCE).status_code == 201
    assert len(charge.recorded()) == 1


@pytest.mark.parametrize("key", [None, "", "k" * 256])
def test_missing_or_oversized_key_is_rejected(charge, key):
    assert charge(key=key).status_code == 400
    assert charge.recorded() == []


def test_card_number_is_never_echoed(charge, orders_api):
    too_long = GOOD_CARD + "0000"
    invalid_charge = charge(card=too_long)
    invalid_order = orders_api.post("/orders", json={"card_number": GOOD_CARD})  # no product_id
    assert (invalid_charge.status_code, invalid_order.status_code) == (422, 422)
    for r in (invalid_charge, invalid_order, charge()):
        assert GOOD_CARD not in r.text
    assert GOOD_CARD not in str(charge.recorded())
