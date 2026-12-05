# QualityGate

![CI](https://github.com/hemanth361/qualitygate/actions/workflows/ci.yml/badge.svg)
[![Allure Report](https://img.shields.io/badge/report-Allure-orange)](https://hemanth361.github.io/qualitygate/)

**A production-style test platform for a microservices system: UI, API, contract and performance testing, wired into CI as release quality gates.**

QualityGate tests a small e-commerce system built from four FastAPI services plus a web storefront. It shows how I structure test automation for distributed systems: test pyramid layering, isolated and parallel-safe tests, consumer-driven contracts between services, SLO-based load gates, and automatic quarantine of flaky tests.

---

## Architecture

```mermaid
flowchart LR
    U[Browser / Playwright] --> W[web :8080]
    W --> A[auth :8001]
    W --> C[catalog :8002]
    W --> O[orders :8003]
    O --> A
    O --> C
    O --> P[payments :8004]
```

| Service  | Responsibility                               |
|----------|----------------------------------------------|
| auth     | Login and bearer token validation            |
| catalog  | Products, stock and reservations             |
| payments | Charge processing (deterministic decline card) |
| orders   | Orchestrates auth → catalog → payments       |
| web      | Server-rendered storefront for UI tests      |

## Test strategy

| Layer        | Tooling                                   | What it proves                                            | Where |
|--------------|-------------------------------------------|-----------------------------------------------------------|-------|
| API          | Pytest, Requests, JSON Schema, pytest-xdist | Each service's behaviour, error paths, response contracts | `tests/api` |
| Contract     | Pact (consumer-driven)                    | `orders` and `catalog` can deploy independently without breaking each other | `tests/contract` |
| UI / E2E     | Playwright, Page Object Model             | Critical user journeys on Chromium, Firefox and WebKit    | `tests/ui` |
| Performance  | k6                                        | Order flow holds p95 < 500 ms and < 1% errors under load  | `tests/perf` |

Most coverage sits at the API layer, where tests are fastest and most stable. UI tests cover only critical journeys.

## Engineering highlights

- **Parallel and isolated.** API tests run on 4 xdist workers. Stock-dependent tests share one `xdist_group` and reset state through a test-only hook, so parallel runs never collide.
- **Cross-browser sharding.** CI fans UI tests out over a 3 browser × 2 shard matrix with Playwright traces and screenshots kept on failure.
- **Consumer-driven contracts.** The orders service publishes its expectations of catalog as a Pact. The real catalog is then verified against it, catching breaking API changes before integration.
- **SLO quality gate.** k6 thresholds fail the pipeline if p95 latency or error rate regresses.
- **Flaky test quarantine.** A pytest hook records every test's outcome per run (including pass-after-retry). `tools/flaky_quarantine.py` analyses the last 30 runs, quarantines tests that flip, and automatically releases them once they pass consistently. Quarantined tests still run, so they can't hide real regressions forever.
- **Living report.** Allure results from every job merge into one report published to GitHub Pages on each push to `main`.

## Run it locally

Requires Docker, Python 3.12+ and (optionally) k6.

```bash
make install     # Python deps + Playwright browsers
make up          # build and start all 5 services (waits for health checks)
make api         # API tests in parallel
make contract    # Pact consumer, then provider verification
make ui          # UI tests on all 3 browsers
make perf        # k6 load test with SLO thresholds
make report      # open the Allure report
make down
```

Run only the critical path: `pytest -m smoke`.

## Project layout

```
services/            FastAPI microservices + shared Dockerfile
tests/
  config.py          URLs, test data, ApiClient
  conftest.py        fixtures, run-history recorder, quarantine hook
  api/               API tests + JSON schemas
  contract/          Pact consumer + provider verification
  ui/pages/          Page Objects
  ui/                Playwright journeys
  perf/              k6 scripts
tools/
  flaky_quarantine.py
.github/workflows/ci.yml
```

## CI pipeline

```mermaid
flowchart LR
    A[API + contract] --> P[k6 performance]
    A --> R[Allure report + quarantine]
    U[UI matrix: 3 browsers x 2 shards] --> R
    R --> G[GitHub Pages]
```

## Roadmap

- Pact Broker with `can-i-deploy` checks
- Ephemeral Kubernetes environments per pull request (kind + Helm)
- Visual regression snapshots for the storefront
