import json
from functools import cache
from pathlib import Path

from jsonschema import Draft202012Validator

SCHEMA_DIR = Path(__file__).parent / "schemas"


@cache
def _validator(name: str) -> Draft202012Validator:
    return Draft202012Validator(json.loads((SCHEMA_DIR / f"{name}.json").read_text()))


def assert_schema(payload, name: str):
    errors = sorted(_validator(name).iter_errors(payload), key=lambda e: e.path)
    assert not errors, f"{name} schema violations: " + "; ".join(
        f"{list(e.path)}: {e.message}" for e in errors)
