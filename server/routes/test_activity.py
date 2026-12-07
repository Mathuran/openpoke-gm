"""Activity API: feed + cursor + detail, and the chat history reset clearing what the feed reads."""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

import server.config
import server.services
import server.services.mocked_gmail
from server.openrouter_client import metering
from server.routes import api_router
from server.routes import chat as chat_routes
from server.services import activity
from server.services.test_activity import AGENT, env, run_stub_turns  # noqa: F401  (fixture)


@pytest.fixture
def client(env, monkeypatch):  # noqa: F811
    monkeypatch.setattr(activity, "default_sources", lambda: env.sources)
    app = FastAPI()
    app.include_router(api_router)
    return TestClient(app)


async def test_feed_cursor_and_detail(client, env):  # noqa: F811
    await run_stub_turns(env)

    feed = client.get("/api/v1/activity").json()
    assert set(feed) == {"rows", "turns", "cursor", "has_more", "background"}
    verbs = [(r["source"], r["actor"], r["verb"]) for r in feed["rows"]]
    assert ("gmail", AGENT, "GMAIL_REPLY_TO_THREAD") in verbs and ("chat", "user", "USER_MESSAGE") in verbs
    assert len(feed["turns"]) == 2 and all(t["llm_calls"] >= 1 for t in feed["turns"])

    latest = client.get("/api/v1/activity", params={"limit": 2}).json()
    assert latest["rows"] == feed["rows"][-2:] and latest["has_more"] is True

    empty = client.get("/api/v1/activity", params={"after": feed["cursor"]}).json()
    assert empty["rows"] == [] and empty["has_more"] is False

    env.conv.record_user_message("one more")
    new = client.get("/api/v1/activity", params={"after": empty["cursor"]}).json()
    assert [r["summary"] for r in new["rows"]] == ["one more"]

    llm_row = next(r for r in feed["rows"] if r["source"] == "llm" and r["actor"] == "interaction")
    detail = client.get(f"/api/v1/activity/{llm_row['id']}").json()
    assert detail["row"] == llm_row
    assert detail["detail"]["prompt"]["id"] == llm_row["id"]
    assert detail["turn"]["turn"] == llm_row["turn"]

    env.mock.execute("GMAIL_FETCH_EMAILS", "u1", {"query": "label:INBOX"})  # a watcher poll
    assert all(not r["background"] for r in client.get("/api/v1/activity").json()["rows"])
    polls = [r for r in client.get("/api/v1/activity", params={"background": 1}).json()["rows"] if r["background"]]
    assert [r["verb"] for r in polls] == ["GMAIL_FETCH_EMAILS"]

    assert client.get("/api/v1/activity/missing").status_code == 404
    assert client.get("/api/v1/activity", params={"after": "%%%"}).status_code == 400
    assert client.get("/api/v1/activity", params={"limit": 0}).status_code == 422


async def test_clearing_chat_history_clears_trace_prompts_and_gmail_audit(client, env, monkeypatch):  # noqa: F811
    await run_stub_turns(env)
    assert (env.path / "llm_trace.jsonl").exists() and (env.path / "llm_prompts.jsonl").exists()
    assert env.mock.calls()

    # Every store the reset touches is swapped for a fake: the test must not wipe real data.
    cleared = []
    fake = lambda name: SimpleNamespace(clear=lambda: cleared.append(name), clear_all=lambda: cleared.append(name))  # noqa: E731
    monkeypatch.setattr(chat_routes, "get_conversation_log", lambda: fake("conversation"))
    monkeypatch.setattr(chat_routes, "get_trigger_service", lambda: fake("triggers"))
    monkeypatch.setattr(server.services, "get_execution_agent_logs", lambda: fake("execution"))
    monkeypatch.setattr(server.services, "get_agent_directory", lambda: fake("directory"))
    monkeypatch.setattr(server.config, "get_settings", lambda: SimpleNamespace(gmail_is_mock=True))
    monkeypatch.setattr(server.services.mocked_gmail, "get_mock_gmail", lambda: env.mock)
    monkeypatch.setattr(metering.METER, "_default_trace", True)  # the app's mode, files under env.path

    assert client.delete("/api/v1/chat/history").status_code == 200
    assert sorted(cleared) == ["conversation", "directory", "execution", "triggers"]
    assert not (env.path / "llm_trace.jsonl").exists()
    assert not (env.path / "llm_prompts.jsonl").exists()
    assert env.mock.calls() == [] and env.mock.audit_records() == []
    assert env.mock.messages()  # the mailbox itself is kept
