// k6 load test for the order flow. Run: k6 run tests/perf/orders_load.js
import http from "k6/http";
import { check, sleep } from "k6";

const AUTH = __ENV.AUTH_URL || "http://localhost:8001";
const ORDERS = __ENV.ORDERS_URL || "http://localhost:8003";
const CATALOG = __ENV.CATALOG_URL || "http://localhost:8002";

export const options = {
  scenarios: {
    ramp: {
      executor: "ramping-vus",
      stages: [
        { duration: "20s", target: 20 },
        { duration: "40s", target: 20 },
        { duration: "10s", target: 0 },
      ],
    },
  },
  // Quality gate: CI fails if these SLOs are breached.
  thresholds: {
    http_req_failed: ["rate<0.01"],
    "http_req_duration{name:create_order}": ["p(95)<500"],
    checks: ["rate>0.99"],
  },
};

export function setup() {
  // Start from seed stock so repeated runs measure latency, not leftover inventory.
  http.post(`${CATALOG}/_test/reset`);
  const res = http.post(`${AUTH}/login`,
    JSON.stringify({ email: "demo@qualitygate.dev", password: "Passw0rd!" }),
    { headers: { "Content-Type": "application/json" } });
  return { token: res.json("access_token") };
}

export default function ({ token }) {
  const res = http.post(`${ORDERS}/orders`,
    JSON.stringify({ product_id: 1, quantity: 1, card_number: "4242424242424242" }),
    { headers: { "Content-Type": "application/json", Authorization: `Bearer ${token}`,
                 "Idempotency-Key": `${Date.now()}-${__VU}-${__ITER}` },
      tags: { name: "create_order" } });
  check(res, {
    "status is 201": (r) => r.status === 201,
    "order is paid": (r) => r.json("status") === "paid",
  });
  sleep(0.5);
}
