from tests.ui.pages.base_page import BasePage
from tests.ui.pages.catalog_page import CatalogPage


class LoginPage(BasePage):
    path = "/"

    def login(self, email: str, password: str) -> CatalogPage:
        self.by_testid("email").fill(email)
        self.by_testid("password").fill(password)
        self.by_testid("login-submit").click()
        return CatalogPage(self.page)

    @property
    def error(self):
        return self.by_testid("login-error")
