import psycopg
import pytest

from seatmeter import db
from tests.conftest import ADMIN, make_plan, make_sub


def usage(client, sub_id, event_id, qty, metric="api_calls",
          occurred="2026-01-10T00:00:00Z"):
    return client.post(f"/subscriptions/{sub_id}/usage", headers=ADMIN, json={
        "event_id": event_id, "metric": metric, "quantity": qty,
        "occurred_at": occurred})


# ---------- plans / accounts / auth ----------
def test_create_and_read_plan(client):
    make_plan(client)
    p = client.get("/plans/pro").json()
    assert p["price_cents"] == 3000 and p["features"] == ["exports", "sso"]
    assert [x["id"] for x in client.get("/plans").json()] == ["pro"]


def test_write_without_admin_key_401(client):
    r = client.post("/plans", json={"id": "x", "name": "X",
                                    "price_cents": 1, "seat_limit": 1})
    assert r.status_code == 401
    r = client.post("/plans", headers={"X-Admin-Key": "wrong"},
                    json={"id": "x", "name": "X", "price_cents": 1,
                          "seat_limit": 1})
    assert r.status_code == 401


def test_duplicate_plan_409(client):
    make_plan(client)
    r = client.post("/plans", headers=ADMIN, json={
        "id": "pro", "name": "Again", "price_cents": 1, "seat_limit": 1})
    assert r.status_code == 409


def test_plan_validation_422(client):
    for body in (
            {"id": "a", "name": "A", "price_cents": -1, "seat_limit": 1},
            {"id": "a", "name": "A", "price_cents": 1, "seat_limit": 0},
            {"id": "a", "name": "A", "price_cents": 1, "seat_limit": 1,
             "features": ["x", "x"]},
            {"id": "a", "name": "A", "price_cents": 1, "seat_limit": 1,
             "quotas": {"api_calls": -5}}):
        assert client.post("/plans", headers=ADMIN,
                           json=body).status_code == 422, body


def test_unknown_plan_404(client):
    assert client.get("/plans/nope").status_code == 404


# ---------- subscriptions / lifecycle ----------
def test_subscription_period_computed_from_plan(client):
    make_plan(client)
    s = make_sub(client)
    assert s["period_start"] == "2026-01-01"
    assert s["period_end"] == "2026-01-31"  # exclusive, +30 days
    assert client.get("/accounts/acme/subscription").json()["id"] == s["id"]


def test_subscription_unknown_account_and_plan_404(client):
    make_plan(client)
    r = client.post("/subscriptions", headers=ADMIN, json={
        "account_id": "ghost", "plan_id": "pro",
        "period_start": "2026-01-01"})
    assert r.status_code == 404
    client.post("/accounts", headers=ADMIN, json={"id": "a1", "name": "A1"})
    r = client.post("/subscriptions", headers=ADMIN, json={
        "account_id": "a1", "plan_id": "ghost",
        "period_start": "2026-01-01"})
    assert r.status_code == 404


def test_second_subscription_for_account_409(client):
    make_plan(client)
    make_sub(client)
    r = client.post("/subscriptions", headers=ADMIN, json={
        "account_id": "acme", "plan_id": "pro",
        "period_start": "2026-02-01"})
    assert r.status_code == 409


def test_initial_status_must_be_trial_or_active(client):
    make_plan(client)
    client.post("/accounts", headers=ADMIN, json={"id": "a1", "name": "A1"})
    r = client.post("/subscriptions", headers=ADMIN, json={
        "account_id": "a1", "plan_id": "pro", "status": "canceled",
        "period_start": "2026-01-01"})
    assert r.status_code == 422


def test_lifecycle_happy_path_trial_active_pastdue_active(client):
    make_plan(client)
    s = make_sub(client, status="trial")
    for target in ("active", "past_due", "active"):
        r = client.patch(f"/subscriptions/{s['id']}/status", headers=ADMIN,
                         json={"status": target,
                               "effective_date": "2026-01-15"})
        assert r.status_code == 200, r.text
        assert r.json()["status"] == target


def test_invalid_transitions_409(client):
    make_plan(client)
    s = make_sub(client)  # active
    r = client.patch(f"/subscriptions/{s['id']}/status", headers=ADMIN,
                     json={"status": "trial"})
    assert r.status_code == 409
    r = client.patch(f"/subscriptions/{s['id']}/status", headers=ADMIN,
                     json={"status": "active"})  # same status
    assert r.status_code == 409
    client.patch(f"/subscriptions/{s['id']}/status", headers=ADMIN,
                 json={"status": "canceled",
                       "effective_date": "2026-01-20"})
    r = client.patch(f"/subscriptions/{s['id']}/status", headers=ADMIN,
                     json={"status": "active"})
    assert r.status_code == 409  # canceled is terminal


def test_past_due_sets_grace_until(client):
    make_plan(client)
    s = make_sub(client)
    r = client.patch(f"/subscriptions/{s['id']}/status", headers=ADMIN,
                     json={"status": "past_due",
                           "effective_date": "2026-01-15", "grace_days": 7})
    assert r.json()["grace_until"] == "2026-01-22"


# ---------- seats ----------
def test_seat_allocation_and_limit(client):
    make_plan(client)  # seat_limit 3
    s = make_sub(client)
    for u in ("u1", "u2", "u3"):
        r = client.post(f"/subscriptions/{s['id']}/seats", headers=ADMIN,
                        json={"user_id": u})
        assert r.status_code == 201, r.text
    r = client.post(f"/subscriptions/{s['id']}/seats", headers=ADMIN,
                    json={"user_id": "u4"})
    assert r.status_code == 409 and "seat_limit_reached" in r.text
    out = client.get(f"/subscriptions/{s['id']}/seats").json()
    assert out["seats_used"] == 3 and out["seat_limit"] == 3


def test_duplicate_seat_409_and_release_frees_slot(client):
    make_plan(client, seat_limit=1)
    s = make_sub(client)
    client.post(f"/subscriptions/{s['id']}/seats", headers=ADMIN,
                json={"user_id": "u1"})
    r = client.post(f"/subscriptions/{s['id']}/seats", headers=ADMIN,
                    json={"user_id": "u1"})
    assert r.status_code == 409
    r = client.delete(f"/subscriptions/{s['id']}/seats/u1", headers=ADMIN)
    assert r.status_code == 200 and r.json()["seats_used"] == 0
    r = client.post(f"/subscriptions/{s['id']}/seats", headers=ADMIN,
                    json={"user_id": "u2"})
    assert r.status_code == 201


def test_release_unknown_seat_404(client):
    make_plan(client)
    s = make_sub(client)
    assert client.delete(f"/subscriptions/{s['id']}/seats/ghost",
                         headers=ADMIN).status_code == 404
    assert client.get("/subscriptions/99999/seats").status_code == 404


def test_canceled_subscription_rejects_seats_and_usage(client):
    make_plan(client)
    s = make_sub(client)
    client.patch(f"/subscriptions/{s['id']}/status", headers=ADMIN,
                 json={"status": "canceled"})
    assert client.post(f"/subscriptions/{s['id']}/seats", headers=ADMIN,
                       json={"user_id": "u1"}).status_code == 409
    assert usage(client, s["id"], "e1", 1).status_code == 409


# ---------- entitlements ----------
def test_entitlement_allowed_and_feature_not_in_plan(client):
    make_plan(client)
    make_sub(client)
    r = client.get("/accounts/acme/entitlements/exports",
                   params={"at": "2026-01-10"}).json()
    assert r["entitled"] is True and r["reason"] == "allowed"
    r = client.get("/accounts/acme/entitlements/audit_export",
                   params={"at": "2026-01-10"}).json()
    assert r["entitled"] is False and r["reason"] == "feature_not_in_plan"


def test_entitlement_unknown_account_404(client):
    assert client.get("/accounts/ghost/entitlements/x").status_code == 404


def test_entitlement_canceled_and_trial_expired(client):
    make_plan(client)
    s = make_sub(client, status="trial")
    r = client.get("/accounts/acme/entitlements/exports",
                   params={"at": "2026-02-05"}).json()
    assert r["entitled"] is False and r["reason"] == "trial_expired"
    client.patch(f"/subscriptions/{s['id']}/status", headers=ADMIN,
                 json={"status": "canceled"})
    r = client.get("/accounts/acme/entitlements/exports",
                   params={"at": "2026-01-10"}).json()
    assert r["entitled"] is False and r["reason"] == "subscription_canceled"


def test_entitlement_past_due_grace_window(client):
    make_plan(client)
    s = make_sub(client)
    client.patch(f"/subscriptions/{s['id']}/status", headers=ADMIN,
                 json={"status": "past_due", "effective_date": "2026-01-15",
                       "grace_days": 7})
    r = client.get("/accounts/acme/entitlements/exports",
                   params={"at": "2026-01-20"}).json()
    assert r["entitled"] is True and r["reason"] == "past_due_within_grace"
    r = client.get("/accounts/acme/entitlements/exports",
                   params={"at": "2026-01-25"}).json()
    assert r["entitled"] is False and r["reason"] == "past_due_grace_expired"


# ---------- usage / quotas ----------
def test_usage_idempotent_by_event_id(client):
    make_plan(client)
    s = make_sub(client)
    r = usage(client, s["id"], "evt-1", 40)
    assert r.status_code == 201 and r.json()["duplicate"] is False
    r = usage(client, s["id"], "evt-1", 40)
    assert r.status_code == 201 and r.json()["duplicate"] is True
    m = client.get(f"/subscriptions/{s['id']}/usage").json()["metrics"]
    assert m["api_calls"]["consumed"] == 40  # not double-counted


def test_event_id_reuse_with_different_payload_409(client):
    make_plan(client)
    s = make_sub(client)
    usage(client, s["id"], "evt-1", 40)
    assert usage(client, s["id"], "evt-1", 41).status_code == 409


def test_usage_unknown_metric_422_and_bad_quantity_422(client):
    make_plan(client)
    s = make_sub(client)
    assert usage(client, s["id"], "e1", 1, metric="sms").status_code == 422
    assert usage(client, s["id"], "e2", 0).status_code == 422
    assert usage(client, s["id"], "e3", -3).status_code == 422


def test_quota_remaining_and_overage(client):
    make_plan(client)  # quota 100, overage 2c/unit
    s = make_sub(client)
    usage(client, s["id"], "e1", 80)
    usage(client, s["id"], "e2", 50)
    m = client.get(f"/subscriptions/{s['id']}/usage").json()["metrics"]["api_calls"]
    assert m == {"consumed": 130, "limit": 100, "remaining": 0,
                 "overage_units": 30, "overage_cents_per_unit": 2,
                 "overage_cents": 60}


def test_usage_outside_period_not_counted(client):
    make_plan(client)
    s = make_sub(client)
    usage(client, s["id"], "in", 10, occurred="2026-01-31T00:00:00Z")
    usage(client, s["id"], "before", 10, occurred="2025-12-15T00:00:00Z")
    usage(client, s["id"], "at-end", 10, occurred="2026-02-01T00:00:00Z")
    # period is [2026-01-01, 2026-01-31): Jan 31 event is outside
    usage(client, s["id"], "in2", 5, occurred="2026-01-30T00:00:00Z")
    m = client.get(f"/subscriptions/{s['id']}/usage").json()["metrics"]["api_calls"]
    assert m["consumed"] == 5


# ---------- proration / plan change ----------
def test_proration_upgrade_mid_period(client):
    make_plan(client)  # 3000c / 30 days
    make_plan(client, "team", price_cents=6000, seat_limit=10,
              features=["exports", "sso", "audit_export"])
    s = make_sub(client)
    r = client.post(f"/subscriptions/{s['id']}/change-plan", headers=ADMIN,
                    json={"new_plan_id": "team",
                          "effective_date": "2026-01-16"})
    assert r.status_code == 200, r.text
    p = r.json()["proration"]
    # 15 of 30 days remain: credit 1500, charge 3000, net +1500
    assert p == {"days_total": 30, "days_remaining": 15,
                 "credit_cents": 1500, "charge_cents": 3000,
                 "net_cents": 1500}
    assert r.json()["subscription"]["plan_id"] == "team"
    # new feature now entitled
    r = client.get("/accounts/acme/entitlements/audit_export",
                   params={"at": "2026-01-20"}).json()
    assert r["entitled"] is True


def test_proration_downgrade_negative_net_integer_math(client):
    make_plan(client, price_cents=1000)
    make_plan(client, "basic", price_cents=333, seat_limit=5)
    s = make_sub(client)
    r = client.post(f"/subscriptions/{s['id']}/change-plan", headers=ADMIN,
                    json={"new_plan_id": "basic",
                          "effective_date": "2026-01-21"})
    p = r.json()["proration"]
    # 10/30 days remain: credit 1000*10//30=333, charge 333*10//30=111
    assert p["credit_cents"] == 333 and p["charge_cents"] == 111
    assert p["net_cents"] == -222


def test_change_plan_validation(client):
    make_plan(client)
    make_plan(client, "team", price_cents=6000)
    s = make_sub(client)
    assert client.post(f"/subscriptions/{s['id']}/change-plan",
                       headers=ADMIN, json={"new_plan_id": "pro",
                                            "effective_date": "2026-01-10"}
                       ).status_code == 422
    assert client.post(f"/subscriptions/{s['id']}/change-plan",
                       headers=ADMIN, json={"new_plan_id": "team",
                                            "effective_date": "2026-03-01"}
                       ).status_code == 422
    assert client.post(f"/subscriptions/{s['id']}/change-plan",
                       headers=ADMIN, json={"new_plan_id": "ghost",
                                            "effective_date": "2026-01-10"}
                       ).status_code == 404


def test_downgrade_blocked_when_seats_exceed_new_limit(client):
    make_plan(client)  # seat_limit 3
    make_plan(client, "solo", price_cents=1000, seat_limit=1)
    s = make_sub(client)
    for u in ("u1", "u2"):
        client.post(f"/subscriptions/{s['id']}/seats", headers=ADMIN,
                    json={"user_id": u})
    r = client.post(f"/subscriptions/{s['id']}/change-plan", headers=ADMIN,
                    json={"new_plan_id": "solo",
                          "effective_date": "2026-01-10"})
    assert r.status_code == 409
    client.delete(f"/subscriptions/{s['id']}/seats/u2", headers=ADMIN)
    r = client.post(f"/subscriptions/{s['id']}/change-plan", headers=ADMIN,
                    json={"new_plan_id": "solo",
                          "effective_date": "2026-01-10"})
    assert r.status_code == 200


# ---------- invoice preview ----------
def test_invoice_preview_base_plus_overage(client):
    make_plan(client)
    s = make_sub(client)
    usage(client, s["id"], "e1", 130)
    inv = client.get(f"/subscriptions/{s['id']}/invoice-preview").json()
    assert inv["total_cents"] == 3000 + 60
    assert len(inv["line_items"]) == 2
    assert "overage" in inv["line_items"][1]["description"]


def test_invoice_preview_trial_base_waived(client):
    make_plan(client)
    s = make_sub(client, status="trial")
    inv = client.get(f"/subscriptions/{s['id']}/invoice-preview").json()
    assert inv["total_cents"] == 0
    assert "trial" in inv["line_items"][0]["description"]


# ---------- audit log ----------
def test_audit_log_records_writes(client):
    make_plan(client)
    s = make_sub(client)
    client.post(f"/subscriptions/{s['id']}/seats", headers=ADMIN,
                json={"user_id": "u1"})
    actions = [r["action"] for r in client.get("/audit-log").json()]
    assert "seat_allocated" in actions
    assert "created" in actions


def test_audit_log_append_only_trigger(client, test_database):
    make_plan(client)
    with db.connect(test_database) as conn:
        with pytest.raises(psycopg.errors.RaiseException):
            conn.execute("UPDATE audit_log SET action='tampered'")
        conn.rollback()
        with pytest.raises(psycopg.errors.RaiseException):
            conn.execute("DELETE FROM audit_log")
        conn.rollback()


def test_health(client):
    assert client.get("/health").json() == {"status": "ok"}
