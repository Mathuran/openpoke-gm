"""Working-set render: pins, top-K, cap, footer, likely match."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from server.agents.interaction_agent import agent
from server.services.execution.directory import AgentRecord

NOW = datetime(2026, 12, 3, tzinfo=UTC)


def records(n):
    recs = [
        AgentRecord(name=f"Agent {i}", description=f"task {i}", last_used_at=NOW - timedelta(hours=i)) for i in range(n)
    ]
    recs.append(
        AgentRecord(
            name="Email Alice",
            description="reply to alice@acme.test",
            aliases=["invoice"],
            last_used_at=NOW - timedelta(days=9),
        )
    )
    return recs


def test_top_k_and_footer():
    out = agent.render_working_set(records(30), "alice invoice", NOW)
    lines = [l for l in out.splitlines() if l.startswith("<agent ")]
    assert len(lines) == agent.WORKING_SET_K
    assert 'name="Email Alice"' in lines[0] and "9d ago" in lines[0]
    assert "23 other agents not shown" in out and "find_agents" in out


def test_pins_come_first_and_cap():
    pins = {f"Agent {i}" for i in range(10)}
    out = agent.render_working_set(records(30), "alice", NOW, pinned=pins)
    lines = [l for l in out.splitlines() if l.startswith("<agent ")]
    assert len(lines) == agent.WORKING_SET_CAP
    assert sum('pinned="true"' in l for l in lines) == agent.MAX_PINS


def test_twenty_pins_leave_ranked_slots():
    recs = records(30)
    results = ["Agent 25", "Agent 26"]
    in_flight = {f"Agent {i}" for i in range(20, 25)}
    triggered = {f"Agent {i}" for i in range(20)}
    pinned = agent.rank_pins(recs, results, in_flight, triggered)
    assert len(pinned) == 27
    assert pinned[:2] == ["Agent 25", "Agent 26"]  # results first (most recent first)
    assert pinned[2:7] == [f"Agent {i}" for i in range(20, 25)]  # then work in flight
    assert agent.rank_pins(recs, [], [], ["Agent 3", "gone"]) == ["Agent 3"]
    out = agent.render_working_set(recs, "alice invoice", NOW, pinned=pinned)
    lines = [l for l in out.splitlines() if l.startswith("<agent ")]
    pins = [l for l in lines if 'pinned="true"' in l]
    assert len(lines) == agent.WORKING_SET_CAP and len(pins) == agent.MAX_PINS
    assert len(lines) - len(pins) >= agent.MIN_RANKED_SLOTS
    shown = "".join(pins)
    assert all(f'"Agent {i}"' in shown for i in (25, 26, 20, 21, 22, 23, 24))  # results + in flight kept
    assert 'name="Email Alice"' in lines[agent.MAX_PINS]  # the turn's real match still shows


def test_small_directory_no_footer_and_likely():
    out = agent.render_working_set(records(2), "", NOW, likely="Email Alice", p_new=0.9)
    assert "not shown" not in out
    assert 'likely_match="true"' in out
    assert "<likely_new_agent>" in out


def test_likely_from_probability_gap_marks_close_cluster():
    recs = records(30)
    by = {r.name: r for r in recs}
    probs = [("Agent 3", 0.36), ("Agent 7", 0.33), ("Agent 9", 0.25), ("Agent 1", 0.02)]
    ranked = [(by[n], p) for n, p in probs]
    out = agent.render_working_set(recs, "x", NOW, ranked=ranked, p_new=0.04)
    marked = " ".join(l for l in out.splitlines() if 'likely_match="true"' in l)
    assert all(f'"{n}"' in marked for n in ("Agent 3", "Agent 7", "Agent 9")) and '"Agent 1"' not in marked
    assert "<likely_new_agent>" not in out
    # Clear leader: only it is marked. NEW leading alone: hint, no agent marked.
    out = agent.render_working_set(recs, "x", NOW, ranked=[(by["Agent 3"], 0.6), (by["Agent 7"], 0.2)], p_new=0.1)
    assert sum('likely_match="true"' in l for l in out.splitlines()) == 1
    out = agent.render_working_set(recs, "x", NOW, ranked=[(by["Agent 3"], 0.1)], p_new=0.7)
    assert 'likely_match="true"' not in out and "<likely_new_agent>" in out
    # Several names can be passed explicitly.
    out = agent.render_working_set(recs, "x", NOW, ranked=ranked, likely=["Agent 1", "Agent 3"])
    assert sum('likely_match="true"' in l for l in out.splitlines()) == 2


def test_named_in_batch():
    recs = records(3)
    assert agent._named_in(["[SUCCESS] Email Alice: done"], recs) == {"Email Alice"}


def test_current_turn_shape_kept_for_event_queue():
    assert agent._render_current_turn("", "user") == "<new_user_message>\n\n</new_user_message>"


def test_system_prompt_includes_core_memory(monkeypatch, tmp_path):
    from server.services.conversation import core_memory

    mem = core_memory.CoreMemory(tmp_path / "m.md")
    monkeypatch.setattr(core_memory, "get_core_memory", lambda: mem)
    prompt = agent.build_system_prompt()
    assert "<core_memory>" in prompt and "## About the user" in prompt
    assert "Straight Talk" in prompt and "Grouped Turns" in prompt


def test_ranked_overrides_order_pins_still_first():
    recs = records(30)
    ranked = [(agent_by(recs, "Agent 29"), 0.9), (agent_by(recs, "Agent 28"), 0.5)]
    out = agent.render_working_set(recs, "alice invoice", NOW, pinned={"Agent 5"}, ranked=ranked, likely="Agent 29")
    lines = [l for l in out.splitlines() if l.startswith("<agent ")]
    assert ["Agent 5" in lines[0], "Agent 29" in lines[1], "Agent 28" in lines[2]] == [True] * 3
    assert len(lines) == 3 and 'likely_match="true"' in lines[1]
    assert "28 other agents not shown" in out


def test_ranked_respects_k():
    recs = records(30)
    out = agent.render_working_set(recs, "", NOW, ranked=[(r, 0.1) for r in recs])
    assert sum(l.startswith("<agent ") for l in out.splitlines()) == agent.WORKING_SET_K


def test_prepare_uses_the_given_working_set(monkeypatch):
    def boom(*a, **k):
        raise AssertionError("should not render")

    monkeypatch.setattr(agent, "_current_working_set", boom)
    msg = agent.prepare_message_with_history("", "", working_set='<agent name="X" />')
    assert '<active_agents>\n<agent name="X" />\n</active_agents>' in msg[0]["content"]
    assert msg[0]["content"].endswith("<new_user_message>\n\n</new_user_message>")


def test_working_set_inputs_and_default_render(monkeypatch, tmp_path):
    from server.services.execution.directory import AgentDirectory

    d = AgentDirectory(tmp_path / "a.db")
    d.touch_request("Old", "x", now=NOW - timedelta(days=400))
    d.touch_request("Email Alice", "reply to alice@acme.test")
    monkeypatch.setattr(agent, "get_agent_directory", lambda: d)
    monkeypatch.setattr(agent, "_agents_with_triggers", set)
    monkeypatch.setattr(agent, "_pending_agents", lambda: {"Email Alice"})
    monkeypatch.setattr(agent, "_turn_context", lambda t: ("alice " + t, [t]))
    active, query, now, pinned = agent.working_set_inputs("hi")
    assert [r.name for r in active] == ["Email Alice"]  # Old archived by the sweep
    assert query == "alice hi" and pinned == ["Email Alice"]
    assert agent._current_working_set("hi") == agent.render_working_set(active, query, now, pinned)
    d.clear()
    assert agent._current_working_set("hi") == "None"


def agent_by(recs, name):
    return next(r for r in recs if r.name == name)


def test_agents_with_triggers_is_one_query_for_all_agents(monkeypatch, tmp_path):
    from server.services.execution.directory import AgentDirectory
    from server.services.triggers.service import TriggerService
    from server.services.triggers.store import TriggerStore

    d = AgentDirectory(tmp_path / "a.db")
    for i in range(30):
        d.touch_request(f"Agent {i}", f"task {i}")
    d.touch_request("Archived with trigger", "old")
    d.archive_idle(NOW + timedelta(days=400), 14, keep={f"Agent {i}" for i in range(30)})
    store = TriggerStore(tmp_path / "t.db")
    service = TriggerService(store)
    service.create_trigger(agent_name="Agent 3", payload="p", recurrence_rule="FREQ=DAILY")
    service.create_trigger(agent_name="Agent 3", payload="again", recurrence_rule="FREQ=DAILY")
    service.create_trigger(agent_name="Agent 7", payload="p", recurrence_rule="FREQ=DAILY")
    service.create_trigger(agent_name="Agent 9", payload="p", recurrence_rule="FREQ=DAILY", status="paused")
    service.create_trigger(agent_name="Archived with trigger", payload="p", recurrence_rule="FREQ=DAILY")
    monkeypatch.setattr(agent, "get_agent_directory", lambda: d)
    monkeypatch.setattr("server.services.triggers.get_trigger_service", lambda: service)

    queries = []
    real = store._connect

    def counting():
        conn = real()
        conn.set_trace_callback(lambda sql: queries.append(sql) if sql.lstrip().upper().startswith("SELECT") else None)
        return conn

    monkeypatch.setattr(store, "_connect", counting)
    assert agent._agents_with_triggers() == {
        "Agent 3",
        "Agent 7",
    }  # active only; archived agent is not in the working set
    assert len(queries) == 1


def test_strong_archived_match_is_recalled_and_marked():
    active = [AgentRecord(name=f"Agent {i}", description=f"task {i}", last_used_at=NOW) for i in range(5)]
    old = AgentRecord(
        name="Contract Iris Lima",
        description="handle the contract for Iris in Lima",
        entities=["iris@lima.test"],
        aliases=["contract"],
        status="archived",
        last_used_at=NOW - timedelta(days=60),
    )
    other = AgentRecord(
        name="Gym Bob", description="gym membership for bob", status="archived", last_used_at=NOW - timedelta(days=60)
    )
    recalled = agent.recall_archived([*active, old, other], active, "any news on the contract with Iris in Lima?", NOW)
    assert [r.name for r in recalled] == ["Contract Iris Lima"]
    out = agent.render_working_set([*active, *recalled], "contract Iris Lima", NOW)
    assert 'name="Contract Iris Lima"' in out and 'archived="true"' in out
    # small talk matches nothing strongly: no archived agent comes back
    assert agent.recall_archived([*active, old, other], active, "hey how are you", NOW) == []
