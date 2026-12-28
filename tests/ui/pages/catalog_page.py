from tests.ui.pages.base_page import BasePage


class CatalogPage(BasePage):
    path = "/products"

    def product(self, product_id: int):
        return self.by_testid(f"product-{product_id}")

    def buy(self, product_id: int, card_number: str | None = None,
            clicks: int = 1) -> "OrderResultPage":
        if card_number:
            self.by_testid(f"card-{product_id}").fill(card_number)
        # Held down for 100 ms like a real click; browsers merge instant ones into a single submit.
        self.by_testid(f"buy-{product_id}").click(click_count=clicks,
                                                  delay=100 if clicks > 1 else 0)
        return OrderResultPage(self.page)


class OrderResultPage(BasePage):
    @property
    def confirmation(self):
        return self.by_testid("order-confirmation")

    @property
    def pending(self):
        return self.by_testid("order-pending")

    @property
    def order_id(self):
        return self.by_testid("order-id")

    @property
    def total(self):
        return self.by_testid("order-total")

    @property
    def error(self):
        return self.by_testid("order-error")
