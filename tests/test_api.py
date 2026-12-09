"""HTTP API: streaming chat, admin auth, human-in-the-loop refund approval."""

import json

import pytest
from fastapi.testclient import TestClient

from app import main
from app.config import settings
from tests.conftest import FakeModel, reply, tool_call

ADMIN = {"X-Admin-Token": settings.admin_token}


@pytest.fixture
def client():
    main._hits.clear()
    original = main.app.state.model
    with TestClient(main.app) as c:
        yield c
    main.app.state.model = original


def chat(client, cid, text):
    res = client.post("/api/chat", json={"conversation_id": cid, "message": text})
    assert res.status_code == 200, res.text
    return [json.loads(line[6:]) for line in res.text.split("\n\n") if line.startswith("data: ")]


def test_health(client):
    assert client.get("/api/health").json()["status"] == "ok"


def test_pages_served(client):
    assert "ShopNest" in client.get("/").text
    assert "Admin" in client.get("/admin").text


def test_full_refund_flow_with_human_approval(client):
    main.app.state.model = FakeModel(
        tool_call("verify_customer", email="diego@example.com", order_id="ORD-1005"),
        tool_call("request_refund", call_id="c2", order_id="ORD-1005", reason="damaged"),
        reply("Your $104.00 refund is with a specialist for review."),
    )
    cid = client.post("/api/conversations").json()["conversation_id"]
    events = chat(client, cid, "My webcam is broken, refund please. diego@example.com ORD-1005")
    assert events[-2]["type"] == "message"
    refund = events[3]["result"]
    assert refund["status"] == "pending_review"

    pending = client.get("/api/admin/refunds?status=pending_review", headers=ADMIN).json()
    assert [r["order_id"] for r in pending] == ["ORD-1005"]

    ok = client.post(f"/api/admin/refunds/{refund['refund_id']}/decision", json={"approve": True}, headers=ADMIN)
    assert ok.json()["status"] == "approved"
    again = client.post(f"/api/admin/refunds/{refund['refund_id']}/decision", json={"approve": True}, headers=ADMIN)
    assert again.status_code == 409

    m = client.get("/api/admin/metrics", headers=ADMIN).json()
    assert m["conversations"] == 1 and m["refunded_usd"] == 104.0 and m["verification_rate"] == 1.0
    assert m["tool_usage"] == {"verify_customer": 1, "request_refund": 1}

    transcript = client.get(f"/api/admin/conversations/{cid}/messages", headers=ADMIN).json()
    assert [t["role"] for t in transcript] == ["user", "tool", "tool", "assistant"]


def test_admin_requires_token(client):
    assert client.get("/api/admin/metrics").status_code == 401
    assert client.get("/api/admin/metrics", headers={"X-Admin-Token": "wrong"}).status_code == 401


def test_unknown_conversation(client):
    res = client.post("/api/chat", json={"conversation_id": "nope", "message": "hi"})
    assert res.status_code == 404


def test_rating_and_escalation_tickets(client):
    main.app.state.model = FakeModel(
        tool_call("escalate_to_human", summary="Wants to speak to a manager", category="complaint"),
        reply("A specialist will email you within 24 hours."),
    )
    cid = client.post("/api/conversations").json()["conversation_id"]
    chat(client, cid, "I want a human")
    assert client.post(f"/api/conversations/{cid}/rating", json={"rating": 5}).json()["ok"]
    assert client.post(f"/api/conversations/{cid}/rating", json={"rating": 9}).status_code == 422

    tickets = client.get("/api/admin/tickets", headers=ADMIN).json()
    assert tickets[0]["summary"] == "Wants to speak to a manager" and tickets[0]["status"] == "open"
    client.post(f"/api/admin/tickets/{tickets[0]['id']}/close", headers=ADMIN)
    m = client.get("/api/admin/metrics", headers=ADMIN).json()
    assert m["open_tickets"] == 0 and m["escalation_rate"] == 1.0 and m["avg_rating"] == 5


def test_rate_limit(client, monkeypatch):
    monkeypatch.setattr(main, "RATE_LIMIT", 1)
    main.app.state.model = FakeModel(reply("hello"))
    cid = client.post("/api/conversations").json()["conversation_id"]
    chat(client, cid, "hi")
    assert client.post("/api/chat", json={"conversation_id": cid, "message": "hi"}).status_code == 429


def test_internal_errors_are_not_leaked(client):
    class Exploding:
        def chat(self, messages, tools):
            raise RuntimeError("secret stack detail")

    main.app.state.model = Exploding()
    cid = client.post("/api/conversations").json()["conversation_id"]
    events = chat(client, cid, "hi")
    assert events == [{"type": "error", "message": "Something went wrong. Please try again."}]


def test_daily_limit_and_demo_reset(client, monkeypatch):
    monkeypatch.setattr(settings, "daily_message_limit", 1)
    main._daily.update(day="", count=0)
    main.app.state.model = FakeModel(reply("hello"))
    cid = client.post("/api/conversations").json()["conversation_id"]
    chat(client, cid, "hi")
    res = client.post("/api/chat", json={"conversation_id": cid, "message": "again"})
    assert res.status_code == 429 and "today" in res.json()["detail"]

    assert client.post("/api/admin/reset-demo", headers=ADMIN).json()["ok"]
    monkeypatch.setattr(settings, "daily_message_limit", 0)
    assert client.post("/api/chat", json={"conversation_id": cid, "message": "x"}).status_code == 404
    assert client.get("/api/admin/conversations", headers=ADMIN).json() == []


def test_demo_token_only_shown_in_public_demo(client, monkeypatch):
    assert "demo_admin_token" not in client.get("/api/health").json()
    monkeypatch.setattr(settings, "public_demo", True)
    assert client.get("/api/health").json()["demo_admin_token"] == settings.admin_token
