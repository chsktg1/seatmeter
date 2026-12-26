"""Integration fixtures: real PostgreSQL (pgserver in /tmp by default,
or SEATMETER_TEST_DSN), tables truncated per test. No database mocks."""
import os
import tempfile

import pytest
from fastapi.testclient import TestClient

from seatmeter import config, db
from seatmeter.api import app

ADMIN = {"X-Admin-Key": "dev-admin-key"}


@pytest.fixture(scope="session", autouse=True)
def test_database():
    dsn = os.environ.get("SEATMETER_TEST_DSN")
    server = None
    if not dsn:
        import pgserver
        pgdata = tempfile.mkdtemp(prefix="seatmeter-pg-", dir="/tmp")
        server = pgserver.get_server(pgdata, cleanup_mode="delete")
        dsn = server.get_uri()
    config.DSN = dsn
    with db.connect(dsn) as conn:
        conn.execute(
            "DROP TABLE IF EXISTS audit_log, usage_events, seats,"
            " subscriptions, accounts, plans CASCADE")
        conn.commit()
    db.init_schema(dsn)
    yield dsn
    if server is not None:
        server.cleanup()


@pytest.fixture(autouse=True)
def clean_tables(test_database):
    with db.connect(test_database) as conn:
        # audit_log is append-only by trigger; TRUNCATE bypasses row
        # triggers, which is exactly why it is test-only here.
        conn.execute(
            "TRUNCATE plans, accounts, subscriptions, seats,"
            " usage_events, audit_log CASCADE")
        conn.commit()


@pytest.fixture()
def client():
    return TestClient(app)


def make_plan(client, plan_id="pro", **overrides):
    body = {"id": plan_id, "name": plan_id.title(), "price_cents": 3000,
            "billing_period_days": 30, "seat_limit": 3,
            "features": ["exports", "sso"],
            "quotas": {"api_calls": 100},
            "overage_cents_per_unit": {"api_calls": 2}, **overrides}
    r = client.post("/plans", headers=ADMIN, json=body)
    assert r.status_code == 201, r.text
    return body


def make_sub(client, account_id="acme", plan_id="pro", status="active",
             period_start="2026-01-01"):
    r = client.post("/accounts", headers=ADMIN,
                    json={"id": account_id, "name": account_id.title()})
    assert r.status_code == 201, r.text
    r = client.post("/subscriptions", headers=ADMIN, json={
        "account_id": account_id, "plan_id": plan_id, "status": status,
        "period_start": period_start})
    assert r.status_code == 201, r.text
    return r.json()
