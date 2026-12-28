"""Record docs/demo.gif: the storefront next to what the backend really did.

Usage: python tools/local_stack.py python -m tools.record_demo [output.gif]

Every figure in the right-hand column is measured while recording, and the recording stops
with an error if one differs from what the scene claims, so the GIF can't show a stale result.
Resets the catalog's stock, so run it against a test stack only.
"""
import base64
import io
import sys
from collections import Counter
from dataclasses import dataclass, field
from html import escape
from pathlib import Path

from PIL import Image
from playwright.sync_api import Page, expect, sync_playwright

from tests.config import DECLINED_CARD, DEMO_USER, GOOD_CARD, URLS, ApiClient
from tests.payments.cards import RESPONSE_LOST, SLOW_PROCESSING
from tests.payments.helpers import poll
from tests.ui.pages.catalog_page import CatalogPage
from tests.ui.pages.login_page import LoginPage

OUTPUT = Path(__file__).resolve().parent.parent / "docs" / "demo.gif"
PRODUCT = 2  # starts with 5 in stock, so a change of one is easy to see
SHOP = {"width": 560, "height": 470}
STAGE = {"width": 960, "height": 560}
BEFORE_MS, AFTER_MS = 2200, 3800

STAGE_HTML = """<!doctype html><style>
*{box-sizing:border-box;margin:0}
body{font:15px/1.45 Inter,"Segoe UI",system-ui,sans-serif;color:#171717;background:#fff}
header{height:64px;padding:0 24px;display:flex;align-items:center;gap:14px;
border-bottom:1px solid #e5e5e5;font-size:20px;font-weight:600;letter-spacing:-.02em}
header span{font-size:13px;font-weight:500;color:#52525b;letter-spacing:0}
main{display:grid;grid-template-columns:560px 1fr;height:496px}
img{width:560px;height:470px;display:block}
aside{border-left:1px solid #e5e5e5;background:#f4f4f5;padding:24px}
h2{font-size:13px;font-weight:500;color:#52525b;margin-bottom:8px}
dl{display:grid;grid-template-columns:1fr auto}
dt,dd{padding:11px 0;border-bottom:1px solid #e5e5e5}
dd{font-weight:600;text-align:right}
</style>"""


class DemoMismatch(AssertionError):
    pass


@dataclass
class Evidence:
    """Measured facts, each checked against what the scene claims."""
    rows: list[tuple[str, str]] = field(default_factory=list)

    def add(self, label: str, got, want, shown: str | None = None) -> None:
        if got != want:
            raise DemoMismatch(f"{label}: expected {want!r}, got {got!r}")
        self.rows.append((label, str(got) if shown is None else shown))


def stage_html(number: int, total: int, title: str, rows: list[tuple[str, str]],
               shop_png: bytes) -> str:
    facts = "".join(f"<dt>{escape(k)}</dt><dd>{escape(v)}</dd>" for k, v in rows)
    image = base64.b64encode(shop_png).decode()
    return (f"{STAGE_HTML}<header>{escape(title)}<span>{number} / {total}</span></header>"
            f'<main><img src="data:image/png;base64,{image}">'
            f"<aside><h2>Measured during this recording</h2><dl>{facts}</dl></aside></main>")


def save_gif(frames: list[tuple[bytes, int]], output: Path) -> None:
    images = [Image.open(io.BytesIO(png)).convert("RGB") for png, _ in frames]
    # The most used colours, kept exact and shared by all frames; Pillow's own quantizers tint the
    # white background. Close shades are skipped because its palette lookup mixes them up.
    used = Counter()
    for image in images:
        used.update({colour: n for n, colour in image.getcolors(image.width * image.height)})
    colours = []
    for colour, _ in used.most_common():
        if all(max(abs(a - b) for a, b in zip(colour, c)) > 8 for c in colours):
            colours.append(colour)
    colours = colours[:256]
    palette = Image.new("P", (1, 1))
    palette.putpalette([channel for colour in colours for channel in colour])
    first, *rest = [i.quantize(palette=palette, dither=Image.Dither.NONE) for i in images]
    output.parent.mkdir(parents=True, exist_ok=True)
    first.save(output, save_all=True, append_images=rest, loop=0, optimize=True,
               duration=[ms for _, ms in frames])


class Recorder:
    def __init__(self, shop: Page, stage: Page, orders: ApiClient):
        self.shop, self.stage, self.orders = shop, stage, orders
        self.catalog, self.payments = ApiClient(URLS["catalog"]), ApiClient(URLS["payments"])
        self.frames: list[tuple[bytes, int]] = []

    def stock(self) -> int:
        return self.catalog.get(f"/products/{PRODUCT}").json()["stock"]

    def charges(self, order_id: str) -> list[tuple[str, float]]:
        found = self.payments.get("/charges", params={"order_id": order_id}).json()
        return [(c["status"], c["amount"]) for c in found]

    def status(self, order_id: str) -> str:
        return self.orders.get(f"/orders/{order_id}").json()["status"]

    def frame(self, scene: tuple[int, int, str], rows: list[tuple[str, str]], ms: int) -> None:
        self.stage.set_content(stage_html(*scene, rows, self.shop.screenshot()))
        self.frames.append((self.stage.screenshot(), ms))

    def start(self, scene: tuple[int, int, str], card: str) -> tuple[CatalogPage, int]:
        catalog = CatalogPage(self.shop).open()
        catalog.by_testid(f"card-{PRODUCT}").fill(card)
        before = self.stock()
        self.frame(scene, [("Stock", str(before))], BEFORE_MS)
        return catalog, before

    def paid(self, scene):
        catalog, before = self.start(scene, GOOD_CARD)
        result = catalog.buy(PRODUCT)
        expect(result.confirmation).to_be_visible()
        order_id = result.order_id.inner_text()
        seen = Evidence()
        seen.add("Order", self.status(order_id), "paid")
        seen.add("Charges", self.charges(order_id), [("captured", 199.0)], "1 × $199.00")
        seen.add("Stock", self.stock(), before - 1, f"{before} → {before - 1}")
        self.frame(scene, seen.rows, AFTER_MS)

    def declined(self, scene):
        catalog, before = self.start(scene, DECLINED_CARD)
        expect(catalog.buy(PRODUCT).error).to_contain_text("payment failed")
        seen = Evidence()
        seen.add("Stock", self.stock(), before, f"{before} → {before}")
        self.frame(scene, seen.rows, AFTER_MS)

    def double_click(self, scene):
        catalog, before = self.start(scene, SLOW_PROCESSING)
        sent = []

        def count(request):
            if "/buy/" in request.url:
                sent.append(request)

        self.shop.on("request", count)
        result = catalog.buy(PRODUCT, clicks=2)
        expect(result.confirmation).to_be_visible()
        self.shop.remove_listener("request", count)
        order_id = result.order_id.inner_text()
        seen = Evidence()
        seen.add("Buy requests sent", len(sent), 2)
        seen.add("Charges", self.charges(order_id), [("captured", 199.0)], "1 × $199.00")
        seen.add("Stock", self.stock(), before - 1, f"{before} → {before - 1}")
        self.frame(scene, seen.rows, AFTER_MS)

    def answer_lost(self, scene):
        catalog, before = self.start(scene, RESPONSE_LOST)
        result = catalog.buy(PRODUCT)
        expect(result.pending).to_contain_text("do not pay again")
        order_id = result.order_id.inner_text()
        seen = Evidence()
        seen.add("Order", self.status(order_id), "pending")
        self.frame(scene, seen.rows, AFTER_MS)
        settled = poll(lambda: self.status(order_id), "paid")
        seen.add("Order, after the webhook", settled, "paid")
        seen.add("Charges", self.charges(order_id), [("captured", 199.0)], "1 × $199.00")
        seen.add("Stock", self.stock(), before - 1, f"{before} → {before - 1}")
        self.frame(scene, seen.rows, AFTER_MS)


def record(output: Path) -> None:
    ApiClient(URLS["catalog"]).post("/_test/reset").raise_for_status()
    login = ApiClient(URLS["auth"]).post("/login", json=DEMO_USER)
    login.raise_for_status()
    with sync_playwright() as p:
        browser = p.chromium.launch(args=["--disable-lcd-text"])  # no coloured text edges
        shop, stage = browser.new_page(viewport=SHOP), browser.new_page(viewport=STAGE)
        recorder = Recorder(shop, stage,
                            ApiClient(URLS["orders"], token=login.json()["access_token"]))
        LoginPage(shop).open().login(DEMO_USER["email"], DEMO_USER["password"])
        expect(shop.get_by_test_id(f"product-{PRODUCT}")).to_be_visible()
        scenes = [
            ("Card accepted", recorder.paid),
            ("Card declined: the stock goes back", recorder.declined),
            ("Buy double-clicked: one order, one charge", recorder.double_click),
            ("Card charged, but the answer is lost", recorder.answer_lost),
        ]
        for number, (title, play) in enumerate(scenes, start=1):
            play((number, len(scenes), title))
        browser.close()
    save_gif(recorder.frames, output)
    print(f"{output}: {len(recorder.frames)} frames, {output.stat().st_size / 1024:.0f} KB")


if __name__ == "__main__":
    record(Path(sys.argv[1]) if len(sys.argv) > 1 else OUTPUT)
