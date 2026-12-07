"""The importance classifier also returns urgency, from the same single LLM call."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from types import SimpleNamespace

import pytest

from server.services.gmail import importance_classifier as ic
from server.services.gmail.processing import ProcessedEmail


def _email() -> ProcessedEmail:
    return ProcessedEmail(
        id="m1",
        thread_id="t1",
        query="q",
        subject="Hello",
        sender="a@b.test",
        recipient="me@x.test",
        timestamp=datetime.now(UTC),
        label_ids=[],
        clean_text="body",
        has_attachments=False,
        attachment_count=0,
        attachment_filenames=[],
    )


@pytest.fixture
def llm(monkeypatch):
    state = SimpleNamespace(calls=0, args=None)
    monkeypatch.setattr(ic, "get_settings", lambda: SimpleNamespace(openrouter_api_key="k", email_classifier_model="m"))

    async def fake(**kw):
        state.calls += 1
        state.tools = kw["tools"]
        return {
            "choices": [
                {
                    "message": {
                        "tool_calls": [{"function": {"name": ic._TOOL_NAME, "arguments": json.dumps(state.args)}}]
                    }
                }
            ]
        }

    monkeypatch.setattr(ic, "request_chat_completion", fake)
    return state


async def test_urgent_flag_is_returned_with_summary(llm):
    llm.args = {"important": True, "summary": "Interview moved to 3pm today.", "urgent": True}
    out = await ic.classify_email_importance(_email())
    assert out == "Interview moved to 3pm today." and out.urgent is True
    assert llm.calls == 1


async def test_fyi_is_not_urgent(llm):
    llm.args = {"important": True, "summary": "Your package ships Friday.", "urgent": False}
    out = await ic.classify_email_importance(_email())
    assert out == "Your package ships Friday." and out.urgent is False
    assert llm.calls == 1  # urgency rides on the existing call


@pytest.mark.parametrize("extra", [{}, {"urgent": "no"}, {"urgent": None}])
async def test_missing_or_garbled_urgency_counts_as_urgent(llm, extra):
    llm.args = {"important": True, "summary": "Login code 123456.", **extra}
    assert (await ic.classify_email_importance(_email())).urgent is True


async def test_not_important_returns_none(llm):
    llm.args = {"important": False, "urgent": True}
    assert await ic.classify_email_importance(_email()) is None


def test_schema_has_urgent_without_new_tool():
    props = ic._TOOL_SCHEMA["function"]["parameters"]["properties"]
    assert "urgent" in props and props["urgent"]["type"] == "boolean"
    assert ic._TOOL_SCHEMA["function"]["parameters"]["required"] == ["important"]
