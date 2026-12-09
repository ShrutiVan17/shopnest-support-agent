"""Agent loop behaviour, with a scripted fake model (no network, no API key)."""

from app.agent import run_turn
from app.llm import LLMError
from tests.conftest import FakeModel, reply, tool_call


def test_tool_then_answer_flow(session):
    model = FakeModel(
        tool_call("verify_customer", email="aisha@example.com", order_id="ORD-1002"),
        tool_call("track_shipment", call_id="call_2", order_id="ORD-1002"),
        reply("<think>customs</think>Your watch is held at **Delhi customs**."),
    )
    events = list(run_turn(model, session, "Where is ORD-1002? I'm aisha@example.com"))
    types = [e["type"] for e in events]
    assert types == ["tool_call", "tool_result", "tool_call", "tool_result", "message", "done"]
    assert events[4]["content"] == "Your watch is held at **Delhi customs**."  # reasoning trace stripped
    assert events[-1]["verified"] and events[-1]["tool_calls"] == 2 and events[-1]["tokens"] == 360
    # The model saw the tool results.
    assert "customs" in model.calls[-1][-1]["content"].lower()


def test_session_state_is_in_system_prompt(session):
    model = FakeModel(tool_call("verify_customer", email="aisha@example.com", order_id="ORD-1001"), reply("Done"))
    list(run_turn(model, session, "hi"))
    assert "NOT verified" in model.calls[0][0]["content"]
    assert "Verified customer: Aisha Khan" in model.calls[1][0]["content"]


def test_tool_errors_are_returned_to_the_model(session):
    model = FakeModel(tool_call("get_order", order_id="ORD-1001"), reply("Please verify first."))
    events = list(run_turn(model, session, "show my order"))
    result = next(e for e in events if e["type"] == "tool_result")
    assert result["ok"] is False and "not verified" in result["result"]["error"]


def test_step_limit_offers_human(session, monkeypatch):
    from app.config import settings
    monkeypatch.setattr(settings, "max_agent_steps", 2)
    model = FakeModel(tool_call("search_policy", query="a"), tool_call("search_policy", call_id="c2", query="b"))
    events = list(run_turn(model, session, "loop forever"))
    assert "human specialist" in events[-2]["content"]


def test_llm_failure_rolls_back_history(session):
    class Broken:
        def chat(self, messages, tools):
            raise LLMError("API returned 503")

    events = list(run_turn(Broken(), session, "hello"))
    assert events == [{"type": "error", "message": "API returned 503"}]
    assert session.history == []  # next turn starts from a valid state


def test_input_validation(session):
    assert list(run_turn(FakeModel(), session, "   "))[0]["type"] == "error"
    assert "too long" in list(run_turn(FakeModel(), session, "x" * 5000))[0]["message"]


def test_history_window_never_starts_with_orphan_tool_message(session, monkeypatch):
    from app import agent
    monkeypatch.setattr(agent, "MAX_HISTORY_MESSAGES", 3)
    model = FakeModel(tool_call("search_policy", query="refund"), reply("ok"), reply("second"))
    list(run_turn(model, session, "first"))
    list(run_turn(model, session, "again"))
    sent = model.calls[-1]
    assert sent[1]["role"] == "user"
