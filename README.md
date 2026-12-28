# QualityGate

![CI](https://github.com/hemanth361/qualitygate/actions/workflows/ci.yml/badge.svg)
[![Allure Report](https://img.shields.io/badge/report-Allure-orange)](https://hemanth361.github.io/qualitygate/)

**A production-style test platform for a microservices system: UI, API, contract and performance testing, wired into CI as release quality gates.**

QualityGate tests a small e-commerce system built from four FastAPI services plus a web storefront. It shows how I structure test automation for distributed systems: test pyramid layering, isolated and parallel-safe tests, consumer-driven contracts between services, SLO-based load gates, and automatic quarantine of flaky tests.

![Four purchases in the storefront, each next to the order status, charges and stock measured during the recording](docs/demo.gif)

*A normal purchase, a declined card, a double click, and a payment whose answer is lost. `tools/record_demo.py` checks every figure while recording and fails if one is wrong; CI re-records it on every push.*

---

## Architecture

```mermaid
flowchart LR
    U[Browser / Playwright] --> W[web :8080]
    W --> A[auth :8001]
    W --> C[catalog :8002]
    W -->|Idempotency-Key| O[orders :8003]
    O --> A
    O --> C
    O -->|Idempotency-Key| P[payments :8004]
    P -.->|signed webhook| O
    O -.->|reconcile: cancel key or get the charge| P
```

| Service  | Responsibility                               |
|----------|----------------------------------------------|
| auth     | Login and bearer token validation            |
| catalog  | Products, stock and reservations             |
| payments | Sandbox charge processor: idempotency keys, signed webhooks, a test card per failure |
| orders   | Orchestrates auth → catalog → payments; settles unconfirmed payments from webhooks, or by asking the provider |
| web      | Server-rendered storefront for UI tests      |

## Test strategy

| Layer        | Tooling                                   | What it proves                                            | Where |
|--------------|-------------------------------------------|-----------------------------------------------------------|-------|
| API          | Pytest, Requests, JSON Schema, pytest-xdist | Each service's behaviour, error paths, response contracts | `tests/api` |
| Payments     | Pytest, sandbox test cards, HMAC-signed events | No double charges, no forged events, and stock and money agree after every failure | `tests/payments` |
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

## Payment sandbox

No card network is involved. As in a real provider's test mode, the card number picks the scenario, so each failure can be reproduced on demand. Decline cards use Stripe's published test numbers; the infrastructure failures use numbers defined in `tests/payments/cards.py`.

| What goes wrong | What must happen |
|---|---|
| Card declined | 402, reserved stock returned |
| Provider down | One retry, then 503, stock returned, nothing charged |
| Card charged, response lost | Retry with the same `Idempotency-Key` gets the first result: one charge, order paid |
| Every response lost | 202 `pending`, stock stays reserved, the webhook settles it as paid or failed |
| Every response *and* the webhook lost | After 60 s the reconciler asks the provider and settles the order from its record |
| Request lost before any charge | The reconciler cancels the payment key, then returns the stock |
| 10 identical requests at once | One charge; the other nine get 409 |
| Same key, different amount or card | 422, original charge untouched |
| Forged, altered, stale or replayed webhook | Rejected or acknowledged as a duplicate; the order does not change |
| Webhook amount differs from the order | Acknowledged but ignored |
| Buy button double-clicked | One order; the second request waits for the first and shows its result |
| Order repeated with the same `Idempotency-Key` | The first order, with its current payment status |
| Order fails before anything is bought (sold out, provider down) | The key stays usable, so trying again works |

**Why a repeated order gets the current status.** Payment APIs usually replay the stored response. Here the first answer can be 202 `pending`, and repeating that forever would hide that the webhook has since settled the payment. So the key remembers the order, not the response.

**Why the reconciler cancels instead of looking.** If the provider shows no charge, that isn't proof there won't be one: a delayed request may still arrive. Returning the stock then, and taking the money a moment later, is the worst outcome. `POST /charges/cancel` reads and closes the idempotency key in one step, so the answer is either the charge that was made or a guarantee that none can follow. If a charge is still running it answers 409 and the order waits for the next pass.

These tests run without retries in CI: a double charge that shows up one run in three is a bug, not flakiness.

### Results (2026-12-25)

| Check | Result |
|---|---|
| Payment tests in CI, against the Docker stack | 40 passed in 13 s on 4 workers ([run](https://github.com/hemanth361/qualitygate/actions/runs/51808844467)) |
| Same tests on a Windows laptop, services as local processes | 40 passed in 15 s, three runs in a row |
| Order flow under k6 load in the same CI run, now sending a webhook per charge | p95 21.7 ms, 0 of 2,172 requests failed (20.2 ms in the last run before this change; one run each, on shared runners) |
| Deliberately broken versions of the services | 16 of 16 caught (new key per attempt, timeout treated as "not charged", signature ignoring the timestamp, no de-dupe, ...) |

Reconciliation, added 2026-12-27 (Windows laptop, services as local processes):

| Check | Result |
|---|---|
| Payment tests, now 54 | 54 passed in 30 s on 4 workers |
| API, contract and Chromium UI tests | 21, 4 and 6 passed |
| Deliberately broken versions of the reconciler and the cancel endpoint | 13 of 13 caught (cancel that only looks, provider outage read as "not charged", no grace period, stock returned twice, ...) |

Order idempotency, added 2026-12-27 (same laptop):

| Check | Result |
|---|---|
| Payment tests, now 78 | 78 passed, together with the 21 API tests, in 30 s on 4 workers |
| Chromium UI tests, now 8 | 8 passed, including a real double click that submits the form twice |
| Deliberately broken versions of the orders service and the storefront | 21 of 21 caught (key shared between customers, key burned by an outage, conflict shown to the customer, new key per attempt, ...) |

Defects in the earlier services that this work fixed:

- A declined payment kept its stock reserved forever.
- An invalid order request got its card number echoed back in FastAPI's default 422 body.
- Stock was checked and decremented in two unguarded steps, so parallel orders could oversell. Found by reading the code; no test reproduces it.
- A double-clicked Buy button placed and charged two orders.
- The storefront put the `?error=` text from the URL into the login page unescaped, so a crafted link could run a script there (reflected XSS). Product names, order errors and order numbers were unescaped too. All are now escaped, with a test for each.
- When the orders service was slow, the storefront said "please retry", although the order might already have been placed.

### Limits

- State is in memory, so keys, orders and seen events are lost on restart, and keys never expire.
- The reconciler covers orders that are still pending in memory. If returning stock to the catalog fails, it is logged but not retried.
- A captured amount that differs from the order is logged on every pass and left for a person; nothing refunds it.
- The key on `POST /orders` is optional, so an API client that doesn't send one can still place duplicates.
- If the catalog reserves stock but its answer is lost, the order fails and that stock stays reserved.
- This tests the integration pattern against a simulator, not Stripe's or Razorpay's own sandbox.

## Run it locally

Requires Docker, Python 3.12+ and (optionally) k6.

```bash
make install     # Python deps + Playwright browsers
make up          # build and start all 5 services (waits for health checks)
make api         # API tests in parallel
make payments    # idempotency, webhooks, failure paths
make contract    # Pact consumer, then provider verification
make ui          # UI tests on all 3 browsers
make demo        # re-record docs/demo.gif (resets stock)
make lint        # ruff
make perf        # k6 load test with SLO thresholds
make report      # open the Allure report
make down
```

Run only the critical path: `pytest -m smoke`.

Without Docker: `python tools/local_stack.py pytest tests/payments -n 4 --dist loadgroup` starts the five services, runs the command and stops them. Set `STACK_PORT_OFFSET=100` to run a second stack next to the first.

## Project layout

```
services/            FastAPI microservices + shared Dockerfile
tests/
  config.py          URLs, test data, ApiClient
  conftest.py        fixtures, run-history recorder, quarantine hook
  api/               API tests + JSON schemas
  payments/          idempotency, webhooks, failure paths
  contract/          Pact consumer + provider verification
  ui/pages/          Page Objects
  ui/                Playwright journeys
  perf/              k6 scripts
tools/
  flaky_quarantine.py
  local_stack.py     run the services without Docker
  record_demo.py     record and check docs/demo.gif
.github/workflows/ci.yml
```

## CI pipeline

```mermaid
flowchart LR
    A[API + payments + contract] --> P[k6 performance]
    A --> R[Allure report + quarantine]
    U[UI matrix: 3 browsers x 2 shards] --> R
    R --> G[GitHub Pages]
```

## Roadmap

- Pact Broker with `can-i-deploy` checks
- Visual regression snapshots for the storefront
