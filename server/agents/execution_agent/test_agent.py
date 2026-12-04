"""Execution agent context: card + last N entries, aliases stripped."""

from __future__ import annotations

import pytest

from server.agents.execution_agent import agent as agent_mod
from server.agents.execution_agent.tools import history as history_tool
from server.agents.execution_agent.tools.registry import get_tool_registry, get_tool_schemas
from server.services.execution.directory import AgentDirectory
from server.services.execution.log_store import ExecutionAgentLogStore


@pytest.fixture
def stores(tmp_path, monkeypatch):
    logs = ExecutionAgentLogStore(tmp_path / "logs")
    d = AgentDirectory(tmp_path / "agents.db")
    monkeypatch.setattr(agent_mod, "get_execution_agent_logs", lambda: logs)
    monkeypatch.setattr(agent_mod, "get_agent_directory", lambda: d)
    monkeypatch.setattr(history_tool, "get_execution_agent_logs", lambda: logs)
    return logs, d


def _fill(logs, n):
    for i in range(n):
        logs.record_request("Bob", f"request number {i} about zebra{i}")


def test_window_and_card(stores):
    logs, d = stores
    d.touch_request("Bob", "Email Bob about the lease")
    d.record_result("Bob", "Sent.\nALIASES: lease, landlord", grounding=["my landlord Bob"])
    _fill(logs, 100)
    prompt = agent_mod.ExecutionAgent("Bob", history_window=40).build_system_prompt_with_history()
    assert "First task: Email Bob about the lease" in prompt and "Aliases: lease, landlord" in prompt
    assert "60 earlier entries not shown" in prompt
    assert "zebra99" in prompt and "zebra59<" not in prompt and "zebra60<" in prompt


def test_window_off_keeps_everything(stores):
    logs, _ = stores
    _fill(logs, 50)
    prompt = agent_mod.ExecutionAgent("Bob", history_window=0).build_system_prompt_with_history()
    assert "zebra0<" in prompt and "not shown" not in prompt


def test_record_response_strips_aliases(stores):
    logs, _ = stores
    agent_mod.ExecutionAgent("Bob").record_response("Done.\nALIASES: x, y")
    assert list(logs.iter_entries("Bob"))[-1][2] == "Done."


def test_history_tool_registered_and_searches(stores):
    logs, _ = stores
    _fill(logs, 100)
    assert "search_agent_history" in [s["function"]["name"] for s in get_tool_schemas()]
    out = get_tool_registry("Bob")["search_agent_history"](query="zebra7")
    assert out["total_entries"] == 100 and out["results"][0]["content"].endswith("zebra7")
