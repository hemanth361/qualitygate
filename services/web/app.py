"""Web storefront: server-rendered pages that call the backend services."""
import os
import time
import uuid
from html import escape
from typing import Annotated

import httpx
from fastapi import FastAPI, Form, Request
from fastapi.responses import HTMLResponse, RedirectResponse

app = FastAPI(title="web")

AUTH_URL = os.getenv("AUTH_URL", "http://127.0.0.1:8001")
CATALOG_URL = os.getenv("CATALOG_URL", "http://127.0.0.1:8002")
ORDERS_URL = os.getenv("ORDERS_URL", "http://127.0.0.1:8003")

# One pooled client with an explicit timeout: downstream calls fail fast and predictably
# instead of hanging on httpx's implicit default.
TIMEOUT = float(os.getenv("DOWNSTREAM_TIMEOUT_S", "3"))
http = httpx.Client(timeout=TIMEOUT)

# How long a customer waits for an order before being told it is still being confirmed.
ORDER_WAIT_S = float(os.getenv("ORDER_WAIT_S", "8"))
ORDER_POLL_S = 0.25


def page(body: str) -> HTMLResponse:
    return HTMLResponse(f"""<!doctype html><html><head><title>QualityGate Shop</title>
<style>
body{{font:14px/1.5 Inter,"Segoe UI",system-ui,sans-serif;color:#171717;max-width:640px;
margin:2rem auto;padding:0 1rem}}
h1{{font-size:22px;font-weight:600;letter-spacing:-.02em}}
a{{color:inherit}}
.card{{border:1px solid #e5e5e5;border-radius:2px;padding:1rem;margin:.5rem 0}}
.card form{{margin-top:.75rem}}
input{{font:inherit;height:36px;box-sizing:border-box;padding:0 .75rem;border:1px solid #e5e5e5;
border-radius:2px;margin:.25rem .5rem .25rem 0}}
button{{font:inherit;font-weight:500;height:36px;padding:0 1.25rem;border:0;border-radius:2px;
background:#171717;color:#fff;cursor:pointer}}
.error{{color:#b00020}}</style></head><body><h1>QualityGate Shop</h1>{body}</body></html>""")


@app.get("/health")
def health():
    return {"status": "ok"}


@app.get("/", response_class=HTMLResponse)
def login_form(error: str = ""):
    err = f'<p class="error" data-testid="login-error">{escape(error)}</p>' if error else ""
    return page(f"""{err}<form method="post" action="/login" data-testid="login-form">
<label>Email <input name="email" data-testid="email"></label><br>
<label>Password <input name="password" type="password" data-testid="password"></label><br>
<button type="submit" data-testid="login-submit">Sign in</button></form>""")


@app.post("/login")
def do_login(email: str = Form(...), password: str = Form(...)):
    r = http.post(f"{AUTH_URL}/login", json={"email": email, "password": password})
    if r.status_code != 200:
        return RedirectResponse("/?error=Invalid+email+or+password", status_code=303)
    resp = RedirectResponse("/products", status_code=303)
    resp.set_cookie("token", r.json()["access_token"], httponly=True)
    return resp


@app.get("/products", response_class=HTMLResponse)
def products(request: Request):
    if not request.cookies.get("token"):
        return RedirectResponse("/", status_code=303)
    items = http.get(f"{CATALOG_URL}/products").json()
    cards = "".join(
        f"""<div class="card" data-testid="product-{p['id']}"><b>{escape(p['name'])}</b>
<span data-testid="price">${p['price']:.2f}</span> · stock {p['stock']}
<form method="post" action="/buy/{p['id']}">
<input type="hidden" name="idempotency_key" value="{uuid.uuid4()}" autocomplete="off">
<input name="card_number" value="4242424242424242"
data-testid="card-{p['id']}"><button data-testid="buy-{p['id']}">Buy</button></form></div>"""
        for p in items)
    # One key per form shown. A cached copy would reuse the key of an order already placed.
    response = page(cards)
    response.headers["Cache-Control"] = "no-store"
    return response


def _place_order(token: str, order: dict, key: str) -> httpx.Response | None:
    """Send the order until it gets an answer; None means it may have been placed.

    A double click makes two requests and the browser shows only the second one's page, so that
    one has to wait for the first to finish rather than report a conflict.
    """
    maybe_placed = False
    deadline = time.monotonic() + ORDER_WAIT_S
    while True:
        try:
            r = http.post(f"{ORDERS_URL}/orders", json=order, headers={
                "Authorization": f"Bearer {token}", "Idempotency-Key": key})
            if not (r.status_code == 409 and "Retry-After" in r.headers):
                return r
            maybe_placed = True
        except (httpx.ConnectError, httpx.ConnectTimeout):
            if not maybe_placed:
                raise
        except httpx.TransportError:
            maybe_placed = True
        if time.monotonic() >= deadline:
            return None
        time.sleep(ORDER_POLL_S)


def _order_number(order: dict) -> str:
    return (f"""<p>Order <code data-testid="order-id">{escape(order['order_id'])}</code> · total
<span data-testid="order-total">${order['total']:.2f}</span></p>""")


@app.post("/buy/{product_id}", response_class=HTMLResponse)
def buy(product_id: int, request: Request, idempotency_key: Annotated[uuid.UUID, Form()],
        card_number: str = Form(...)):
    token = request.cookies.get("token", "")
    try:
        r = _place_order(token, {"product_id": product_id, "quantity": 1,
                                 "card_number": card_number}, str(idempotency_key))
    except (httpx.ConnectError, httpx.ConnectTimeout):  # never sent, so trying again is safe
        return HTMLResponse(page('<p class="error" data-testid="order-error">Order failed: '
                                 'service unavailable, please retry</p>').body, status_code=503)
    if r is None or r.status_code == 202:
        # Without an answer there is no order number to show yet.
        number = "" if r is None else _order_number(r.json())
        return page('<p data-testid="order-pending">Order received. We are confirming your payment; '
                    f'do not pay again.</p>{number}<a href="/products">Continue shopping</a>')
    if r.status_code != 201:
        # The storefront's own requests are valid, so a 422 means the form's key was already used.
        reason = ("this form was already used for another order, please start again"
                  if r.status_code == 422 else str(r.json().get("detail")))
        return page(f'<p class="error" data-testid="order-error">Order failed: '
                    f'{escape(reason)}</p><a href="/products">Back</a>')
    o = r.json()
    return page(f"""<p data-testid="order-confirmation">Order confirmed</p>
{_order_number(o)}<a href="/products">Continue shopping</a>""")
