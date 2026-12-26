"""Pure domain rules: lifecycle transitions and proration math."""

# canceled is terminal. Same-status "transitions" are rejected too.
TRANSITIONS = {
    "trial": {"active", "past_due", "canceled"},
    "active": {"past_due", "canceled"},
    "past_due": {"active", "canceled"},
    "canceled": set(),
}


def valid_transition(current: str, target: str) -> bool:
    return target in TRANSITIONS.get(current, set())


def prorate(old_price_cents: int, new_price_cents: int,
            days_total: int, days_remaining: int) -> dict:
    """Daily proration in integer cents (floor). Simplified by design:
    no taxes, coupons, or mid-period seat changes."""
    if days_total <= 0:
        raise ValueError("days_total must be positive")
    if not 0 <= days_remaining <= days_total:
        raise ValueError("days_remaining out of range")
    credit = old_price_cents * days_remaining // days_total
    charge = new_price_cents * days_remaining // days_total
    return {
        "days_total": days_total,
        "days_remaining": days_remaining,
        "credit_cents": credit,
        "charge_cents": charge,
        "net_cents": charge - credit,
    }
