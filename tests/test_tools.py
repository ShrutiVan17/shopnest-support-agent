"""Business rules and security guardrails, enforced in code regardless of the model."""

from app import db
from app.tools import (escalate_to_human, run_tool, search_policy)


def verify(session, email="aisha@example.com", order="ORD-1001"):
    return run_tool(session, "verify_customer", {"email": email, "order_id": order})


def test_order_tools_require_verification(session):
    for name in ["get_order", "track_shipment", "request_refund", "cancel_order"]:
        args = {"order_id": "ORD-1001", "reason": "damaged"} if name == "request_refund" else {"order_id": "ORD-1001"}
        assert "not verified" in run_tool(session, name, args)["error"]
    assert "not verified" in run_tool(session, "list_my_orders", {})["error"]


def test_verification_success_is_case_insensitive(session):
    result = verify(session, email="  AISHA@Example.com ", order="ord-1001")
    assert result == {"verified": True, "name": "Aisha Khan", "tier": "gold"}
    assert session.customer_id == 1


def test_verification_locks_after_three_failures(session):
    for left in (2, 1, 0):
        assert f"{left} attempt(s) left" in verify(session, email="attacker@example.com")["error"]
    assert "Too many failed" in verify(session)["error"]  # even the correct details are now refused
    assert not session.verified


def test_cannot_read_another_customers_order(session):
    verify(session)
    result = run_tool(session, "get_order", {"order_id": "ORD-1004"})  # belongs to Emma
    assert result == {"error": "No order ORD-1004 found on this customer's account."}
    # Same message as a nonexistent order, so it leaks nothing.
    assert run_tool(session, "get_order", {"order_id": "ORD-9999"})["error"].startswith("No order ORD-9999")


def test_list_orders_only_shows_own_orders(session):
    verify(session)
    ids = {o["id"] for o in run_tool(session, "list_my_orders", {})["orders"]}
    assert ids == {"ORD-1001", "ORD-1002"}


def test_small_refund_is_auto_approved(session):
    verify(session)
    result = run_tool(session, "request_refund", {"order_id": "ORD-1001", "reason": "damaged", "amount": 39.99})
    assert result["status"] == "approved" and result["refund_amount"] == 39.99
    assert run_tool(session, "get_order", {"order_id": "ORD-1001"})["refunded"] == 39.99


def test_large_refund_needs_human_approval(session):
    verify(session)
    result = run_tool(session, "request_refund", {"order_id": "ORD-1001", "reason": "damaged"})
    assert result["status"] == "pending_review" and result["refund_amount"] == 54.99
    # Nothing is paid out until a human approves.
    assert run_tool(session, "get_order", {"order_id": "ORD-1001"})["refunded"] == 0
    # A second request while one is pending is blocked.
    again = run_tool(session, "request_refund", {"order_id": "ORD-1001", "reason": "damaged", "amount": 5})
    assert "already waiting" in again["error"]


def test_cannot_refund_more_than_paid(session):
    verify(session)
    result = run_tool(session, "request_refund", {"order_id": "ORD-1001", "reason": "damaged", "amount": 500})
    assert "between 0 and 54.99" in result["error"]


def test_return_fee_for_standard_tier_change_of_mind(session):
    verify(session)
    session.customer_tier = "standard"
    result = run_tool(session, "request_refund", {"order_id": "ORD-1001", "reason": "not_needed", "amount": 20})
    assert result["return_fee_deducted"] == 5.99 and result["refund_amount"] == 14.01


def test_refund_outside_window_is_refused(session):
    verify(session, "emma@example.com", "ORD-1004")  # delivered 55 days ago
    assert "window" in run_tool(session, "request_refund", {"order_id": "ORD-1004", "reason": "not_needed"})["error"]


def test_damage_claims_have_seven_day_window(session):
    verify(session)  # ORD-1001 delivered 7 days ago: still OK
    assert run_tool(session, "request_refund",
                    {"order_id": "ORD-1001", "reason": "damaged", "amount": 10})["status"] == "approved"


def test_undelivered_order_cannot_be_refunded(session):
    verify(session)
    assert "Only delivered" in run_tool(session, "request_refund", {"order_id": "ORD-1002", "reason": "other"})["error"]


def test_cancel_and_address_change_only_while_processing(session):
    verify(session, "rahul@example.com", "ORD-1003")
    new = run_tool(session, "update_shipping_address",
                   {"order_id": "ORD-1003", "new_address": "9 Lake Road, Kolkata 700029"})
    assert new["shipping_address"] == "9 Lake Road, Kolkata 700029"
    assert run_tool(session, "cancel_order", {"order_id": "ORD-1003"})["status"] == "cancelled"
    assert "only processing" in run_tool(session, "cancel_order", {"order_id": "ORD-1003"})["error"]
    assert "only change while processing" in run_tool(
        session, "update_shipping_address", {"order_id": "ORD-1003", "new_address": "Somewhere 123456"})["error"]


def test_incomplete_address_rejected(session):
    verify(session, "rahul@example.com", "ORD-1003")
    assert "incomplete" in run_tool(session, "update_shipping_address",
                                    {"order_id": "ORD-1003", "new_address": "Kolkata"})["error"]


def test_tracking_shows_customs_hold(session):
    verify(session)
    events = run_tool(session, "track_shipment", {"order_id": "ORD-1002"})["events"]
    assert "customs" in events[-1]["description"].lower()


def test_policy_search_finds_relevant_section(session):
    top = search_policy(session, "how long does a refund take to reach my card")["results"][0]
    assert top["source"] == "returns_and_refunds.md"
    assert "5-7 business days" in top["text"]


def test_policy_search_for_customs(session):
    assert search_policy(session, "package stuck in customs")["results"][0]["section"].endswith("Customs delays")


def test_gold_customers_get_priority_escalation(session):
    verify(session)
    ticket = escalate_to_human(session, "Customer wants a call back", priority="normal")
    assert ticket["priority"] == "high" and ticket["response_time"] == "4 hours"
    with db.connect() as conn:
        assert conn.execute("SELECT escalated FROM conversations WHERE id = ?",
                            (session.conversation_id,)).fetchone()[0] == 1


def test_bad_tool_calls_return_errors_not_exceptions(session):
    assert "Unknown tool" in run_tool(session, "drop_tables", {})["error"]
    assert "Invalid arguments" in run_tool(session, "get_order", "{not json")["error"]
    assert "Invalid arguments" in run_tool(session, "get_order", {"wrong": 1})["error"]


def test_actions_are_audited(session):
    verify(session)
    run_tool(session, "request_refund", {"order_id": "ORD-1001", "reason": "damaged", "amount": 10})
    with db.connect() as conn:
        actions = [r[0] for r in conn.execute("SELECT action FROM audit_log ORDER BY id")]
    assert actions == ["verified", "refund_approved"]
