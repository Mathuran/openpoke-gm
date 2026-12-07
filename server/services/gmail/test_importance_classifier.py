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


# -- "could not decide" is an error, not "not important" (review S2-03) -------------------------------


async def test_a_missing_api_key_is_an_error_not_a_verdict(monkeypatch):
    monkeypatch.setattr(ic, "get_settings", lambda: SimpleNamespace(openrouter_api_key="", email_classifier_model="m"))
    with pytest.raises(ic.ClassificationError, match="API key"):
        await ic.classify_email_importance(_email())


async def test_an_llm_failure_is_an_error_not_a_verdict(llm, monkeypatch):
    async def fail(**kw):
        raise ic.OpenRouterError("OpenRouter request failed (503): down")

    monkeypatch.setattr(ic, "request_chat_completion", fail)
    with pytest.raises(ic.ClassificationError, match="503"):
        await ic.classify_email_importance(_email())


async def test_an_unexpected_failure_is_an_error_not_a_verdict(llm, monkeypatch):
    async def fail(**kw):
        raise ValueError("boom")

    monkeypatch.setattr(ic, "request_chat_completion", fail)
    with pytest.raises(ic.ClassificationError, match="boom"):
        await ic.classify_email_importance(_email())


async def test_a_reply_without_the_tool_call_is_an_error(llm, monkeypatch):
    async def talk(**kw):
        return {"choices": [{"message": {"content": "Looks important to me!"}}]}

    monkeypatch.setattr(ic, "request_chat_completion", talk)
    with pytest.raises(ic.ClassificationError, match="did not call"):
        await ic.classify_email_importance(_email())


@pytest.mark.parametrize("raw", ["{not json", "[1, 2]", '"text"'])
async def test_unusable_tool_arguments_are_an_error(llm, monkeypatch, raw):
    async def reply(**kw):
        return {"choices": [{"message": {"tool_calls": [{"function": {"name": ic._TOOL_NAME, "arguments": raw}}]}}]}

    monkeypatch.setattr(ic, "request_chat_completion", reply)
    with pytest.raises(ic.ClassificationError, match="invalid arguments"):
        await ic.classify_email_importance(_email())


@pytest.mark.parametrize("summary", [None, "", "   "])
async def test_important_without_a_summary_is_an_error(llm, summary):
    llm.args = {"important": True, "summary": summary}
    with pytest.raises(ic.ClassificationError, match="without a summary"):
        await ic.classify_email_importance(_email())
