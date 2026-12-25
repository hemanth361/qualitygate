"""Webhook sender: retries until acknowledged. Runs the payments module in-process against a
local receiver, because the real receiver can't be told to fail."""
import hashlib
import hmac
import importlib.util
import json
import sys
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from types import SimpleNamespace

import pytest

pytestmark = pytest.mark.payments

APP = Path(__file__).resolve().parents[2] / "services" / "payments" / "app.py"
SECRET = "whsec_delivery_test"


@pytest.fixture
def receiver():
    """An HTTP server that answers with the scripted status codes and keeps what it was sent."""
    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            body = self.rfile.read(int(self.headers["Content-Length"]))
            server.received.append((self.headers["Payment-Signature"], body))
            self.send_response(server.script.pop(0))
            self.send_header("Content-Length", "0")
            self.end_headers()

        def log_message(self, *args):
            pass

    server = HTTPServer(("127.0.0.1", 0), Handler)
    server.received, server.script = [], []
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield server
    server.shutdown()
    server.server_close()


@pytest.fixture
def payments(receiver, monkeypatch):
    spec = importlib.util.spec_from_file_location("payments_under_test", APP)
    module = importlib.util.module_from_spec(spec)
    monkeypatch.setitem(sys.modules, spec.name, module)
    spec.loader.exec_module(module)
    module.WEBHOOK_URL = f"http://127.0.0.1:{receiver.server_port}/hook"
    module.WEBHOOK_SECRET = SECRET
    module.WEBHOOK_BACKOFF_S = 0.01
    return module


def test_retries_the_same_event_until_acknowledged(payments, receiver, monkeypatch):
    receiver.script = [500, 503, 200, 200]
    clock = iter([1000, 1001, 1002])
    monkeypatch.setattr(payments, "time",
                        SimpleNamespace(time=lambda: next(clock), sleep=lambda _: None))
    assert payments.deliver({"id": "evt_1", "type": "charge.succeeded"}) is True

    assert [json.loads(body)["id"] for _, body in receiver.received] == ["evt_1"] * 3
    for (header, body), t in zip(receiver.received, (1000, 1001, 1002), strict=True):
        mac = hmac.new(SECRET.encode(), b"%d." % t + body, hashlib.sha256).hexdigest()
        assert header == f"t={t},v1={mac}", "each attempt must be signed with its own time"


def test_gives_up_after_the_last_attempt(payments, receiver):
    receiver.script = [500] * 10
    assert payments.deliver({"id": "evt_1"}) is False
    assert len(receiver.received) == payments.WEBHOOK_ATTEMPTS


def test_unreachable_receiver_does_not_raise(payments, monkeypatch):
    monkeypatch.setattr(payments, "WEBHOOK_URL", "http://127.0.0.1:1/hook")
    monkeypatch.setattr(payments, "WEBHOOK_ATTEMPTS", 1)
    assert payments.deliver({"id": "evt_1"}) is False
