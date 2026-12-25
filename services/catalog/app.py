"""Catalog service: product listing and stock."""
import copy
import os
import threading

from fastapi import FastAPI, HTTPException

app = FastAPI(title="catalog")

SEED = {
    # Product 1 is the load-test SKU: stock is configurable so k6 never exhausts it mid-run.
    1: {"id": 1, "name": "Smart Meter Mini", "price": 49.99,
        "stock": int(os.getenv("SEED_STOCK", "1000"))},
    2: {"id": 2, "name": "Grid Gateway", "price": 199.0, "stock": 5},
    3: {"id": 3, "name": "Sensor Pack", "price": 19.5, "stock": 0},
}
PRODUCTS = copy.deepcopy(SEED)
STOCK_LOCK = threading.Lock()  # check-then-decrement must be atomic or parallel orders oversell


@app.post("/_test/reset")
def reset():
    """Test-only hook: restores seed stock so tests stay independent."""
    if os.getenv("TEST_MODE") != "1":
        raise HTTPException(status_code=404)
    with STOCK_LOCK:
        PRODUCTS.update(copy.deepcopy(SEED))
    return {"reset": True}


@app.get("/health")
def health():
    return {"status": "ok"}


@app.get("/products")
def list_products():
    return list(PRODUCTS.values())


@app.get("/products/{product_id}")
def get_product(product_id: int):
    if product_id not in PRODUCTS:
        raise HTTPException(status_code=404, detail="product not found")
    return PRODUCTS[product_id]


@app.post("/products/{product_id}/reserve")
def reserve(product_id: int, quantity: int = 1):
    product = get_product(product_id)
    if quantity < 1:
        raise HTTPException(status_code=422, detail="quantity must be >= 1")
    with STOCK_LOCK:
        if product["stock"] < quantity:
            raise HTTPException(status_code=409, detail="insufficient stock")
        product["stock"] -= quantity
        return {"product_id": product_id, "reserved": quantity, "remaining": product["stock"]}


@app.post("/products/{product_id}/release")
def release(product_id: int, quantity: int = 1):
    """Undo a reservation whose payment failed."""
    product = get_product(product_id)
    if quantity < 1:
        raise HTTPException(status_code=422, detail="quantity must be >= 1")
    with STOCK_LOCK:
        product["stock"] += quantity
        return {"product_id": product_id, "released": quantity, "remaining": product["stock"]}
