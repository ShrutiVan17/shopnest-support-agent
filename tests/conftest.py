import json
import uuid

import pytest

from app import db
from app.config import settings
from app.llm import LLMResponse
from app.tools import Session


@pytest.fixture(autouse=True)
def fresh_db(tmp_path, monkeypatch):
    """Every test gets its own freshly seeded database."""
    monkeypatch.setattr(settings, "db_path", tmp_path / "test.db")
    db.init_db(reset=True)
    yield


@pytest.fixture
def session():
    cid = uuid.uuid4().hex[:12]
    with db.connect() as conn:
        conn.execute("INSERT INTO conversations (id, started_at) VALUES (?, ?)", (cid, db.iso(db.now())))
    return Session(conversation_id=cid)


def tool_call(name: str, call_id: str = "call_1", **args) -> dict:
    return {"role": "assistant", "content": "", "tool_calls": [
        {"id": call_id, "type": "function", "function": {"name": name, "arguments": json.dumps(args)}}
    ]}


def reply(text: str) -> dict:
    return {"role": "assistant", "content": text}


class FakeModel:
    """Plays back scripted model messages and records what it was sent."""

    def __init__(self, *messages: dict):
        self.script = list(messages)
        self.calls: list[list[dict]] = []

    def chat(self, messages, tools):
        self.calls.append(messages)
        if not self.script:
            raise AssertionError("FakeModel ran out of scripted responses")
        return LLMResponse(message=self.script.pop(0), prompt_tokens=100, completion_tokens=20)
