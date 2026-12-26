# seatmeter

A subscription entitlements + usage-metering service: plans with features,
quotas and seat limits; subscription lifecycle; seat allocation; feature
entitlement checks with reasons; idempotent usage events; quota/overage
calculation; plan-change proration; and invoice preview. Python 3.12,
FastAPI, PostgreSQL. Money is integer cents everywhere; `period_end` is
exclusive.

This is deliberately not another chatbot, PR-review bot, MCP/API wrapper, or
eval harness — it is the billing-adjacent domain logic (entitlements,
metering, proration) that sits behind a subscription product.

## Run

```bash
docker compose up --build          # API on :8000, Postgres alongside
# or locally, with Postgres running:
pip install -r requirements.txt
SEATMETER_DSN="host=localhost dbname=seatmeter user=seatmeter password=seatmeter" \
  uvicorn seatmeter.api:app --port 8000
python scripts/demo_seed.py        # seed a plan/account/subscription + usage
```

Writes require header `X-Admin-Key` (env `SEATMETER_ADMIN_KEY`, default
`dev-admin-key`); reads are open. Schema is created by `seatmeter.db.init_schema`
(docker-compose runs it via the app entrypoint below — for local runs call it
once from Python).

## API sketch

| Route | Notes |
|---|---|
| `POST /plans` | price_cents, billing_period_days, seat_limit, features[], quotas{metric:limit}, overage_cents_per_unit |
| `POST /accounts`, `POST /subscriptions` | one subscription per account; initial status trial/active; period computed from plan |
| `PATCH /subscriptions/{id}/status` | validated transitions trial→active/past_due/canceled, active→past_due/canceled, past_due→active/canceled; canceled terminal; past_due sets grace_until |
| `POST /subscriptions/{id}/change-plan` | daily proration: credit/charge/net in integer cents; blocked (409) if allocated seats exceed new plan limit |
| `POST/DELETE/GET /subscriptions/{id}/seats` | allocation serialized per subscription (advisory lock); limit enforced with 409 |
| `GET /accounts/{id}/entitlements/{feature}?at=YYYY-MM-DD` | `{entitled, reason}` — allowed, feature_not_in_plan, subscription_canceled, trial_expired, period_expired, past_due_within_grace, past_due_grace_expired |
| `POST /subscriptions/{id}/usage` | idempotent by `event_id`: replay returns `duplicate:true` and never double-counts; same id with different payload is 409; unknown metric 422 |
| `GET /subscriptions/{id}/usage` | per-metric consumed/limit/remaining/overage_units/overage_cents for the current period |
| `GET /subscriptions/{id}/invoice-preview` | line items: base plan price (waived on trial) + per-metric overage |
| `GET /audit-log` | append-only (DB trigger rejects UPDATE/DELETE) |

Error semantics: 401 missing/wrong admin key, 404 unknown entity,
409 duplicate/state/limit conflict, 422 invalid input.

## Tests

34 integration tests against **real PostgreSQL** (no DB mocks). By default
the suite boots a throwaway server via `pgserver` in `/tmp`; set
`SEATMETER_TEST_DSN` to use your own.

```bash
pip install -r requirements-dev.txt
pytest -q
```

## Honest limits

- **Not a payment processor.** No card charging, no Stripe (or any gateway)
  integration, no dunning emails, no tax/VAT calculation, no refunds.
  Invoice preview is arithmetic, not an issued invoice.
- **Proration is simplified daily math** (floor to integer cents): no
  coupons, taxes, seat-count pricing, or mid-period add-on changes.
- **Single shared admin key** for all writes; no per-account auth, roles,
  or API keys per tenant. Reads are unauthenticated — do not expose as-is.
- One subscription per account; no plan versioning (editing a plan is not
  supported — create a new plan id), no scheduled period rollover/renewal
  job, no usage aggregation beyond the current period window.
- Usage events are accepted for trial/active/past_due subscriptions and
  counted by `occurred_at` within the current period; late events for a
  closed period are stored but not counted in the current summary.
