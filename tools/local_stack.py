"""Run a command against all five services without Docker.

Usage: python tools/local_stack.py pytest tests/payments -n 4 --dist loadgroup
Set STACK_PORT_OFFSET=100 to run a second, separate stack at the same time.
"""
import os
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
OFFSET = int(os.getenv("STACK_PORT_OFFSET", "0"))
PORTS = {name: port + OFFSET for name, port in
         {"auth": 8001, "catalog": 8002, "payments": 8004, "orders": 8003, "web": 8080}.items()}
ENV = {
    "TEST_MODE": "1",
    "SEED_STOCK": "100000",
    **{f"{name.upper()}_URL": f"http://127.0.0.1:{port}" for name, port in PORTS.items()},
    "WEBHOOK_URL": f"http://127.0.0.1:{PORTS['orders']}/webhooks/payments",
    "WEBHOOK_SECRET": "whsec_sandbox_only",
}


def healthy(port: int) -> bool:
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/health", timeout=1) as r:
            return r.status == 200
    except OSError:
        return False


def main(command: list[str]) -> int:
    if not command:
        sys.exit(__doc__)
    if taken := [p for p in PORTS.values() if healthy(p)]:
        sys.exit(f"ports already serving: {taken}; stop that stack first")
    if command[0] == "pytest":
        command = [sys.executable, "-m", *command]
    elif command[0] == "python":  # this interpreter, not whichever one is first on PATH
        command = [sys.executable, *command[1:]]

    with tempfile.TemporaryFile() as log:
        procs = [subprocess.Popen(
            [sys.executable, "-m", "uvicorn", "app:app", "--port", str(port), "--no-access-log",
             "--app-dir", str(ROOT / "services" / name)],
            env=os.environ | ENV, stdout=log, stderr=log) for name, port in PORTS.items()]
        try:
            deadline = time.monotonic() + 30
            while not all(healthy(p) for p in PORTS.values()):
                if time.monotonic() > deadline or any(p.poll() is not None for p in procs):
                    log.seek(0)
                    sys.exit("services did not start:\n" + log.read().decode(errors="replace"))
                time.sleep(0.2)
            code = subprocess.run(command, cwd=ROOT, env=os.environ | ENV, check=False).returncode
        finally:
            for p in procs:
                p.terminate()
            for p in procs:
                p.wait()
        log.seek(0)
        if code and (output := log.read().decode(errors="replace")):
            print("---- service logs ----", output[-4000:], sep="\n")
    return code


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
