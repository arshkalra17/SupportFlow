"""Seed demo customers and orders for trying the app by hand. Safe to run twice.

    python scripts/seed_demo.py
    docker compose exec -T api python - < scripts/seed_demo.py   # the image has no scripts/ folder

Uses DATABASE_URL (from the environment or .env). Two customers are created so
that cross-customer access can be tried, plus an admin for the approval queue; orders mirror the test fixtures:

    1001  alice  SHIPPED      $150.00
    1002  alice  DELIVERED    $250.00
    1003  alice  PROCESSING   $75.00     (can still be cancelled)
    1005  alice  CANCELLED    $100.00
    1006  alice  DELIVERED    $1200.00   (a refund over the approval threshold)
    1004  bob    DELIVERED    $300.00    (not alice's: access must be refused)

Set SEED_RESET=1 to also clear the demo customers' earlier refunds, approvals,
replacements, idempotency keys and chat history, so a demo can be replayed from a clean state:

    docker compose exec -T -e SEED_RESET=1 api python - < scripts/seed_demo.py

Local demo only: the passwords below are not secrets.
"""

import os
import sys

sys.path.insert(0, os.getcwd())  # run from the project root (or /app in the container)

from dotenv import load_dotenv

load_dotenv(os.path.join(os.getcwd(), ".env"))  # explicit path: find_dotenv() fails when run from stdin

from app.auth import hash_password
from app.database import SessionLocal
from app.models import (
    Action, Approval, Conversation, ConversationContext, Customer, IdempotencyRecord, Message, Order, ReplacementRequest,
)

CUSTOMERS = {
    "alice@example.com": "alice-demo-pass",
    "bob@example.com": "bob-demo-pass",
}

# Decides the approval queue (refunds over $1,000). Owns no orders.
ADMINS = {
    "admin@example.com": "admin-demo-pass",
}

ORDERS = [
    (1001, "alice@example.com", "SHIPPED", 150.00, [("WIDGET-A", 1, 150.00)]),
    (1002, "alice@example.com", "DELIVERED", 250.00, [("WIDGET-B", 1, 100.00), ("WIDGET-C", 1, 150.00)]),
    (1003, "alice@example.com", "PROCESSING", 75.00, [("GADGET-X", 1, 75.00)]),
    (1004, "bob@example.com", "DELIVERED", 300.00, [("DEVICE-Y", 1, 300.00)]),
    (1005, "alice@example.com", "CANCELLED", 100.00, [("TOOL-Z", 1, 100.00)]),
    (1006, "alice@example.com", "DELIVERED", 1200.00, [("PREMIUM-ITEM", 1, 1200.00)]),
]


def main() -> None:
    db = SessionLocal()
    try:
        ids = {}
        for email, password in CUSTOMERS.items():
            customer = db.query(Customer).filter_by(email=email).first()
            if customer is None:
                customer = Customer(email=email, password_hash=hash_password(password))
                db.add(customer)
                db.flush()
            else:
                customer.password_hash = hash_password(password)  # keep the documented password valid
            ids[email] = customer.id

        if os.getenv("SEED_RESET"):
            customer_ids = list(ids.values())
            order_ids = [o[0] for o in ORDERS]
            action_ids = [a.id for a in db.query(Action).filter(Action.customer_id.in_(customer_ids))]
            conversation_ids = [c.id for c in db.query(Conversation).filter(Conversation.customer_id.in_(customer_ids))]
            if conversation_ids:
                db.query(Message).filter(Message.conversation_id.in_(conversation_ids)).delete(synchronize_session=False)
                db.query(ConversationContext).filter(ConversationContext.conversation_id.in_(conversation_ids)).delete(synchronize_session=False)
                db.query(Conversation).filter(Conversation.id.in_(conversation_ids)).delete(synchronize_session=False)
            db.query(IdempotencyRecord).filter(IdempotencyRecord.customer_id.in_(customer_ids)).delete(synchronize_session=False)
            if action_ids:
                db.query(Approval).filter(Approval.action_id.in_(action_ids)).delete(synchronize_session=False)
                db.query(Action).filter(Action.id.in_(action_ids)).delete(synchronize_session=False)
            db.query(ReplacementRequest).filter(ReplacementRequest.order_id.in_(order_ids)).delete(synchronize_session=False)
            print("Cleared earlier actions, approvals, replacements, idempotency keys and conversations.")

        for order_id, email, status, total, lines in ORDERS:
            order = db.get(Order, order_id)
            if order is None:
                order = Order(id=order_id)
                db.add(order)
            order.customer_id = ids[email]
            order.status = status
            order.total = total
            order.items = [{"sku": sku, "quantity": qty, "price": price} for sku, qty, price in lines]
        for email, password in ADMINS.items():
            admin = db.query(Customer).filter_by(email=email).first()
            if admin is None:
                admin = Customer(email=email, password_hash=hash_password(password))
                db.add(admin)
            admin.password_hash = hash_password(password)
            admin.is_admin = 1
        db.commit()
        print(f"Seeded {len(CUSTOMERS)} customers, {len(ADMINS)} admin and {len(ORDERS)} orders.")
        print("Log in with the emails and passwords listed in this script's CUSTOMERS dict.")
    finally:
        db.close()


if __name__ == "__main__":
    main()
