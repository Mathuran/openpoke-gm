"""The new/legacy agent-setup switch: how it resolves, and that each legacy branch restores the original behaviour.

Nothing here calls an LLM or touches the real data dir.
"""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace

import httpx
import pytest
from fastapi import FastAPI

from server import agent_mode
from server.agent_mode import LEGACY, NEW, forced_agent_mode, get_agent_mode, is_legacy, set_agent_mode


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    """Saved choice goes to a temp dir; no env var leaks in or out."""
    monkeypatch.setenv("OPENPOKE_DATA_DIR", str(tmp_path))
    monkeypatch.delenv("OPENPOKE_AGENT_MODE", raising=False)
    return tmp_path


@pytest.fixture
def legacy():
    with forced_agent_mode(LEGACY):
        yield


# --- resolution ------------------------------------------------------------------------------------


def test_default_is_new():
    assert agent_mode.agent_mode_with_source() == (NEW, "default")
    assert not is_legacy()


def test_env_var_then_saved_choice_then_forced(monkeypatch):
    monkeypatch.setenv("OPENPOKE_AGENT_MODE", "legacy")
    assert agent_mode.agent_mode_with_source() == (LEGACY, "env")
    set_agent_mode(NEW)  # the choice made in the app beats the env var...
    assert agent_mode.agent_mode_with_source() == (NEW, "settings")
    with forced_agent_mode(LEGACY):  # ...and forcing beats both, without saving anything
        assert agent_mode.agent_mode_with_source() == (LEGACY, "forced")
    assert agent_mode.agent_mode_with_source() == (NEW, "settings")
    agent_mode.clear_agent_mode()  # dropping the saved choice hands control back to the env var
    assert agent_mode.agent_mode_with_source() == (LEGACY, "env")


def test_saved_choice_survives_in_the_data_dir(isolated):
    set_agent_mode("legacy")
    assert json.loads((isolated / "agent_mode.json").read_text()) == {"mode": "legacy"}
    assert get_agent_mode() == LEGACY


@pytest.mark.parametrize("raw,expected", [("Original", LEGACY), (" OLD ", LEGACY), ("upgraded", NEW), ("NEW", NEW)])
def test_aliases_and_case(raw, expected):
    assert agent_mode.normalize_mode(raw) == expected


@pytest.mark.parametrize("bad", ["", "turbo", None, 3])
def test_unknown_values_are_rejected_or_ignored(bad, monkeypatch):
    assert agent_mode.normalize_mode(bad) is None
    with pytest.raises(ValueError):
        set_agent_mode(bad)  # type: ignore[arg-type]
    monkeypatch.setenv("OPENPOKE_AGENT_MODE", "turbo")  # a typo in the env var must not break startup
    assert agent_mode.agent_mode_with_source() == (NEW, "default")


def test_corrupt_saved_file_falls_back(isolated):
    (isolated / "agent_mode.json").write_text("{not json")
    assert agent_mode.agent_mode_with_source() == (NEW, "default")


def test_forced_restores_even_on_error():
    with pytest.raises(RuntimeError):
        with forced_agent_mode(LEGACY):
            raise RuntimeError
    assert not is_legacy()


# --- settings API ----------------------------------------------------------------------------------


@pytest.fixture
async def api():
    from server.routes.meta import router

    app = FastAPI()
    app.include_router(router, prefix="/api/v1")
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as client:
        yield client


async def test_api_reads_and_switches_the_mode(api):
    body = (await api.get("/api/v1/meta/agent-mode")).json()
    assert body["mode"] == NEW and body["source"] == "default" and body["options"] == [NEW, LEGACY]

    body = (await api.post("/api/v1/meta/agent-mode", json={"mode": "legacy"})).json()
    assert body["mode"] == LEGACY and body["source"] == "settings"
    assert is_legacy()  # the very next turn sees it: no restart

    assert (await api.post("/api/v1/meta/agent-mode", json={"mode": "new"})).json()["mode"] == NEW
    assert not is_legacy()


async def test_api_rejects_an_unknown_mode(api):
    response = await api.post("/api/v1/meta/agent-mode", json={"mode": "turbo"})
    assert response.status_code == 400
    assert get_agent_mode() == NEW


# --- interaction agent: prompt, tools, roster -----------------------------------------------------


def test_prompt_is_the_original_in_legacy_and_the_new_one_otherwise(monkeypatch):
    from server.agents.interaction_agent import agent
    from server.services.conversation import core_memory

    monkeypatch.setattr(core_memory, "get_core_memory", lambda: SimpleNamespace(render=lambda: "## Identity\nfixed"))
    new_prompt = agent.build_system_prompt()
    assert "<core_memory>" in new_prompt and "find_agents" in new_prompt

    with forced_agent_mode(LEGACY):
        legacy_prompt = agent.build_system_prompt()
    assert legacy_prompt == agent.LEGACY_SYSTEM_PROMPT
    assert "<core_memory>" not in legacy_prompt
    for new_only in ("find_agents", "update_memory", "Straight Talk", "Persona lock", "Grouped Turns"):
        assert new_only not in legacy_prompt


def test_legacy_tools_are_the_original_four(legacy):
    from server.agents.interaction_agent.tools import get_tool_schemas

    schemas = get_tool_schemas()
    assert {s["function"]["name"] for s in schemas} == {"send_message_to_agent", "send_message_to_user", "send_draft", "wait"}
    send = next(s for s in schemas if s["function"]["name"] == "send_message_to_agent")
    assert set(send["function"]["parameters"]["properties"]) == {"agent_name", "instructions"}


def test_new_tools_are_unchanged_and_legacy_does_not_mutate_them():
    from server.agents.interaction_agent import tools

    with forced_agent_mode(LEGACY):
        tools.get_tool_schemas()
    names = {s["function"]["name"] for s in tools.get_tool_schemas()}
    assert {"find_agents", "update_memory"} <= names
    send = next(s for s in tools.get_tool_schemas() if s["function"]["name"] == "send_message_to_agent")
    assert "force_new" in send["function"]["parameters"]["properties"]


@pytest.mark.parametrize("name,args", [("find_agents", {"query": "alice"}), ("update_memory", {"section": "user", "op": "add", "text": "x", "reason": "y"})])
async def test_legacy_refuses_the_new_only_tools(legacy, name, args):
    from server.agents.interaction_agent.tools import handle_tool_call

    result = await handle_tool_call(name, args)
    assert result.success is False and "Unknown tool" in result.payload["error"]


async def test_legacy_skips_the_similar_agent_guard(legacy, monkeypatch, tmp_path):
    from server.agents.interaction_agent import tools
    from server.services.execution.directory import AgentDirectory
    from server.services.execution.log_store import ExecutionAgentLogStore

    directory = AgentDirectory(tmp_path / "agents.db")
    directory.touch_request("Email Alice", "reply to alice@acme.test about the invoice")
    guard_calls = []

    async def find_similar(*a, **k):
        guard_calls.append(a)
        return directory.get("Email Alice")

    monkeypatch.setattr(tools, "get_agent_directory", lambda: directory)
    monkeypatch.setattr(tools, "get_execution_agent_logs", lambda: ExecutionAgentLogStore(tmp_path / "logs"))
    monkeypatch.setattr(tools, "find_similar", find_similar)
    monkeypatch.setattr(tools._EXECUTION_BATCH_MANAGER, "execute_agent", lambda *a, **k: asyncio.sleep(0))

    result = await tools.send_message_to_agent("Alice invoice email", "reply to alice about the invoice")
    assert result.success and result.payload["new_agent_created"] is True and guard_calls == []

    agent_mode.clear_agent_mode()
    with forced_agent_mode(NEW):  # same call in the new setup is stopped by the guard
        guarded = await tools.send_message_to_agent("Alice invoice email 2", "reply to alice about the invoice")
    assert guarded.success is False and "similar agent exists" in guarded.payload["error"]


def test_legacy_roster_is_bare_names(monkeypatch, tmp_path):
    from server.agents.interaction_agent import agent
    from server.services.execution.directory import AgentDirectory

    directory = AgentDirectory(tmp_path / "agents.db")
    directory.touch_request("Email Alice", "reply to alice@acme.test about the invoice")
    directory.touch_request("Lunch with Bob", "ask bob about lunch")
    monkeypatch.setattr(agent, "get_agent_directory", lambda: directory)

    with forced_agent_mode(LEGACY):
        lines = agent._render_active_agents("anything").splitlines()
    assert sorted(lines) == ['<agent name="Email Alice" />', '<agent name="Lunch with Bob" />']  # names only: no card, age or pin
    with forced_agent_mode(NEW):
        assert "last_active=" in agent._render_active_agents("alice invoice")  # cards and ages


def test_legacy_keeps_leaked_tool_call_text_and_skips_jev(legacy):
    from server.agents.interaction_agent import runtime

    summary = runtime._LoopSummary(last_assistant_text='send_message_to_user: "hi"')
    assert runtime.InteractionAgentRuntime._finalize_response(None, summary) == 'send_message_to_user: "hi"'
    assert asyncio.run(runtime.render_jev_working_set("anything")) is None  # falls back to the plain roster


def test_new_unwraps_leaked_tool_call_text():
    from server.agents.interaction_agent import runtime

    summary = runtime._LoopSummary(last_assistant_text='send_message_to_user: "hi"')
    assert runtime.InteractionAgentRuntime._finalize_response(None, summary) == "hi"


# --- turn plumbing ----------------------------------------------------------------------------------


def _fake_runtime(record):
    class Fake:
        def __init__(self):
            pass

        async def execute(self, user_message):
            record.append(("execute", user_message))

        async def handle_agent_message(self, message):
            record.append(("handle_agent_message", message))

    return Fake


async def test_chat_goes_straight_to_the_runtime_in_legacy_and_through_the_inbox_in_new(monkeypatch):
    from server.models import ChatMessage, ChatRequest
    from server.services.conversation import chat_handler

    record = []

    async def submit(event):
        record.append(("submit", event.text))

    monkeypatch.setattr(chat_handler, "InteractionAgentRuntime", _fake_runtime(record))
    monkeypatch.setattr(chat_handler, "submit", submit)
    payload = ChatRequest(messages=[ChatMessage(role="user", content="hello")])

    with forced_agent_mode(LEGACY):
        assert (await chat_handler.handle_chat_request(payload)).status_code == 202
        await asyncio.sleep(0)
    assert record == [("execute", "hello")]

    record.clear()
    with forced_agent_mode(NEW):
        assert (await chat_handler.handle_chat_request(payload)).status_code == 202
        await asyncio.sleep(0)
    assert record == [("submit", "hello")]


async def test_execution_results_start_their_own_turn_in_legacy(monkeypatch):
    from server.agents.execution_agent.batch_manager import ExecutionBatchManager
    from server.agents.interaction_agent import runtime
    from server.services.conversation import inbox

    record = []

    async def submit(event):
        record.append(("submit", event.kind))

    monkeypatch.setattr(runtime, "InteractionAgentRuntime", _fake_runtime(record))
    monkeypatch.setattr(inbox, "submit", submit)

    with forced_agent_mode(LEGACY):
        await ExecutionBatchManager()._dispatch_to_interaction_agent("[SUCCESS] Bob: done")
        await asyncio.sleep(0)
    assert record == [("handle_agent_message", "[SUCCESS] Bob: done")]

    record.clear()
    with forced_agent_mode(NEW):
        await ExecutionBatchManager(event_kind="trigger")._dispatch_to_interaction_agent("[SUCCESS] Bob: done")
    assert record == [("submit", "trigger")]


async def test_watcher_alerts_skip_the_inbox_in_legacy(monkeypatch, tmp_path):
    from server.services.conversation import inbox
    from server.services.gmail import importance_watcher as iw
    from server.services.gmail.seen_store import GmailSeenStore

    record = []

    async def submit(event):
        record.append(("submit", event.urgent))

    monkeypatch.setattr(iw, "_resolve_interaction_runtime", _fake_runtime(record))
    monkeypatch.setattr(inbox, "submit", submit)
    watcher = iw.ImportantEmailWatcher(seen_store=GmailSeenStore(tmp_path / "seen.json"))

    with forced_agent_mode(LEGACY):
        await watcher._dispatch_summary("Package ships Friday", urgent=False)  # legacy never held FYI alerts
    assert record == [("handle_agent_message", "Important email watcher notification:\nPackage ships Friday")]

    record.clear()
    with forced_agent_mode(NEW):
        await watcher._dispatch_summary("Package ships Friday", urgent=False)
    assert record == [("submit", False)]


async def test_heartbeat_stays_idle_in_legacy():
    from server.services.conversation.heartbeat import Heartbeat

    async def ticks(mode) -> int:
        hb = Heartbeat(interval=0.01)
        count = 0

        async def tick():
            nonlocal count
            count += 1
            return False

        hb.tick = tick  # type: ignore[method-assign]
        with forced_agent_mode(mode):
            await hb.start()
            await asyncio.sleep(0.1)
            await hb.stop()
        return count

    assert await ticks(LEGACY) == 0
    assert await ticks(NEW) > 0


# --- classifier, caching, execution agents ----------------------------------------------------------


async def test_classifier_drops_the_urgency_flag_in_legacy(monkeypatch):
    from datetime import datetime, timezone

    from server.services.gmail import importance_classifier as ic
    from server.services.gmail.processing import ProcessedEmail

    seen = {}
    monkeypatch.setattr(ic, "get_settings", lambda: SimpleNamespace(openrouter_api_key="k", email_classifier_model="m"))

    async def fake(**kw):
        seen["system"], seen["props"] = kw["system"], kw["tools"][0]["function"]["parameters"]["properties"]
        return {"choices": [{"message": {}}]}

    monkeypatch.setattr(ic, "request_chat_completion", fake)
    email = ProcessedEmail(
        id="m1", thread_id=None, query="q", subject="s", sender="a@b.test", recipient="me@x.test",
        timestamp=datetime.now(timezone.utc), label_ids=[], clean_text="x", has_attachments=False,
        attachment_count=0, attachment_filenames=[],
    )
    with forced_agent_mode(LEGACY):
        await ic.classify_email_importance(email)
    assert "urgent" not in seen["props"] and "urgent" not in seen["system"].lower()
    with forced_agent_mode(NEW):
        await ic.classify_email_importance(email)
    assert "urgent" in seen["props"] and "urgent" in seen["system"].lower()
    assert "urgent" in ic._TOOL_SCHEMA["function"]["parameters"]["properties"]  # the shared schema was not mutated


def test_prompt_caching_is_off_in_legacy(monkeypatch):
    from server.openrouter_client.client import prompt_cache_enabled

    monkeypatch.delenv("OPENPOKE_PROMPT_CACHE", raising=False)
    assert prompt_cache_enabled("anthropic/claude-haiku-5.5") is True
    with forced_agent_mode(LEGACY):
        assert prompt_cache_enabled("anthropic/claude-haiku-5.5") is False


@pytest.fixture
def exec_stores(tmp_path, monkeypatch):
    from server.agents.execution_agent import agent as exec_agent
    from server.services.execution.directory import AgentDirectory
    from server.services.execution.log_store import ExecutionAgentLogStore

    logs, directory = ExecutionAgentLogStore(tmp_path / "logs"), AgentDirectory(tmp_path / "agents.db")
    monkeypatch.setattr(exec_agent, "get_execution_agent_logs", lambda: logs)
    monkeypatch.setattr(exec_agent, "get_agent_directory", lambda: directory)
    return exec_agent, logs, directory


def test_execution_agent_sees_the_whole_log_and_no_card_in_legacy(exec_stores):
    exec_agent, logs, directory = exec_stores
    directory.touch_request("Bob", "Email Bob about the lease")
    directory.record_result("Bob", "Sent.\nALIASES: lease", grounding=["Email Bob about the lease"])
    for i in range(300):
        logs.record_request("Bob", f"request number {i} about zebra{i}")
    logs.record_tool_response("Bob", "gmail_fetch", "x" * 3000)

    with forced_agent_mode(LEGACY):
        prompt = exec_agent.ExecutionAgent("Bob", history_tokens=400).build_system_prompt_with_history()
    assert "zebra0<" in prompt and "zebra299<" in prompt  # nothing windowed out, whatever the token budget
    assert "x" * 3000 in prompt  # tool output is not cut when rendered
    assert "About This Agent" not in prompt and "ALIASES" not in prompt and "earlier entries not shown" not in prompt

    with forced_agent_mode(NEW):
        windowed = exec_agent.ExecutionAgent("Bob", history_tokens=400).build_system_prompt_with_history()
    assert "About This Agent" in windowed and "ALIASES:" in windowed and "zebra0<" not in windowed


def test_legacy_execution_log_keeps_500_chars_per_tool_result(exec_stores):
    exec_agent, logs, _ = exec_stores
    with forced_agent_mode(LEGACY):
        exec_agent.ExecutionAgent("Bob").record_tool_execution("gmail_fetch", "{}", "y" * 3000)
    stored = [p for tag, _, p in logs.iter_entries("Bob") if tag == "tool_response"]
    assert stored == ["gmail_fetch: " + "y" * 500]  # the log prefixes the tool name; the result itself is cut at 500


def test_legacy_execution_agent_has_no_history_search_tool(legacy):
    from server.agents.execution_agent.tools.registry import get_tool_registry, get_tool_schemas

    assert "search_agent_history" not in {s["function"]["name"] for s in get_tool_schemas()}
    assert "search_agent_history" not in get_tool_registry("Bob")
    with forced_agent_mode(NEW):
        assert "search_agent_history" in {s["function"]["name"] for s in get_tool_schemas()}
