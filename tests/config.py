"""Environment config, test data and the shared API client."""
import os

import requests

URLS = {
    "auth": os.getenv("AUTH_URL", "http://127.0.0.1:8001"),
    "catalog": os.getenv("CATALOG_URL", "http://127.0.0.1:8002"),
    "orders": os.getenv("ORDERS_URL", "http://127.0.0.1:8003"),
    "payments": os.getenv("PAYMENTS_URL", "http://127.0.0.1:8004"),
    "web": os.getenv("WEB_URL", "http://127.0.0.1:8080"),
}
DEMO_USER = {"email": "demo@qualitygate.dev", "password": "Passw0rd!"}
GOOD_CARD = "4242424242424242"
DECLINED_CARD = "4000000000000002"
WEBHOOK_SECRET = os.getenv("WEBHOOK_SECRET", "whsec_sandbox_only")


class ApiClient:
    """Thin wrapper over requests.Session with a base URL and default timeout."""

    def __init__(self, base_url: str, token: str | None = None):
        self.base_url = base_url.rstrip("/")
        self.session = requests.Session()
        if token:
            self.session.headers["Authorization"] = f"Bearer {token}"

    def request(self, method: str, path: str, **kwargs) -> requests.Response:
        kwargs.setdefault("timeout", 10)
        return self.session.request(method, f"{self.base_url}{path}", **kwargs)

    def get(self, path, **kw):
        return self.request("GET", path, **kw)

    def post(self, path, **kw):
        return self.request("POST", path, **kw)
