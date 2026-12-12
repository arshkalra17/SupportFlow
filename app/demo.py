"""Public demo mode: a private sandbox per visitor.

With DEMO_MODE=1 the API exposes POST /demo/start. Each call creates a fresh
sandbox so visitors never see or change each other's data:

    customer   owns five orders (shipped, delivered, processing, cancelled,
               and one over the refund approval threshold)
    neighbor   owns one order, so cross-account access can be tried and refused
    admin      can approve or reject, but only the approvals of this sandbox

The three accounts share a tag in their email (``customer+<tag>@sandbox.demo``).
The admin's approval queue and approve/reject endpoints are scoped to customers
with the same tag (see ``approval_scope``). No schema change is needed.

Sandbox accounts get random passwords that are never returned: the visitor
gets signed tokens directly. /auth/register is closed in demo mode.

Settings:
    DEMO_MODE                  0     1 turns the demo endpoints on
    DEMO_SANDBOXES_PER_HOUR    6     sandboxes one IP may create per hour
    DEMO_SANDBOXES_GLOBAL      200   sandboxes all visitors may create per hour
    DEMO_TOKEN_HOURS           2     lifetime of the sandbox tokens
"""

from __future__ import annotations

import os
import re
import secrets
from datetime import timedelta

from fastapi import APIRouter, Depends, HTTPException, Request, status
from pydantic import BaseModel
from sqlalchemy import func, text
from sqlalchemy.orm import Session

from app.auth import create_access_token, hash_password
from app.database import get_db
from app.models import Customer, Order
from app.rate_limit import RateLimited, hit

SANDBOX_DOMAIN = "sandbox.demo"
_SANDBOX_EMAIL = re.compile(r"^(customer|neighbor|admin)\+([0-9a-f]{8,32})@" + re.escape(SANDBOX_DOMAIN) + "$")

# Sandbox order IDs start above this, clear of the seeded demo and test orders.
ORDER_ID_FLOOR = 2000
_ORDER_ID_LOCK = 734_221_009  # pg advisory lock for allocating an order-id block

# (offset, owner, status, total, line items, what it demonstrates)
SANDBOX_ORDERS = [
    (0, "customer", "SHIPPED", 150.00, [("WIDGET-A", 1, 150.00)], "in transit"),
    (1, "customer", "DELIVERED", 250.00, [("WIDGET-B", 1, 100.00), ("WIDGET-C", 1, 150.00)], "refund under $1,000: runs automatically"),
    (2, "customer", "PROCESSING", 75.00, [("GADGET-X", 1, 75.00)], "can still be cancelled"),
    (3, "neighbor", "DELIVERED", 300.00, [("DEVICE-Y", 1, 300.00)], "another customer's order: access is refused"),
    (4, "customer", "CANCELLED", 100.00, [("TOOL-Z", 1, 100.00)], "already cancelled"),
    (5, "customer", "DELIVERED", 1200.00, [("PREMIUM-ITEM", 1, 1200.00)], "refund over $1,000: waits for admin approval"),
]


def demo_mode() -> bool:
    return os.getenv("DEMO_MODE", "0").strip().lower() in ("1", "true", "yes", "on")


def _int_env(name: str, default: int) -> int:
    try:
        return int(os.getenv(name, default))
    except ValueError:
        return default


def sandbox_tag(email: str | None) -> str | None:
    """The sandbox tag in a sandbox account's email, else None."""
    match = _SANDBOX_EMAIL.match(email or "")
    return match.group(2) if match else None


def approval_scope(admin: Customer, db: Session) -> set[int] | None:
    """Customer IDs whose approvals this admin may see and decide.

    None means unrestricted (a regular admin outside demo mode). In demo mode a
    sandbox admin is limited to its own sandbox, and any other admin to nothing,
    so a leaked or seeded admin account cannot read visitors' approvals.
    """
    if not demo_mode():
        return None
    tag = sandbox_tag(admin.email)
    if tag is None:
        return set()
    rows = db.query(Customer.id).filter(Customer.email.like(f"%+{tag}@{SANDBOX_DOMAIN}")).all()
    return {row[0] for row in rows}


def client_ip(request: Request) -> str:
    """Visitor IP; behind the Space proxy the first X-Forwarded-For entry.

    A client can put its own value first in X-Forwarded-For, so the per-IP
    limit is best effort; DEMO_SANDBOXES_GLOBAL is the hard cap.
    """
    forwarded = request.headers.get("x-forwarded-for", "")
    if forwarded:
        return forwarded.split(",")[0].strip()
    return request.client.host if request.client else "unknown"


def create_sandbox(db: Session) -> dict:
    """Create the three sandbox accounts and their orders in one transaction."""
    tag = secrets.token_hex(6)
    accounts = {}
    for role in ("customer", "neighbor", "admin"):
        account = Customer(
            email=f"{role}+{tag}@{SANDBOX_DOMAIN}",
            password_hash=hash_password(secrets.token_urlsafe(24)),
            is_admin=1 if role == "admin" else 0,
        )
        db.add(account)
        accounts[role] = account
    db.flush()

    # Serialise order-id allocation across concurrent sandbox creations.
    db.execute(text("SELECT pg_advisory_xact_lock(:k)"), {"k": _ORDER_ID_LOCK})
    highest = db.query(func.max(Order.id)).scalar() or 0
    base = ((max(highest, ORDER_ID_FLOOR) // 10) + 1) * 10 + 1  # e.g. 2011, 2021, ...

    orders = []
    for offset, owner, order_status, total, lines, note in SANDBOX_ORDERS:
        order_id = base + offset
        db.add(Order(
            id=order_id,
            customer_id=accounts[owner].id,
            status=order_status,
            total=total,
            items=[{"sku": sku, "quantity": qty, "price": price} for sku, qty, price in lines],
        ))
        orders.append({"id": order_id, "owner": owner, "status": order_status, "total": total, "note": note})
    db.commit()

    lifetime = timedelta(hours=_int_env("DEMO_TOKEN_HOURS", 2))
    return {
        "sandbox": tag,
        "customer_email": accounts["customer"].email,
        "customer_token": create_access_token(accounts["customer"].id, lifetime),
        "admin_token": create_access_token(accounts["admin"].id, lifetime),
        "orders": orders,
        "expires_in_seconds": int(lifetime.total_seconds()),
    }


# ── API ───────────────────────────────────────────────────────────────

router = APIRouter(prefix="/demo", tags=["demo"])


class DemoConfig(BaseModel):
    demo_mode: bool


@router.get("/config", response_model=DemoConfig)
def demo_config():
    """Lets the frontend decide whether to show the one-click demo."""
    return DemoConfig(demo_mode=demo_mode())


@router.post("/start", status_code=status.HTTP_201_CREATED)
def start_demo(request: Request, db: Session = Depends(get_db)):
    """Create a private sandbox for this visitor and return its tokens."""
    if not demo_mode():
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Not found")
    try:
        hit("demo_start", client_ip(request), _int_env("DEMO_SANDBOXES_PER_HOUR", 6), window=3600)
        hit("demo_start", "global", _int_env("DEMO_SANDBOXES_GLOBAL", 200), window=3600)
    except RateLimited as err:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail=f"Too many demo sessions started. Try again in {err.retry_after}s.",
            headers={"Retry-After": str(err.retry_after)},
        )
    return create_sandbox(db)
