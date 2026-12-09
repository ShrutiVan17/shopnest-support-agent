"""Agent tools.

Design rule: every business rule and security check lives HERE, in code, not in
the prompt. Even if the model is confused or a user tries prompt injection, a
tool cannot show another customer's data, refund more than was paid, or skip
human approval for large refunds.
"""

import json
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Callable

from . import db
from .config import settings
from .retrieval import PolicyIndex

MAX_VERIFY_ATTEMPTS = 3
FREE_RETURN_REASONS = {"damaged", "wrong_item", "missing_item"}
RETURN_FEE = 5.99


class ToolError(Exception):
    """A business-rule failure that the model should explain to the customer."""


@dataclass
class Session:
    conversation_id: str
    customer_id: int | None = None
    customer_name: str | None = None
    customer_tier: str | None = None
    failed_verifications: int = 0
    history: list[dict] = field(default_factory=list)

    @property
    def verified(self) -> bool:
        return self.customer_id is not None


_index: PolicyIndex | None = None


def policy_index() -> PolicyIndex:
    global _index
    if _index is None:
        _index = PolicyIndex(settings.kb_dir)
    return _index


# ------------------------------------------------------------------ helpers
def _require_verified(s: Session) -> None:
    if not s.verified:
        raise ToolError(
            "Customer is not verified. Ask for the account email and one order number, "
            "then call verify_customer."
        )


def _own_order(conn, s: Session, order_id: str):
    _require_verified(s)
    row = conn.execute(
        "SELECT * FROM orders WHERE id = ? AND customer_id = ?", (order_id.strip().upper(), s.customer_id)
    ).fetchone()
    if row is None:
        # Same message whether the order doesn't exist or belongs to someone else: no data leak.
        raise ToolError(f"No order {order_id} found on this customer's account.")
    return row


def _days_since(iso_ts: str) -> int:
    return (db.now() - datetime.fromisoformat(iso_ts)).days


# -------------------------------------------------------------------- tools
def verify_customer(s: Session, email: str, order_id: str) -> dict:
    if s.failed_verifications >= MAX_VERIFY_ATTEMPTS:
        raise ToolError("Too many failed verification attempts. Offer to escalate to a human.")
    with db.connect() as conn:
        row = conn.execute(
            "SELECT c.id, c.name, c.tier FROM customers c JOIN orders o ON o.customer_id = c.id "
            "WHERE lower(c.email) = lower(?) AND o.id = ?",
            (email.strip(), order_id.strip().upper()),
        ).fetchone()
        if row is None:
            s.failed_verifications += 1
            db.audit(conn, s.conversation_id, "agent", "verify_failed", email)
            left = MAX_VERIFY_ATTEMPTS - s.failed_verifications
            raise ToolError(f"Email and order number do not match. {left} attempt(s) left.")
        s.customer_id, s.customer_name, s.customer_tier = row["id"], row["name"], row["tier"]
        conn.execute("UPDATE conversations SET customer_id = ? WHERE id = ?", (row["id"], s.conversation_id))
        db.audit(conn, s.conversation_id, "agent", "verified", f"customer {row['id']}")
    return {"verified": True, "name": row["name"], "tier": row["tier"]}


def list_my_orders(s: Session) -> dict:
    _require_verified(s)
    with db.connect() as conn:
        rows = conn.execute(
            "SELECT id, status, total, created_at FROM orders WHERE customer_id = ? ORDER BY created_at DESC",
            (s.customer_id,),
        ).fetchall()
    return {"orders": [dict(r) for r in rows]}


def get_order(s: Session, order_id: str) -> dict:
    with db.connect() as conn:
        o = _own_order(conn, s, order_id)
        items = conn.execute("SELECT name, qty, price FROM order_items WHERE order_id = ?", (o["id"],)).fetchall()
        refunds = conn.execute("SELECT amount, status FROM refunds WHERE order_id = ?", (o["id"],)).fetchall()
    return {
        "order_id": o["id"], "status": o["status"], "total": o["total"], "refunded": o["refunded"],
        "ordered_at": o["created_at"], "delivered_at": o["delivered_at"],
        "shipping_address": o["shipping_address"],
        "items": [dict(i) for i in items], "refunds": [dict(r) for r in refunds],
    }


def track_shipment(s: Session, order_id: str) -> dict:
    with db.connect() as conn:
        o = _own_order(conn, s, order_id)
        events = conn.execute(
            "SELECT at, location, description FROM tracking_events WHERE order_id = ? ORDER BY at", (o["id"],)
        ).fetchall()
    if o["status"] == "processing":
        return {"order_id": o["id"], "status": "processing", "note": "Not shipped yet; no tracking available."}
    return {
        "order_id": o["id"], "status": o["status"], "carrier": o["carrier"],
        "tracking_number": o["tracking_number"], "events": [dict(e) for e in events],
    }


def search_policy(s: Session, query: str) -> dict:
    hits = policy_index().search(query, top_k=3)
    if not hits:
        return {"results": [], "note": "No matching policy found. Do not guess; offer a human."}
    return {"results": [{"source": c.source, "section": c.title, "text": c.text} for c, _ in hits]}


def request_refund(s: Session, order_id: str, reason: str, amount: float | None = None) -> dict:
    reason = reason.strip().lower()
    with db.connect() as conn:
        o = _own_order(conn, s, order_id)
        if o["status"] != "delivered":
            raise ToolError(f"Order is '{o['status']}'. Only delivered orders can be refunded "
                            "(processing orders can be cancelled instead).")
        days = _days_since(o["delivered_at"])
        limit_days = 7 if reason in FREE_RETURN_REASONS else settings.refund_window_days
        if days > limit_days:
            raise ToolError(f"Delivered {days} days ago; the window for this reason is {limit_days} days.")
        pending = conn.execute(
            "SELECT 1 FROM refunds WHERE order_id = ? AND status = 'pending_review'", (o["id"],)
        ).fetchone()
        if pending:
            raise ToolError("A refund for this order is already waiting for review.")

        refundable = round(o["total"] - o["refunded"], 2)
        if refundable <= 0:
            raise ToolError("This order has already been fully refunded.")
        requested = refundable if amount is None else round(float(amount), 2)
        if requested <= 0 or requested > refundable:
            raise ToolError(f"Refund amount must be between 0 and {refundable:.2f}.")

        fee = 0.0 if (reason in FREE_RETURN_REASONS or s.customer_tier == "gold") else RETURN_FEE
        payout = round(max(requested - fee, 0), 2)
        status = "approved" if payout <= settings.auto_refund_limit else "pending_review"

        cur = conn.execute(
            "INSERT INTO refunds (order_id, amount, gross, reason, status, created_at) VALUES (?,?,?,?,?,?)",
            (o["id"], payout, requested, reason, status, db.iso(db.now())),
        )
        if status == "approved":
            conn.execute("UPDATE orders SET refunded = refunded + ? WHERE id = ?", (requested, o["id"]))
        db.audit(conn, s.conversation_id, "agent", f"refund_{status}", f"{o['id']} ${payout} ({reason})")
    return {
        "refund_id": cur.lastrowid, "order_id": o["id"], "status": status,
        "refund_amount": payout, "return_fee_deducted": fee,
        "note": "Approved instantly." if status == "approved"
        else "Above the auto-approval limit; a specialist will review it within 24 hours.",
    }


def cancel_order(s: Session, order_id: str) -> dict:
    with db.connect() as conn:
        o = _own_order(conn, s, order_id)
        if o["status"] != "processing":
            raise ToolError(f"Order is '{o['status']}'; only processing orders can be cancelled.")
        conn.execute("UPDATE orders SET status = 'cancelled', refunded = total WHERE id = ?", (o["id"],))
        conn.execute(
            "INSERT INTO refunds (order_id, amount, gross, reason, status, created_at) VALUES (?,?,?,?,?,?)",
            (o["id"], o["total"], o["total"], "cancelled", "approved", db.iso(db.now())),
        )
        db.audit(conn, s.conversation_id, "agent", "order_cancelled", o["id"])
    return {"order_id": o["id"], "status": "cancelled", "refund_amount": o["total"]}


def update_shipping_address(s: Session, order_id: str, new_address: str) -> dict:
    new_address = new_address.strip()
    if len(new_address) < 10:
        raise ToolError("Address looks incomplete. Ask for the full address including postal code.")
    with db.connect() as conn:
        o = _own_order(conn, s, order_id)
        if o["status"] != "processing":
            raise ToolError(f"Order is '{o['status']}'; the address can only change while processing.")
        conn.execute("UPDATE orders SET shipping_address = ? WHERE id = ?", (new_address, o["id"]))
        db.audit(conn, s.conversation_id, "agent", "address_changed", f"{o['id']} -> {new_address}")
    return {"order_id": o["id"], "shipping_address": new_address}


def escalate_to_human(s: Session, summary: str, category: str = "other", priority: str = "normal") -> dict:
    priority = priority if priority in {"low", "normal", "high", "urgent"} else "normal"
    if s.customer_tier == "gold" and priority in {"low", "normal"}:
        priority = "high"
    with db.connect() as conn:
        cur = conn.execute(
            "INSERT INTO tickets (conversation_id, customer_id, category, priority, summary, created_at) "
            "VALUES (?,?,?,?,?,?)",
            (s.conversation_id, s.customer_id, category, priority, summary, db.iso(db.now())),
        )
        conn.execute("UPDATE conversations SET escalated = 1 WHERE id = ?", (s.conversation_id,))
        db.audit(conn, s.conversation_id, "agent", "escalated", f"ticket {cur.lastrowid}: {summary}")
    eta = "4 hours" if s.customer_tier == "gold" else "24 hours"
    return {"ticket_id": cur.lastrowid, "priority": priority, "response_time": eta}


# ----------------------------------------------------------------- registry
def _schema(name: str, description: str, props: dict | None = None, required: list | None = None) -> dict:
    return {"type": "function", "function": {
        "name": name, "description": description,
        "parameters": {"type": "object", "properties": props or {}, "required": required or []},
    }}


_ORDER = {"order_id": {"type": "string", "description": "Order number, e.g. ORD-1001"}}

TOOLS: dict[str, Callable[..., dict]] = {
    "verify_customer": verify_customer,
    "list_my_orders": list_my_orders,
    "get_order": get_order,
    "track_shipment": track_shipment,
    "search_policy": search_policy,
    "request_refund": request_refund,
    "cancel_order": cancel_order,
    "update_shipping_address": update_shipping_address,
    "escalate_to_human": escalate_to_human,
}

TOOL_SCHEMAS = [
    _schema("verify_customer", "Verify the customer's identity. Required before any order tool.",
            {"email": {"type": "string"}, **_ORDER}, ["email", "order_id"]),
    _schema("list_my_orders", "List the verified customer's orders."),
    _schema("get_order", "Get full details of one order (items, status, refunds, address).", _ORDER, ["order_id"]),
    _schema("track_shipment", "Get carrier tracking events for an order.", _ORDER, ["order_id"]),
    _schema("search_policy", "Search store policies (returns, shipping, cancellations, membership). "
            "Use for any policy question instead of guessing.",
            {"query": {"type": "string"}}, ["query"]),
    _schema("request_refund", "Request a refund for a delivered order. Omit amount for a full refund.",
            {**_ORDER,
             "reason": {"type": "string",
                        "enum": ["damaged", "wrong_item", "missing_item", "not_needed", "other"]},
             "amount": {"type": "number", "description": "Optional partial amount in USD"}},
            ["order_id", "reason"]),
    _schema("cancel_order", "Cancel an order that is still processing (full refund).", _ORDER, ["order_id"]),
    _schema("update_shipping_address", "Change the address of a processing order.",
            {**_ORDER, "new_address": {"type": "string"}}, ["order_id", "new_address"]),
    _schema("escalate_to_human", "Create a ticket for a human specialist. Use when the customer asks for a "
            "human, is very upset, or the issue is outside your tools.",
            {"summary": {"type": "string", "description": "One-paragraph case summary for the specialist"},
             "category": {"type": "string", "enum": ["refund", "shipping", "account", "complaint", "other"]},
             "priority": {"type": "string", "enum": ["low", "normal", "high", "urgent"]}},
            ["summary"]),
]


def run_tool(session: Session, name: str, raw_args: str | dict) -> dict:
    """Execute a tool call from the model. Never raises: errors become tool results."""
    fn = TOOLS.get(name)
    if fn is None:
        return {"error": f"Unknown tool '{name}'."}
    try:
        args = raw_args if isinstance(raw_args, dict) else json.loads(raw_args or "{}")
        if not isinstance(args, dict):
            raise ValueError("arguments must be a JSON object")
        return fn(session, **args)
    except ToolError as exc:
        return {"error": str(exc)}
    except (TypeError, ValueError, json.JSONDecodeError) as exc:
        return {"error": f"Invalid arguments for {name}: {exc}"}


def tool_result_text(result: Any) -> str:
    return json.dumps(result, ensure_ascii=False, default=str)
