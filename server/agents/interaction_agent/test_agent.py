"""Working-set render: pins, top-K, cap, footer, likely match."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from server.agents.interaction_agent import agent
from server.services.execution.directory import AgentRecord

NOW = datetime(2026, 12, 3, tzinfo=timezone.utc)


def roster(n):
    recs = [AgentRecord(name=f"Agent {i}", description=f"task {i}", last_used_at=NOW - timedelta(hours=i)) for i in range(n)]
    recs.append(AgentRecord(name="Email Alice", description="reply to alice@acme.test", aliases=["invoice"], last_used_at=NOW - timedelta(days=9)))
    return recs


def test_top_k_and_footer():
    out = agent.render_working_set(roster(30), "alice invoice", NOW)
    lines = [l for l in out.splitlines() if l.startswith("<agent ")]
    assert len(lines) == agent.WORKING_SET_K
    assert 'name="Email Alice"' in lines[0] and "9d ago" in lines[0]
    assert "23 other agents not shown" in out and "find_agents" in out


def test_pins_come_first_and_cap():
    pins = {f"Agent {i}" for i in range(10)}
    out = agent.render_working_set(roster(30), "alice", NOW, pinned=pins)
    lines = [l for l in out.splitlines() if l.startswith("<agent ")]
    assert len(lines) == agent.WORKING_SET_CAP
    assert sum('pinned="true"' in l for l in lines) == 10


def test_small_roster_no_footer_and_likely():
    out = agent.render_working_set(roster(2), "", NOW, likely="Email Alice", p_new=0.9)
    assert "not shown" not in out
    assert 'likely_match="true"' in out
    assert "<likely_new_agent>" in out


def test_named_in_batch():
    recs = roster(3)
    assert agent._named_in(["[SUCCESS] Email Alice: done"], recs) == {"Email Alice"}


def test_current_turn_shape_kept_for_inbox():
    assert agent._render_current_turn("", "user") == "<new_user_message>\n\n</new_user_message>"


def test_system_prompt_includes_core_memory(monkeypatch, tmp_path):
    from server.services.conversation import core_memory

    mem = core_memory.CoreMemory(tmp_path / "m.md")
    monkeypatch.setattr(core_memory, "get_core_memory", lambda: mem)
    prompt = agent.build_system_prompt()
    assert "<core_memory>" in prompt and "## About the user" in prompt
    assert "Straight Talk" in prompt and "Grouped Turns" in prompt
