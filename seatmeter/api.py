"""seatmeter API.

Semantics: 404 unknown entity, 409 state/limit/duplicate conflict,
422 invalid input, 401 missing/wrong admin key on writes. Reads are open.
Money is integer cents everywhere. period_end is exclusive.
"""
import json
from datetime import date, datetime, timedelta, timezone
from typing import Literal, Optional

from fastapi import FastAPI, Header, HTTPException, Query
from pydantic import BaseModel, Field, field_validator

from . import config, core, db

from contextlib import asynccontextmanager


@asynccontextmanager
async def lifespan(_app):
    db.init_schema()
    yield


app = FastAPI(title="seatmeter", lifespan=lifespan)


def require_admin(x_admin_key: Optional[str] = Header(default=None)):
    if x_admin_key != config.ADMIN_KEY:
        raise HTTPException(401, "admin key required")


def audit(conn, entity, entity_id, action, detail=None):
    conn.execute(
        "INSERT INTO audit_log(entity, entity_id, action, detail)"
        " VALUES (%s,%s,%s,%s)",
        (entity, str(entity_id), action, json.dumps(detail or {})))


def plan_out(p):
    return {**p, "created_at": p["created_at"].isoformat()}


def sub_out(s):
    out = dict(s)
    for k in ("period_start", "period_end", "grace_until", "canceled_at"):
        out[k] = s[k].isoformat() if s[k] else None
    for k in ("created_at", "updated_at"):
        out[k] = s[k].isoformat()
    return out


def get_plan(conn, plan_id):
    p = conn.execute("SELECT * FROM plans WHERE id=%s", (plan_id,)).fetchone()
    if not p:
        raise HTTPException(404, f"plan {plan_id} not found")
    return p


def get_account(conn, account_id):
    a = conn.execute("SELECT * FROM accounts WHERE id=%s",
                     (account_id,)).fetchone()
    if not a:
        raise HTTPException(404, f"account {account_id} not found")
    return a


def get_sub(conn, sub_id):
    s = conn.execute("SELECT * FROM subscriptions WHERE id=%s",
                     (sub_id,)).fetchone()
    if not s:
        raise HTTPException(404, f"subscription {sub_id} not found")
    return s


def get_sub_by_account(conn, account_id):
    get_account(conn, account_id)
    s = conn.execute("SELECT * FROM subscriptions WHERE account_id=%s",
                     (account_id,)).fetchone()
    if not s:
        raise HTTPException(404, f"no subscription for account {account_id}")
    return s


# ---------------- plans / accounts ----------------
class PlanIn(BaseModel):
    id: str = Field(min_length=1)
    name: str = Field(min_length=1)
    price_cents: int = Field(ge=0)
    billing_period_days: int = Field(default=30, gt=0)
    seat_limit: int = Field(gt=0)
    features: list[str] = []
    quotas: dict[str, int] = {}
    overage_cents_per_unit: dict[str, int] = {}

    @field_validator("features")
    @classmethod
    def features_unique(cls, v):
        if len(v) != len(set(v)) or any(not f.strip() for f in v):
            raise ValueError("features must be unique and non-empty")
        return v

    @field_validator("quotas", "overage_cents_per_unit")
    @classmethod
    def non_negative(cls, v):
        if any(x < 0 for x in v.values()):
            raise ValueError("quota/overage values must be >= 0")
        return v


@app.post("/plans", status_code=201)
def create_plan(body: PlanIn, x_admin_key: Optional[str] = Header(default=None)):
    require_admin(x_admin_key)
    with db.connect() as conn:
        if conn.execute("SELECT 1 FROM plans WHERE id=%s",
                        (body.id,)).fetchone():
            raise HTTPException(409, f"plan {body.id} already exists")
        p = conn.execute(
            "INSERT INTO plans(id,name,price_cents,billing_period_days,"
            "seat_limit,features,quotas,overage_cents_per_unit)"
            " VALUES (%s,%s,%s,%s,%s,%s,%s,%s) RETURNING *",
            (body.id, body.name, body.price_cents, body.billing_period_days,
             body.seat_limit, json.dumps(body.features),
             json.dumps(body.quotas),
             json.dumps(body.overage_cents_per_unit))).fetchone()
        audit(conn, "plan", body.id, "created", {"price_cents": body.price_cents})
        conn.commit()
        return plan_out(p)


@app.get("/plans")
def list_plans():
    with db.connect() as conn:
        return [plan_out(p) for p in
                conn.execute("SELECT * FROM plans ORDER BY id").fetchall()]


@app.get("/plans/{plan_id}")
def read_plan(plan_id: str):
    with db.connect() as conn:
        return plan_out(get_plan(conn, plan_id))


class AccountIn(BaseModel):
    id: str = Field(min_length=1)
    name: str = Field(min_length=1)


@app.post("/accounts", status_code=201)
def create_account(body: AccountIn,
                   x_admin_key: Optional[str] = Header(default=None)):
    require_admin(x_admin_key)
    with db.connect() as conn:
        if conn.execute("SELECT 1 FROM accounts WHERE id=%s",
                        (body.id,)).fetchone():
            raise HTTPException(409, f"account {body.id} already exists")
        a = conn.execute(
            "INSERT INTO accounts(id,name) VALUES (%s,%s) RETURNING *",
            (body.id, body.name)).fetchone()
        audit(conn, "account", body.id, "created")
        conn.commit()
        return {**a, "created_at": a["created_at"].isoformat()}


# ---------------- subscriptions ----------------
class SubscriptionIn(BaseModel):
    account_id: str
    plan_id: str
    status: Literal["trial", "active"] = "trial"
    period_start: date


@app.post("/subscriptions", status_code=201)
def create_subscription(body: SubscriptionIn,
                        x_admin_key: Optional[str] = Header(default=None)):
    require_admin(x_admin_key)
    with db.connect() as conn:
        get_account(conn, body.account_id)
        plan = get_plan(conn, body.plan_id)
        if conn.execute("SELECT 1 FROM subscriptions WHERE account_id=%s",
                        (body.account_id,)).fetchone():
            raise HTTPException(
                409, f"account {body.account_id} already has a subscription")
        end = body.period_start + timedelta(days=plan["billing_period_days"])
        s = conn.execute(
            "INSERT INTO subscriptions(account_id,plan_id,status,"
            "period_start,period_end) VALUES (%s,%s,%s,%s,%s) RETURNING *",
            (body.account_id, body.plan_id, body.status,
             body.period_start, end)).fetchone()
        audit(conn, "subscription", s["id"], "created",
              {"plan_id": body.plan_id, "status": body.status})
        conn.commit()
        return sub_out(s)


@app.get("/subscriptions/{sub_id}")
def read_subscription(sub_id: int):
    with db.connect() as conn:
        return sub_out(get_sub(conn, sub_id))


@app.get("/accounts/{account_id}/subscription")
def read_account_subscription(account_id: str):
    with db.connect() as conn:
        return sub_out(get_sub_by_account(conn, account_id))


class StatusIn(BaseModel):
    status: Literal["trial", "active", "past_due", "canceled"]
    effective_date: Optional[date] = None
    grace_days: int = Field(default=7, ge=0)


@app.patch("/subscriptions/{sub_id}/status")
def change_status(sub_id: int, body: StatusIn,
                  x_admin_key: Optional[str] = Header(default=None)):
    require_admin(x_admin_key)
    eff = body.effective_date or date.today()
    with db.connect() as conn:
        s = get_sub(conn, sub_id)
        if not core.valid_transition(s["status"], body.status):
            raise HTTPException(
                409, f"invalid transition {s['status']} -> {body.status}")
        grace = eff + timedelta(days=body.grace_days) \
            if body.status == "past_due" else None
        canceled = eff if body.status == "canceled" else s["canceled_at"]
        s = conn.execute(
            "UPDATE subscriptions SET status=%s, grace_until=%s,"
            " canceled_at=%s, updated_at=now() WHERE id=%s RETURNING *",
            (body.status, grace, canceled, sub_id)).fetchone()
        audit(conn, "subscription", sub_id, "status_changed",
              {"to": body.status, "effective_date": eff.isoformat()})
        conn.commit()
        return sub_out(s)


class ChangePlanIn(BaseModel):
    new_plan_id: str
    effective_date: date


@app.post("/subscriptions/{sub_id}/change-plan")
def change_plan(sub_id: int, body: ChangePlanIn,
                x_admin_key: Optional[str] = Header(default=None)):
    require_admin(x_admin_key)
    with db.connect() as conn:
        s = get_sub(conn, sub_id)
        if s["status"] == "canceled":
            raise HTTPException(409, "canceled subscription cannot change plan")
        old = get_plan(conn, s["plan_id"])
        new = get_plan(conn, body.new_plan_id)
        if new["id"] == old["id"]:
            raise HTTPException(422, "new plan is the current plan")
        if not s["period_start"] <= body.effective_date < s["period_end"]:
            raise HTTPException(422, "effective_date outside current period")
        seats = conn.execute(
            "SELECT count(*) AS n FROM seats WHERE subscription_id=%s",
            (sub_id,)).fetchone()["n"]
        if seats > new["seat_limit"]:
            raise HTTPException(
                409, f"{seats} seats allocated exceeds new plan limit "
                     f"{new['seat_limit']}; release seats first")
        proration = core.prorate(
            old["price_cents"], new["price_cents"],
            (s["period_end"] - s["period_start"]).days,
            (s["period_end"] - body.effective_date).days)
        s = conn.execute(
            "UPDATE subscriptions SET plan_id=%s, updated_at=now()"
            " WHERE id=%s RETURNING *",
            (new["id"], sub_id)).fetchone()
        audit(conn, "subscription", sub_id, "plan_changed",
              {"from": old["id"], "to": new["id"], **proration})
        conn.commit()
        return {"subscription": sub_out(s), "proration": proration}


# ---------------- seats ----------------
class SeatIn(BaseModel):
    user_id: str = Field(min_length=1)


@app.post("/subscriptions/{sub_id}/seats", status_code=201)
def allocate_seat(sub_id: int, body: SeatIn,
                  x_admin_key: Optional[str] = Header(default=None)):
    require_admin(x_admin_key)
    with db.connect() as conn:
        s = get_sub(conn, sub_id)
        if s["status"] == "canceled":
            raise HTTPException(409, "canceled subscription cannot allocate seats")
        plan = get_plan(conn, s["plan_id"])
        # Serialize seat allocation per subscription to enforce the limit.
        conn.execute("SELECT pg_advisory_xact_lock(%s)", (sub_id,))
        if conn.execute(
                "SELECT 1 FROM seats WHERE subscription_id=%s AND user_id=%s",
                (sub_id, body.user_id)).fetchone():
            raise HTTPException(409, f"seat already allocated to {body.user_id}")
        n = conn.execute(
            "SELECT count(*) AS n FROM seats WHERE subscription_id=%s",
            (sub_id,)).fetchone()["n"]
        if n >= plan["seat_limit"]:
            raise HTTPException(
                409, f"seat_limit_reached: {n}/{plan['seat_limit']}")
        conn.execute(
            "INSERT INTO seats(subscription_id,user_id) VALUES (%s,%s)",
            (sub_id, body.user_id))
        audit(conn, "subscription", sub_id, "seat_allocated",
              {"user_id": body.user_id})
        conn.commit()
        return {"subscription_id": sub_id, "user_id": body.user_id,
                "seats_used": n + 1, "seat_limit": plan["seat_limit"]}


@app.delete("/subscriptions/{sub_id}/seats/{user_id}")
def release_seat(sub_id: int, user_id: str,
                 x_admin_key: Optional[str] = Header(default=None)):
    require_admin(x_admin_key)
    with db.connect() as conn:
        get_sub(conn, sub_id)
        row = conn.execute(
            "DELETE FROM seats WHERE subscription_id=%s AND user_id=%s"
            " RETURNING user_id", (sub_id, user_id)).fetchone()
        if not row:
            raise HTTPException(404, f"no seat allocated to {user_id}")
        audit(conn, "subscription", sub_id, "seat_released",
              {"user_id": user_id})
        conn.commit()
        n = conn.execute(
            "SELECT count(*) AS n FROM seats WHERE subscription_id=%s",
            (sub_id,)).fetchone()["n"]
        return {"subscription_id": sub_id, "released": user_id,
                "seats_used": n}


@app.get("/subscriptions/{sub_id}/seats")
def list_seats(sub_id: int):
    with db.connect() as conn:
        s = get_sub(conn, sub_id)
        plan = get_plan(conn, s["plan_id"])
        rows = conn.execute(
            "SELECT user_id, allocated_at FROM seats"
            " WHERE subscription_id=%s ORDER BY user_id", (sub_id,)).fetchall()
        return {"subscription_id": sub_id, "seat_limit": plan["seat_limit"],
                "seats_used": len(rows),
                "seats": [{"user_id": r["user_id"],
                           "allocated_at": r["allocated_at"].isoformat()}
                          for r in rows]}


# ---------------- entitlements ----------------
@app.get("/accounts/{account_id}/entitlements/{feature}")
def check_entitlement(account_id: str, feature: str,
                      at: Optional[date] = Query(default=None)):
    at = at or date.today()
    with db.connect() as conn:
        s = get_sub_by_account(conn, account_id)
        plan = get_plan(conn, s["plan_id"])

        def result(entitled, reason):
            return {"account_id": account_id, "feature": feature,
                    "entitled": entitled, "reason": reason,
                    "status": s["status"], "plan_id": plan["id"],
                    "checked_at": at.isoformat()}

        if s["status"] == "canceled":
            return result(False, "subscription_canceled")
        if feature not in plan["features"]:
            return result(False, "feature_not_in_plan")
        if s["status"] == "past_due":
            if s["grace_until"] and at <= s["grace_until"]:
                return result(True, "past_due_within_grace")
            return result(False, "past_due_grace_expired")
        if at >= s["period_end"]:
            return result(False, "trial_expired" if s["status"] == "trial"
                          else "period_expired")
        if at < s["period_start"]:
            return result(False, "period_not_started")
        return result(True, "allowed")


# ---------------- usage / quotas / invoice ----------------
class UsageIn(BaseModel):
    event_id: str = Field(min_length=1)
    metric: str = Field(min_length=1)
    quantity: int = Field(gt=0)
    occurred_at: Optional[datetime] = None


@app.post("/subscriptions/{sub_id}/usage", status_code=201)
def record_usage(sub_id: int, body: UsageIn,
                 x_admin_key: Optional[str] = Header(default=None)):
    require_admin(x_admin_key)
    occurred = body.occurred_at or datetime.now(timezone.utc)
    if occurred.tzinfo is None:
        occurred = occurred.replace(tzinfo=timezone.utc)
    with db.connect() as conn:
        s = get_sub(conn, sub_id)
        existing = conn.execute(
            "SELECT * FROM usage_events WHERE event_id=%s",
            (body.event_id,)).fetchone()
        if existing:
            if (existing["subscription_id"] != sub_id
                    or existing["metric"] != body.metric
                    or existing["quantity"] != body.quantity):
                raise HTTPException(
                    409, "event_id already used with a different payload")
            return {"event_id": body.event_id, "duplicate": True,
                    "metric": body.metric, "quantity": body.quantity}
        if s["status"] == "canceled":
            raise HTTPException(409, "canceled subscription cannot record usage")
        plan = get_plan(conn, s["plan_id"])
        if body.metric not in plan["quotas"]:
            raise HTTPException(
                422, f"metric {body.metric} has no quota on plan {plan['id']}")
        conn.execute(
            "INSERT INTO usage_events(event_id,subscription_id,metric,"
            "quantity,occurred_at) VALUES (%s,%s,%s,%s,%s)",
            (body.event_id, sub_id, body.metric, body.quantity, occurred))
        audit(conn, "subscription", sub_id, "usage_recorded",
              {"event_id": body.event_id, "metric": body.metric,
               "quantity": body.quantity})
        conn.commit()
        return {"event_id": body.event_id, "duplicate": False,
                "metric": body.metric, "quantity": body.quantity}


def usage_summary(conn, s, plan):
    rows = conn.execute(
        "SELECT metric, COALESCE(sum(quantity),0) AS consumed"
        " FROM usage_events WHERE subscription_id=%s"
        " AND occurred_at >= %s AND occurred_at < %s GROUP BY metric",
        (s["id"], s["period_start"], s["period_end"])).fetchall()
    consumed = {r["metric"]: int(r["consumed"]) for r in rows}
    metrics = {}
    for metric, limit in plan["quotas"].items():
        used = consumed.get(metric, 0)
        over = max(0, used - limit)
        rate = plan["overage_cents_per_unit"].get(metric, 0)
        metrics[metric] = {
            "consumed": used, "limit": limit,
            "remaining": max(0, limit - used),
            "overage_units": over,
            "overage_cents_per_unit": rate,
            "overage_cents": over * rate,
        }
    return metrics


@app.get("/subscriptions/{sub_id}/usage")
def read_usage(sub_id: int):
    with db.connect() as conn:
        s = get_sub(conn, sub_id)
        plan = get_plan(conn, s["plan_id"])
        return {"subscription_id": sub_id, "plan_id": plan["id"],
                "period_start": s["period_start"].isoformat(),
                "period_end": s["period_end"].isoformat(),
                "metrics": usage_summary(conn, s, plan)}


@app.get("/subscriptions/{sub_id}/invoice-preview")
def invoice_preview(sub_id: int):
    with db.connect() as conn:
        s = get_sub(conn, sub_id)
        plan = get_plan(conn, s["plan_id"])
        base = 0 if s["status"] == "trial" else plan["price_cents"]
        lines = [{"description": f"{plan['name']} plan"
                                 + (" (trial, waived)"
                                    if s["status"] == "trial" else ""),
                  "amount_cents": base}]
        for metric, m in sorted(usage_summary(conn, s, plan).items()):
            if m["overage_units"]:
                lines.append({
                    "description": f"{metric} overage: {m['overage_units']}"
                                   f" units x {m['overage_cents_per_unit']}c",
                    "amount_cents": m["overage_cents"]})
        return {"subscription_id": sub_id, "status": s["status"],
                "currency": "USD", "line_items": lines,
                "total_cents": sum(l["amount_cents"] for l in lines)}


@app.get("/audit-log")
def read_audit_log(limit: int = Query(default=100, ge=1, le=1000)):
    with db.connect() as conn:
        rows = conn.execute(
            "SELECT * FROM audit_log ORDER BY id DESC LIMIT %s",
            (limit,)).fetchall()
        return [{"id": r["id"], "entity": r["entity"],
                 "entity_id": r["entity_id"], "action": r["action"],
                 "detail": r["detail"],
                 "created_at": r["created_at"].isoformat()} for r in rows]


@app.get("/health")
def health():
    with db.connect() as conn:
        conn.execute("SELECT 1")
    return {"status": "ok"}
