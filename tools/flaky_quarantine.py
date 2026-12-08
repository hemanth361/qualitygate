"""Detect flaky tests from recent run history and (un)quarantine them.

A test is flaky if, across the last N runs, it both passed and failed, or passed only after a
rerun. Quarantined tests still run (as non-strict xfail) so they can earn their way back out:
a quarantined test that passes cleanly for N consecutive runs is released.

Usage: python tools/flaky_quarantine.py [--history results/history] [--window 10] [--min-flips 2]
"""
import argparse
import json
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def load_runs(history: Path, window: int) -> list[dict[str, str]]:
    files = sorted(history.glob("run-*.json"), key=lambda p: p.stat().st_mtime)[-window:]
    return [json.loads(f.read_text()) for f in files]


def analyse(runs: list[dict[str, str]], min_flips: int) -> tuple[set[str], set[str]]:
    timeline: dict[str, list[str]] = defaultdict(list)
    for run in runs:
        for nodeid, outcome in run.items():
            timeline[nodeid].append(outcome)

    flaky, stable = set(), set()
    for nodeid, outcomes in timeline.items():
        unstable = sum(o in ("failed", "flaky") for o in outcomes)
        has_pass = any(o in ("passed", "flaky") for o in outcomes)
        if has_pass and unstable >= min_flips:
            flaky.add(nodeid)
        elif outcomes and all(o == "passed" for o in outcomes):
            stable.add(nodeid)
    return flaky, stable


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--history", default=str(ROOT / "results" / "history"))
    ap.add_argument("--window", type=int, default=10)
    ap.add_argument("--min-flips", type=int, default=2)
    ap.add_argument("--out", default=str(ROOT / "quarantine.json"))
    args = ap.parse_args()

    runs = load_runs(Path(args.history), args.window)
    out = Path(args.out)
    current = set(json.loads(out.read_text())["tests"]) if out.exists() else set()
    if not runs:
        print("no run history found; quarantine unchanged")
        return

    flaky, stable = analyse(runs, args.min_flips)
    released = current & stable
    updated = sorted((current | flaky) - released)
    out.write_text(json.dumps({"tests": updated}, indent=2) + "\n")

    print(f"analysed {len(runs)} runs")
    print(f"newly quarantined: {sorted(flaky - current) or 'none'}")
    print(f"released: {sorted(released) or 'none'}")
    print(f"total quarantined: {len(updated)}")


if __name__ == "__main__":
    main()
