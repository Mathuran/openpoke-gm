from types import SimpleNamespace

import pytest

from server.agents.interaction_agent import runtime as rt
from server.services.conversation.inbox import InboundEvent


class FakeLog:
    def __init__(self):
        self.entries = []
        self.sources = []

    def record_user_message(self, t):
        self.entries.append(("user", t))

    def record_agent_message(self, t, source=None):
        self.entries.append(("agent", t))
        self.sources.append(source)

    def record_reply(self, t):
        self.entries.append(("reply", t))

    def load_transcript(self):
        return ""


def _tool_call(name, args="{}"):
    return {"id": "c1", "type": "function", "function": {"name": name, "arguments": args}}


@pytest.fixture
def runtime(monkeypatch):
    r = rt.InteractionAgentRuntime.__new__(rt.InteractionAgentRuntime)
    r.model = "m"
    r.api_key = "k"
    r.settings = SimpleNamespace(summarization_enabled=False)
    r.conversation_log = FakeLog()
    r.working_memory_log = None
    r.tool_schemas = []
    monkeypatch.setattr(rt, "build_system_prompt", lambda: "sys")
    monkeypatch.setattr(
        rt,
        "prepare_message_with_history",
        lambda text, transcript, message_type="user": [
            {"role": "user", "content": f"<history/>\n\n<new_user_message>\n{text}\n</new_user_message>"}
        ],
    )
    monkeypatch.setattr(
        rt, "handle_tool_call", lambda name, args: rt.ToolResult(success=True, payload="ok")
    )
    return r


async def test_steering_message_is_seen_before_next_llm_call(runtime, monkeypatch):
    seen = []
    replies = iter(
        [
            {"choices": [{"message": {"content": "", "tool_calls": [_tool_call("noop")]}}]},
            {"choices": [{"message": {"content": "Emailing Sarah."}}]},
        ]
    )

    async def fake_llm(system_prompt, messages):
        seen.append([m["content"] for m in messages if m["role"] == "user"])
        return next(replies)

    runtime._make_llm_call = fake_llm
    pending = [[InboundEvent(kind="user", text="no wait, it's Sarah")]]
    summary = await runtime._run_interaction_loop(
        "sys", [{"role": "user", "content": "email Sam"}], steer=lambda: pending.pop() if pending else []
    )
    assert len(seen[0]) == 1
    assert "no wait, it's Sarah" in seen[1][-1]
    assert "<new_user_message>" in seen[1][-1]
    assert summary.last_assistant_text == "Emailing Sarah."
    assert ("user", "no wait, it's Sarah") in runtime.conversation_log.entries


async def test_handle_events_renders_grouped_blocks(runtime, monkeypatch):
    captured = {}

    async def fake_llm(system_prompt, messages):
        captured["content"] = messages[0]["content"]
        return {"choices": [{"message": {"content": "done"}}]}

    runtime._make_llm_call = fake_llm
    import server.services.conversation.inbox as inbox_mod

    monkeypatch.setattr(inbox_mod, "drain_user_events", lambda: [])
    events = [
        InboundEvent(kind="agent", text="[SUCCESS] A: sent"),
        InboundEvent(kind="trigger", text="[SUCCESS] B: reminded"),
        InboundEvent(kind="user", text="thanks"),
    ]
    result = await runtime.handle_events(events)
    c = captured["content"]
    assert result.success and result.response == "done"
    assert c.count("<new_agent_message") == 2
    assert 'source="trigger"' in c
    assert c.rstrip().endswith("thanks\n</new_user_message>")
    assert "<new_user_message>\n\n</new_user_message>" not in c
    assert runtime.conversation_log.entries[:3] == [
        ("agent", "[SUCCESS] A: sent"),
        ("agent", "[SUCCESS] B: reminded"),
        ("user", "thanks"),
    ]
    assert runtime.conversation_log.sources[:2] == ["agent", "trigger"]  # event.kind reaches the log


# ---- async Jev working set --------------------------------------------------
from datetime import datetime, timedelta, timezone

from server.agents.interaction_agent import agent as agent_mod
from server.services.execution import ranker
from server.services.execution.directory import AgentRecord

NOW = datetime(2026, 12, 4, tzinfo=timezone.utc)


def _rec(name, desc):
    return AgentRecord(name=name, description=desc, created_at=NOW - timedelta(days=1), last_used_at=NOW - timedelta(days=1))


@pytest.fixture
def hooks(monkeypatch):
    """Stand-in for the agent.py hooks requested from the directory session."""
    recs = [_rec("Email Alice", "email alice about the invoice"), _rec("Flights", "book flights to paris"), _rec("Rent", "pay rent reminder")]
    seen = {}

    def working_set_inputs(latest_text):
        return recs, "invoice " + latest_text, NOW, set()

    def render_working_set(active, query, now, pinned=(), likely=None, p_new=None, ranked=None):
        seen.update(ranked=[r.name for r, _ in ranked] if ranked else None, likely=likely, p_new=p_new)
        return "RENDERED"

    def prepare(latest_text, transcript, message_type="user", active_agents=None):
        seen["active_agents"] = active_agents
        return [{"role": "user", "content": f"<active_agents>{active_agents}</active_agents>\n\n<new_user_message>\n\n</new_user_message>"}]

    monkeypatch.setattr(agent_mod, "working_set_inputs", working_set_inputs, raising=False)
    monkeypatch.setattr(agent_mod, "render_working_set", render_working_set)
    monkeypatch.setattr(rt, "prepare_message_with_history", prepare)
    return seen


async def test_jev_order_and_likely_match_reach_render(hooks, monkeypatch):
    async def choose(state, instructions, options):
        return {"Rent": 0.85, "Email Alice": 0.1, "Flights": 0.0, "NEW": 0.05}

    monkeypatch.setattr(ranker.jev, "available", lambda: True)
    monkeypatch.setattr(ranker.jev, "choose", choose)
    out = await rt.render_jev_working_set("x")
    assert out == "RENDERED"
    assert hooks["ranked"][0] == "Rent"
    assert hooks["likely"] == ["Rent"] and hooks["p_new"] == pytest.approx(0.05)


async def test_jev_none_falls_back_to_bm25_order(hooks, monkeypatch):
    async def choose(state, instructions, options):
        return None

    monkeypatch.setattr(ranker.jev, "available", lambda: True)
    monkeypatch.setattr(ranker.jev, "choose", choose)
    await rt.render_jev_working_set("x")
    assert hooks["ranked"][0] == "Email Alice"  # BM25 on "invoice"
    assert hooks["likely"] is None and hooks["p_new"] is None


async def test_handle_events_passes_jev_block_into_prompt(runtime, hooks, monkeypatch):
    monkeypatch.setattr(ranker.jev, "available", lambda: False)
    import server.services.conversation.inbox as inbox_mod

    monkeypatch.setattr(inbox_mod, "drain_user_events", lambda: [])
    captured = {}

    async def fake_llm(system_prompt, messages):
        captured["c"] = messages[0]["content"]
        return {"choices": [{"message": {"content": "ok"}}]}

    runtime._make_llm_call = fake_llm
    await runtime.handle_events([InboundEvent(kind="user", text="hi")])
    assert hooks["active_agents"] == "RENDERED"
    assert "<active_agents>RENDERED</active_agents>" in captured["c"]


def test_without_hooks_runtime_uses_sync_render(monkeypatch):
    monkeypatch.delattr(agent_mod, "working_set_inputs", raising=False)
    assert rt.jev_hooks_available() is False


async def test_decisive_bm25_skips_jev_and_marks_the_leader(hooks, monkeypatch):
    called = []

    async def choose(state, instructions, options):
        called.append(1)
        return {"Rent": 0.9, "NEW": 0.1}

    monkeypatch.setattr(ranker.jev, "available", lambda: True)
    monkeypatch.setattr(ranker.jev, "choose", choose)
    monkeypatch.setattr(ranker, "bm25_decisive", lambda first: True)
    await rt.render_jev_working_set("x")
    assert called == []
    assert hooks["likely"] == [hooks["ranked"][0]] and hooks["p_new"] is None


async def test_no_steering_into_the_last_iteration(runtime):
    calls = {"steer": 0, "llm": 0}

    async def always_tool(system_prompt, messages):
        calls["llm"] += 1
        return {"choices": [{"message": {"content": "", "tool_calls": [_tool_call("noop")]}}]}

    def steer():
        calls["steer"] += 1
        return []

    runtime._make_llm_call = always_tool
    with pytest.raises(RuntimeError):
        await runtime._run_interaction_loop("sys", [{"role": "user", "content": "x"}], steer=steer)
    n = rt.InteractionAgentRuntime.MAX_TOOL_ITERATIONS
    assert calls["llm"] == n
    assert calls["steer"] == n - 2  # not before the first call, not before the last


async def test_failed_turn_requeues_steered_messages_once(runtime, monkeypatch):
    import server.services.conversation.inbox as inbox_mod

    steered = [[InboundEvent(kind="user", text="no wait, it's Sarah")]]
    monkeypatch.setattr(inbox_mod, "drain_user_events", lambda: steered.pop() if steered else [])
    requeued = []

    async def fake_requeue(events):
        requeued.extend(events)
        return []

    monkeypatch.setattr(inbox_mod, "requeue", fake_requeue)
    replies = iter([{"choices": [{"message": {"content": "", "tool_calls": [_tool_call("noop")]}}]}])

    async def flaky_llm(system_prompt, messages):
        try:
            return next(replies)
        except StopIteration:
            raise RuntimeError("provider down")

    runtime._make_llm_call = flaky_llm
    result = await runtime.handle_events([InboundEvent(kind="user", text="email Sam")])
    assert not result.success
    assert [e.text for e in requeued] == ["no wait, it's Sarah"]
    assert requeued[0].recorded  # logged once already; the retry won't log it again
    before = list(runtime.conversation_log.entries)
    runtime._record_inbound(requeued[0])
    assert runtime.conversation_log.entries == before


async def test_same_user_message_twice_in_a_turn_is_sent_once(runtime, monkeypatch):
    # Seen live: after update_memory the model re-sent its confirmation on the next iteration.
    sent = []

    def handle(name, args):
        if name == "send_message_to_user":
            sent.append(args["message"])
            return rt.ToolResult(success=True, payload="ok", user_message=args["message"])
        return rt.ToolResult(success=True, payload="ok")

    monkeypatch.setattr(rt, "handle_tool_call", handle)
    msg = '{"message": "got it, dropped the 10am rule."}'
    replies = iter(
        [
            {"choices": [{"message": {"content": "", "tool_calls": [_tool_call("update_memory"), _tool_call("send_message_to_user", msg)]}}]},
            {"choices": [{"message": {"content": "", "tool_calls": [_tool_call("send_message_to_user", '{"message": "Got it,  dropped the 10am rule."}')]}}]},
            {"choices": [{"message": {"content": "", "tool_calls": [_tool_call("send_message_to_user", '{"message": "and one more thing"}')]}}]},
            {"choices": [{"message": {"content": "done"}}]},
        ]
    )

    async def fake_llm(system_prompt, messages):
        return next(replies)

    runtime._make_llm_call = fake_llm
    summary = await runtime._run_interaction_loop("sys", [{"role": "user", "content": "forget the 10am rule"}])
    assert sent == ["got it, dropped the 10am rule.", "and one more thing"]
    assert summary.user_messages == sent
