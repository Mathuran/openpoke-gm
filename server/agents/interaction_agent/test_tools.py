"""send_message_to_agent uses the directory and the duplicate guard."""

from __future__ import annotations

import pytest

from server.agents.interaction_agent import tools
from server.services.execution.directory import AgentDirectory


@pytest.fixture
def directory(tmp_path, monkeypatch):
    d = AgentDirectory(tmp_path / "agents.db")
    monkeypatch.setattr(tools, "get_agent_directory", lambda: d)

    class Logs:
        def record_request(self, *a):
            pass

    monkeypatch.setattr(tools, "get_execution_agent_logs", lambda: Logs())

    async def fake_execute(name, instructions):
        class R:
            success = True
            response = "Done.\nALIASES: alice, invoice"
            tools_executed = []

        return R()

    monkeypatch.setattr(tools._EXECUTION_BATCH_MANAGER, "execute_agent", fake_execute)
    return d


async def test_creates_then_guards_then_forces(directory):
    import asyncio

    r = tools.send_message_to_agent("Email Alice", "reply to alice@acme.test")
    assert r.success and r.payload["new_agent_created"]
    await asyncio.sleep(0)
    await asyncio.sleep(0)
    assert directory.get("Email Alice").aliases == ["alice", "invoice"]

    r = tools.send_message_to_agent("Email to Alice", "reply again")
    assert not r.success and r.payload["similar_agent"] == "Email Alice"

    r = tools.send_message_to_agent("Email to Alice", "different", force_new=True)
    assert r.success and directory.get("Email to Alice") is not None


def test_find_agents_includes_archived(directory):
    from datetime import datetime, timedelta, timezone

    now = datetime.now(timezone.utc)
    directory.touch_request("Dentist booking", "book a cleaning with dr park", now=now - timedelta(days=30))
    directory.touch_request("Gym", "plan workouts")
    directory.archive_idle(now, 14)
    r = tools.handle_tool_call("find_agents", {"query": "teeth cleaning dr park"})
    assert r.success
    top = r.payload["agents"][0]
    assert top["agent_name"] == "Dentist booking" and top["status"] == "archived"


def test_update_memory_tool(monkeypatch, tmp_path):
    from server.services.conversation import core_memory

    mem = core_memory.CoreMemory(tmp_path / "m.md")
    monkeypatch.setattr(core_memory, "get_core_memory", lambda: mem)
    r = tools.handle_tool_call("update_memory", {"section": "user", "op": "add", "text": "Vegetarian", "reason": "said so"})
    assert r.success and "Vegetarian" in r.payload["content"]
    r = tools.handle_tool_call("update_memory", {"section": "user", "op": "remove", "text": "nope", "reason": "x"})
    assert not r.success and "not found" in r.payload["error"]
    names = [s["function"]["name"] for s in tools.get_tool_schemas()]
    assert "find_agents" in names and "update_memory" in names
