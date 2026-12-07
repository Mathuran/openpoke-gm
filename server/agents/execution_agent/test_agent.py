"""Execution agent context: card + token-budgeted recent entries, aliases stripped."""

from __future__ import annotations

import re

import pytest

from server.agents.execution_agent import agent as agent_mod
from server.agents.execution_agent.tools import history as history_tool
from server.agents.execution_agent.tools.registry import build_tool_schemas, get_tool_registry
from server.services.execution.directory import AgentDirectory
from server.services.execution.log_store import ExecutionAgentLogStore


@pytest.fixture
def stores(tmp_path, monkeypatch):
    logs = ExecutionAgentLogStore(tmp_path / "logs")
    d = AgentDirectory(tmp_path / "agents.db")
    monkeypatch.setattr(agent_mod, "get_execution_agent_log_store", lambda: logs)
    monkeypatch.setattr(agent_mod, "get_agent_directory", lambda: d)
    monkeypatch.setattr(history_tool, "get_execution_agent_log_store", lambda: logs)
    return logs, d


def _fill(logs, n):
    for i in range(n):
        logs.record_request("Bob", f"request number {i} about zebra{i}")


def test_window_and_card(stores):
    logs, d = stores
    d.touch_request("Bob", "Email Bob about the lease")
    d.record_result("Bob", "Sent.\nALIASES: lease, landlord", grounding=["my landlord Bob"])
    _fill(logs, 100)
    prompt = agent_mod.ExecutionAgent("Bob", history_tokens=400).build_system_prompt_with_history()
    assert "First task: Email Bob about the lease" in prompt and "Aliases: lease, landlord" in prompt
    history = prompt.split("# Execution History\n\n", 1)[1]
    shown = [int(n) for n in re.findall(r"zebra(\d+)<", history)]
    hidden = int(re.search(r"\((\d+) earlier entries not shown", history).group(1))
    assert shown == list(range(100 - len(shown), 100)) and hidden == 100 - len(shown)  # newest, contiguous
    body = history.split("\n", 1)[1]
    assert agent_mod.estimate_tokens(body) <= 400 < agent_mod.estimate_tokens(body) + 30  # filled to the budget


def test_window_off_keeps_everything(stores):
    logs, _ = stores
    _fill(logs, 50)
    prompt = agent_mod.ExecutionAgent("Bob", history_tokens=0).build_system_prompt_with_history()
    assert "zebra0<" in prompt and "not shown" not in prompt
    assert agent_mod.ExecutionAgent("Bob").history_tokens == agent_mod.HISTORY_TOKEN_BUDGET


def test_latest_exchange_kept_over_budget_and_tool_output_truncated(stores):
    logs, _ = stores
    _fill(logs, 30)
    logs.record_request("Bob", "find the lease email")
    logs.record_action("Bob", "Calling gmail_search with: lease")
    logs.record_tool_response("Bob", "gmail_search", "HEAD-id-123 " + "x" * 10_000 + " TAIL-thread-9")
    logs.record_agent_response("Bob", "Found it: id 123.")
    logs.record_request("Bob", "now reply to it")  # the request being run right now
    prompt = agent_mod.ExecutionAgent("Bob", history_tokens=50).build_system_prompt_with_history()
    history = prompt.split("# Execution History\n\n", 1)[1]
    assert "(30 earlier entries not shown" in history  # all the older filler dropped
    for kept in ("find the lease email", "gmail_search", "HEAD-id-123", "TAIL-thread-9", "Found it", "now reply"):
        assert kept in history
    omitted = len("gmail_search: HEAD-id-123 " + "x" * 10_000 + " TAIL-thread-9") - agent_mod.TOOL_OUTPUT_CHARS
    assert f"[… {omitted} chars omitted …]" in history and "x" * 1000 not in history


def test_truncate_middle_and_tool_log_cap(stores):
    assert agent_mod.truncate_middle("short") == "short"
    out = agent_mod.truncate_middle("a" * 50 + "b" * 50, limit=20, head=10)
    assert out == "a" * 10 + "[… 80 chars omitted …]" + "b" * 10
    logs, _ = stores
    agent_mod.ExecutionAgent("Bob").record_tool_execution("gmail_fetch", "{}", "S" + "y" * 9000 + "E")
    stored = list(logs.iter_entries("Bob"))[-1][2]
    assert stored.startswith("gmail_fetch: S") and stored.endswith("E") and "chars omitted" in stored


def test_record_response_strips_aliases(stores):
    logs, _ = stores
    agent_mod.ExecutionAgent("Bob").record_response("Done.\nALIASES: x, y")
    assert list(logs.iter_entries("Bob"))[-1][2] == "Done."


def test_history_tool_registered_and_searches(stores):
    logs, _ = stores
    _fill(logs, 100)
    assert "search_agent_history" in [s["function"]["name"] for s in build_tool_schemas()]
    out = get_tool_registry("Bob")["search_agent_history"](query="zebra7")
    assert out["total_entries"] == 100 and out["results"][0]["content"].endswith("zebra7")


def test_prompt_parts_are_the_full_prompt_and_the_head_is_shared_by_every_agent(stores):
    logs, d = stores
    d.touch_request("Bob", "Email Bob about the lease")
    _fill(logs, 5)
    bob = agent_mod.ExecutionAgent("Bob", history_tokens=400)
    sam = agent_mod.ExecutionAgent("Sam Invoice", history_tokens=400)
    head, tail = bob.system_prompt_parts()
    assert head + tail == bob.build_system_prompt_with_history()  # the model reads exactly what it always read
    assert head == sam.system_prompt_parts()[0]  # one cached head and tool list for all agents
    assert "Bob" not in head and tail.startswith("Agent Name: Bob") and "First task: Email Bob" in tail
