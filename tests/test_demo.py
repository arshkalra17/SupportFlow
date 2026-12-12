"""
Tests for the public demo sandbox (app/demo.py).

Coverage:
- /demo/start is 404 unless DEMO_MODE is on; /demo/config reports the mode
- a sandbox has a customer, a neighbor and a scoped admin, with six orders
- the customer token sees its own orders and is refused the neighbor's
- two sandboxes get disjoint order IDs and cannot see each other's approvals
- an admin cannot approve another sandbox's approval (404, nothing changes)
- a non-sandbox admin sees nothing in demo mode; everything outside it
- /auth/register is closed in demo mode
- sandbox creation is rate limited per IP
"""

import pytest

from app.demo import ORDER_ID_FLOOR, sandbox_tag
from app.models import Action, Approval, Customer, Order


@pytest.fixture()
def demo_on(monkeypatch, fake_redis):
    monkeypatch.setenv("DEMO_MODE", "1")
    return fake_redis


def _start(client, ip="203.0.113.7"):
    res = client.post("/demo/start", headers={"X-Forwarded-For": ip})
    assert res.status_code == 201, res.text
    return res.json()


def _bearer(token):
    return {"Authorization": f"Bearer {token}"}


def _pending_refund(db, sandbox, amount=1200.0):
    """A pending approval for the sandbox's high-value order, as the refund tool leaves it."""
    customer = db.query(Customer).filter_by(email=sandbox["customer_email"]).one()
    big_order = next(o for o in sandbox["orders"] if o["total"] == 1200.0)
    action = Action(action_type="REFUND", reference_id=big_order["id"],
                    customer_id=customer.id, amount=amount, status="PENDING")
    db.add(action)
    db.flush()
    approval = Approval(action_id=action.id, status="PENDING")
    db.add(approval)
    db.commit()
    return approval


# ── mode switch ───────────────────────────────────────────────────────

def test_demo_start_is_hidden_when_demo_mode_is_off(client, monkeypatch, fake_redis):
    monkeypatch.delenv("DEMO_MODE", raising=False)
    assert client.post("/demo/start").status_code == 404
    assert client.get("/demo/config").json() == {"demo_mode": False}


def test_demo_config_reports_demo_mode(client, demo_on):
    assert client.get("/demo/config").json() == {"demo_mode": True}


# ── sandbox contents ──────────────────────────────────────────────────

def test_sandbox_creates_three_accounts_and_six_orders(client, db, demo_on):
    sandbox = _start(client)
    tag = sandbox["sandbox"]

    accounts = db.query(Customer).filter(Customer.email.like(f"%+{tag}@sandbox.demo")).all()
    roles = {a.email.split("+")[0]: a for a in accounts}
    assert set(roles) == {"customer", "neighbor", "admin"}
    assert roles["admin"].is_admin == 1
    assert roles["customer"].is_admin == 0 and roles["neighbor"].is_admin == 0
    assert all(sandbox_tag(a.email) == tag for a in accounts)

    ids = [o["id"] for o in sandbox["orders"]]
    assert len(ids) == 6 and min(ids) > ORDER_ID_FLOOR
    owners = {o.id: o.customer_id for o in db.query(Order).filter(Order.id.in_(ids))}
    neighbor_order = next(o for o in sandbox["orders"] if o["owner"] == "neighbor")
    assert owners[neighbor_order["id"]] == roles["neighbor"].id
    assert sum(1 for oid in ids if owners[oid] == roles["customer"].id) == 5


def test_sandbox_never_returns_a_password(client, demo_on):
    sandbox = _start(client)
    assert "password" not in str(sandbox).lower()


def test_customer_token_sees_own_order_and_is_refused_the_neighbors(client, demo_on):
    sandbox = _start(client)
    own = next(o for o in sandbox["orders"] if o["owner"] == "customer")
    neighbor = next(o for o in sandbox["orders"] if o["owner"] == "neighbor")
    headers = _bearer(sandbox["customer_token"])

    assert client.get(f"/orders/{own['id']}", headers=headers).status_code == 200
    refused = client.get(f"/orders/{neighbor['id']}", headers=headers)
    assert refused.status_code in (403, 404)


def test_customer_token_cannot_open_the_approval_queue(client, demo_on):
    sandbox = _start(client)
    res = client.get("/approvals/pending", headers=_bearer(sandbox["customer_token"]))
    assert res.status_code == 403


# ── isolation between visitors ────────────────────────────────────────

def test_two_sandboxes_get_disjoint_order_ids(client, demo_on):
    first, second = _start(client), _start(client)
    assert first["sandbox"] != second["sandbox"]
    assert not {o["id"] for o in first["orders"]} & {o["id"] for o in second["orders"]}


def test_admin_sees_only_its_own_sandboxs_approvals(client, db, demo_on):
    first, second = _start(client), _start(client)
    mine = _pending_refund(db, first)
    theirs = _pending_refund(db, second)

    listed = client.get("/approvals/pending", headers=_bearer(first["admin_token"])).json()
    assert [a["approval_id"] for a in listed] == [mine.id]

    listed = client.get("/approvals/pending", headers=_bearer(second["admin_token"])).json()
    assert [a["approval_id"] for a in listed] == [theirs.id]


@pytest.mark.parametrize("decision", ["approve", "reject"])
def test_admin_cannot_decide_another_sandboxs_approval(client, db, demo_on, decision):
    first, second = _start(client), _start(client)
    theirs = _pending_refund(db, second)

    res = client.post(f"/approvals/{theirs.id}/{decision}", json={"reason": "not mine"},
                      headers=_bearer(first["admin_token"]))
    assert res.status_code == 404
    db.refresh(theirs)
    assert theirs.status == "PENDING"


def test_admin_can_reject_its_own_sandboxs_approval(client, db, demo_on):
    sandbox = _start(client)
    mine = _pending_refund(db, sandbox)
    res = client.post(f"/approvals/{mine.id}/reject", json={"reason": "demo"},
                      headers=_bearer(sandbox["admin_token"]))
    assert res.status_code == 200, res.text
    db.refresh(mine)
    assert mine.status == "REJECTED"


def test_non_sandbox_admin_sees_nothing_in_demo_mode(client, db, demo_on):
    from app.auth import create_access_token, hash_password

    sandbox = _start(client)
    _pending_refund(db, sandbox)
    outsider = Customer(email="admin@example.com", password_hash=hash_password("x"), is_admin=1)
    db.add(outsider)
    db.commit()

    res = client.get("/approvals/pending", headers=_bearer(create_access_token(outsider.id)))
    assert res.status_code == 200 and res.json() == []


def test_regular_admin_sees_everything_outside_demo_mode(client, db, demo_on, monkeypatch):
    from app.auth import create_access_token, hash_password

    sandbox = _start(client)
    approval = _pending_refund(db, sandbox)
    monkeypatch.setenv("DEMO_MODE", "0")
    admin = Customer(email="admin@example.com", password_hash=hash_password("x"), is_admin=1)
    db.add(admin)
    db.commit()

    res = client.get("/approvals/pending", headers=_bearer(create_access_token(admin.id)))
    assert [a["approval_id"] for a in res.json()] == [approval.id]


# ── abuse limits ──────────────────────────────────────────────────────

def test_register_is_closed_in_demo_mode(client, demo_on):
    res = client.post("/auth/register", json={"email": "x@example.com", "password": "pw123456"})
    assert res.status_code == 403


def test_sandbox_creation_is_rate_limited_per_ip(client, demo_on, monkeypatch):
    monkeypatch.setenv("RATE_LIMIT_ENABLED", "1")  # off by default in the test suite
    monkeypatch.setenv("DEMO_SANDBOXES_PER_HOUR", "2")
    _start(client, ip="198.51.100.1")
    _start(client, ip="198.51.100.1")
    blocked = client.post("/demo/start", headers={"X-Forwarded-For": "198.51.100.1"})
    assert blocked.status_code == 429
    assert "Retry-After" in blocked.headers
    _start(client, ip="198.51.100.2")  # another visitor is unaffected


# ── helpers ───────────────────────────────────────────────────────────

@pytest.mark.parametrize("email,tag", [
    ("customer+0123456789ab@sandbox.demo", "0123456789ab"),
    ("admin+0123456789ab@sandbox.demo", "0123456789ab"),
    ("admin@example.com", None),
    ("admin+0123456789ab@sandbox.demo.evil.com", None),
    ("root+0123456789ab@sandbox.demo", None),
    (None, None),
])
def test_sandbox_tag(email, tag):
    assert sandbox_tag(email) == tag
