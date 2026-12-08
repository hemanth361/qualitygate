"""Shared fixtures: service URLs, typed API clients, auth, test isolation, flaky quarantine."""
import json
import os
from datetime import datetime, timezone
from pathlib import Path

import pytest
import requests

from tests.config import DEMO_USER, URLS, ApiClient

QUARANTINE_FILE = Path(__file__).resolve().parent.parent / "quarantine.json"


@pytest.fixture(scope="session")
def urls():
    return URLS


@pytest.fixture(scope="session")
def token():
    r = requests.post(f"{URLS['auth']}/login", json=DEMO_USER, timeout=10)
    r.raise_for_status()
    return r.json()["access_token"]


@pytest.fixture
def auth_api():
    return ApiClient(URLS["auth"])


@pytest.fixture
def catalog_api():
    return ApiClient(URLS["catalog"])


@pytest.fixture
def payments_api():
    return ApiClient(URLS["payments"])


@pytest.fixture
def orders_api(token):
    return ApiClient(URLS["orders"], token=token)


@pytest.fixture
def reset_stock():
    """Restore seed stock before a test that depends on exact inventory."""
    requests.post(f"{URLS['catalog']}/_test/reset", timeout=10).raise_for_status()


# ---- run-history recorder: feeds tools/flaky_quarantine.py --------------------------------
RESULTS_DIR = Path(__file__).resolve().parent.parent / "results" / "history"
_outcomes: dict[str, str] = {}


def pytest_runtest_logreport(report):
    if report.when != "call" and not (report.when == "setup" and report.failed):
        return
    if report.outcome == "rerun":  # emitted by pytest-rerunfailures before a retry
        _outcomes[report.nodeid] = "rerun"
    elif report.passed:
        _outcomes[report.nodeid] = "flaky" if _outcomes.get(report.nodeid) == "rerun" else "passed"
    elif report.failed or (report.skipped and hasattr(report, "wasxfail")):
        _outcomes[report.nodeid] = "failed"  # an xfail-ed quarantined test still counts as failing


def pytest_sessionfinish(session):
    if hasattr(session.config, "workerinput") or not _outcomes:  # xdist worker: controller writes
        return
    RESULTS_DIR.mkdir(parents=True, exist_ok=True)
    run_id = os.getenv("GITHUB_RUN_ID", datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S"))
    suffix = os.getenv("RUN_LABEL", "local")
    (RESULTS_DIR / f"run-{run_id}-{suffix}.json").write_text(json.dumps(_outcomes, indent=2))


def pytest_collection_modifyitems(config, items):
    """Auto-quarantine: tests listed in quarantine.json still run but cannot fail the build."""
    if not QUARANTINE_FILE.exists():
        return
    quarantined = set(json.loads(QUARANTINE_FILE.read_text()).get("tests", []))
    for item in items:
        if item.nodeid in quarantined:
            item.add_marker(pytest.mark.quarantined)
            item.add_marker(pytest.mark.xfail(reason="quarantined: flaky (see quarantine.json)",
                                              strict=False))
