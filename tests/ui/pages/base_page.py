from playwright.sync_api import Page

from tests.config import URLS


class BasePage:
    path = "/"

    def __init__(self, page: Page):
        self.page = page

    def open(self):
        self.page.goto(f"{URLS['web']}{self.path}")
        return self

    def by_testid(self, testid: str):
        return self.page.get_by_test_id(testid)
