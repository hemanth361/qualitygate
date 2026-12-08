import pytest

from tests.config import DEMO_USER

pytestmark = pytest.mark.api


@pytest.mark.smoke
def test_login_returns_bearer_token(auth_api):
    r = auth_api.post("/login", json=DEMO_USER)
    assert r.status_code == 200
    body = r.json()
    assert body["token_type"] == "bearer"
    assert len(body["access_token"]) == 32


@pytest.mark.parametrize("email,password", [
    ("demo@qualitygate.dev", "wrong"),
    ("nobody@qualitygate.dev", "Passw0rd!"),
    ("", ""),
])
def test_login_rejects_bad_credentials(auth_api, email, password):
    r = auth_api.post("/login", json={"email": email, "password": password})
    assert r.status_code == 401


def test_validate_accepts_issued_token(auth_api, token):
    r = auth_api.get("/validate", headers={"Authorization": f"Bearer {token}"})
    assert r.status_code == 200
    assert r.json()["email"] == DEMO_USER["email"]


@pytest.mark.parametrize("header", ["", "Bearer", "Bearer not-a-real-token"])
def test_validate_rejects_invalid_token(auth_api, header):
    assert auth_api.get("/validate", headers={"Authorization": header}).status_code == 401
