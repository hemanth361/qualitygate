import pytest

from tests.api.helpers import assert_schema

pytestmark = pytest.mark.api


@pytest.mark.smoke
def test_list_products_matches_schema(catalog_api):
    r = catalog_api.get("/products")
    assert r.status_code == 200
    products = r.json()
    assert products, "catalog should not be empty"
    for p in products:
        assert_schema(p, "product")


def test_get_unknown_product_is_404(catalog_api):
    assert catalog_api.get("/products/9999").status_code == 404


@pytest.mark.xdist_group("inventory")
def test_reserve_decrements_stock(catalog_api, reset_stock):
    before = catalog_api.get("/products/2").json()["stock"]
    r = catalog_api.post("/products/2/reserve", params={"quantity": 2})
    assert r.status_code == 200
    assert r.json()["remaining"] == before - 2


@pytest.mark.xdist_group("inventory")
def test_reserve_out_of_stock_is_409(catalog_api, reset_stock):
    assert catalog_api.post("/products/3/reserve").status_code == 409


@pytest.mark.parametrize("qty", [0, -1])
def test_reserve_rejects_non_positive_quantity(catalog_api, qty):
    assert catalog_api.post("/products/1/reserve", params={"quantity": qty}).status_code == 422
