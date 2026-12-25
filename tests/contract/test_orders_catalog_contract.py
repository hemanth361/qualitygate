"""Consumer-driven contract: the orders service (consumer) depends on catalog (provider).

Consumer side runs against a Pact mock server and writes pacts/orders-catalog.json.
Provider side replays that pact against the real catalog service.
"""
from pathlib import Path

import pytest
import requests
from pact import Consumer, Format, Like, Provider, Verifier

from tests.config import URLS

pytestmark = pytest.mark.contract

PACT_DIR = Path(__file__).resolve().parents[2] / "pacts"
MOCK_PORT = 1234


@pytest.fixture(scope="module")
def pact():
    pact = Consumer("orders").has_pact_with(
        Provider("catalog"), host_name="localhost", port=MOCK_PORT, pact_dir=str(PACT_DIR))
    pact.start_service()
    yield pact
    pact.stop_service()


def test_consumer_get_product(pact):
    expected = {"id": 1, "name": Like("Smart Meter Mini"), "price": Like(49.99), "stock": Like(10)}
    (pact.given("product 1 exists")
         .upon_receiving("a request for product 1")
         .with_request("GET", "/products/1")
         .will_respond_with(200, body=expected))
    with pact:
        r = requests.get(f"{pact.uri}/products/1", timeout=5)
    assert r.json()["id"] == 1


def test_consumer_reserve_stock(pact):
    (pact.given("product 1 has stock")
         .upon_receiving("a stock reservation for product 1")
         .with_request("POST", "/products/1/reserve", query={"quantity": ["1"]})
         .will_respond_with(200, body={"product_id": 1, "reserved": 1,
                                       "remaining": Format().integer}))
    with pact:
        r = requests.post(f"{pact.uri}/products/1/reserve", params={"quantity": 1}, timeout=5)
    assert r.json()["reserved"] == 1


def test_consumer_release_stock(pact):
    (pact.given("product 1 exists")
         .upon_receiving("a stock release for product 1 after a failed payment")
         .with_request("POST", "/products/1/release", query={"quantity": ["1"]})
         .will_respond_with(200, body={"product_id": 1, "released": 1,
                                       "remaining": Format().integer}))
    with pact:
        r = requests.post(f"{pact.uri}/products/1/release", params={"quantity": 1}, timeout=5)
    assert r.json()["released"] == 1


def test_provider_honours_orders_contract():
    """Run after the consumer tests: verifies the real catalog against the generated pact."""
    pact_file = PACT_DIR / "orders-catalog.json"
    if not pact_file.exists():
        pytest.skip("pact file not generated yet; run consumer tests first")
    requests.post(f"{URLS['catalog']}/_test/reset", timeout=10)
    verifier = Verifier(provider="catalog", provider_base_url=URLS["catalog"])
    code, _ = verifier.verify_pacts(str(pact_file))
    assert code == 0, "catalog violates the orders consumer contract"
