"""Seed a demo plan/account/subscription against a running seatmeter API.

Usage: python scripts/demo_seed.py [base_url]  (default http://localhost:8000)
"""
import json
import sys
import urllib.request
from datetime import date

BASE = sys.argv[1] if len(sys.argv) > 1 else "http://localhost:8000"
ADMIN = {"X-Admin-Key": "dev-admin-key", "Content-Type": "application/json"}


def call(method, path, body=None, headers=None):
    req = urllib.request.Request(
        BASE + path, method=method,
        data=json.dumps(body).encode() if body is not None else None,
        headers=headers or {"Content-Type": "application/json"})
    with urllib.request.urlopen(req) as resp:
        return json.loads(resp.read())


def main():
    call("POST", "/plans", {
        "id": "pro", "name": "Pro", "price_cents": 3000,
        "billing_period_days": 30, "seat_limit": 3,
        "features": ["exports", "sso"], "quotas": {"api_calls": 100},
        "overage_cents_per_unit": {"api_calls": 2}}, ADMIN)
    call("POST", "/accounts", {"id": "acme", "name": "Acme"}, ADMIN)
    sub = call("POST", "/subscriptions", {
        "account_id": "acme", "plan_id": "pro", "status": "active",
        "period_start": date.today().isoformat()}, ADMIN)
    call("POST", f"/subscriptions/{sub['id']}/seats",
         {"user_id": "u1"}, ADMIN)
    call("POST", f"/subscriptions/{sub['id']}/usage",
         {"event_id": "demo-1", "metric": "api_calls", "quantity": 130},
         ADMIN)
    print(json.dumps(call(
        "GET", f"/subscriptions/{sub['id']}/invoice-preview"), indent=2))
    print(json.dumps(call(
        "GET", "/accounts/acme/entitlements/exports"), indent=2))


if __name__ == "__main__":
    main()
