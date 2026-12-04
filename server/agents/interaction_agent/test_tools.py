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
