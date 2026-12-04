from types import SimpleNamespace

import pytest

from server.agents.interaction_agent import runtime as rt
from server.services.conversation.inbox import InboundEvent


class FakeLog:
    def __init__(self):
        self.entries = []

    def record_user_message(self, t):
        self.entries.append(("user", t))

    def record_agent_message(self, t):
        self.entries.append(("agent", t))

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
