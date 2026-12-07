import pytest

from server.openrouter_client import client as oc


@pytest.fixture
def captured(monkeypatch):
    sent = {}

    async def fake_post(url, payload, api_key):
        sent["payload"] = payload
        return {"choices": [{"message": {"content": "ok"}}]}

    monkeypatch.setattr(oc, "_post_chat_completion", fake_post)
    monkeypatch.delenv("OPENPOKE_PROMPT_CACHE", raising=False)
    return sent


async def test_anthropic_requests_turn_on_prompt_caching(captured):
    await oc.request_chat_completion(
        model="anthropic/claude-haiku-5.5",
        messages=[{"role": "user", "content": "hi"}],
        system="fixed prompt",
    )
    payload = captured["payload"]
    assert payload["cache_control"] == {"type": "ephemeral"}
    system = payload["messages"][0]
    assert system["role"] == "system"
    assert system["content"] == [{"type": "text", "text": "fixed prompt", "cache_control": {"type": "ephemeral"}}]
    assert payload["messages"][1] == {"role": "user", "content": "hi"}


async def test_other_models_and_opt_out_send_plain_prompts(captured, monkeypatch):
    await oc.request_chat_completion(model="openai/gpt-x", messages=[], system="s")
    assert "cache_control" not in captured["payload"]
    assert captured["payload"]["messages"][0]["content"] == "s"

    monkeypatch.setenv("OPENPOKE_PROMPT_CACHE", "off")
    await oc.request_chat_completion(model="anthropic/claude-haiku-5.5", messages=[], system="s")
    assert "cache_control" not in captured["payload"]
    assert captured["payload"]["messages"][0]["content"] == "s"


def test_interaction_prompt_is_ordered_stable_to_volatile():
    from server.agents.interaction_agent.agent import prepare_message_with_history

    content = prepare_message_with_history("new event", "old history", working_set="<agent name='A'/>")[0]["content"]
    assert content.index("<conversation_history>") < content.index("<working_set>")
    assert content.index("<working_set>") < content.index("<new_user_message>")


async def test_system_prompt_is_built_once_per_turn(monkeypatch):
    """Memory edits mid-loop don't change this turn's prefix (they apply next turn)."""

    from types import SimpleNamespace

    from server.agents.interaction_agent import runtime as rt

    r = rt.InteractionAgentRuntime.__new__(rt.InteractionAgentRuntime)
    r.model, r.api_key, r.tool_schemas = "m", "k", []
    r.settings = SimpleNamespace(summarization_enabled=False)
    seen = []
    replies = iter(
        [
            {
                "choices": [
                    {
                        "message": {
                            "content": "",
                            "tool_calls": [
                                {"id": "c", "type": "function", "function": {"name": "noop", "arguments": "{}"}}
                            ],
                        }
                    }
                ]
            },
            {"choices": [{"message": {"content": "done"}}]},
        ]
    )

    async def fake_llm(system_prompt, messages):
        seen.append(system_prompt)
        return next(replies)

    r._make_llm_call = fake_llm
    monkeypatch.setattr(rt, "handle_tool_call", lambda n, a: rt.ToolResult(success=True, payload="ok"))
    await r._run_interaction_loop("SYS v1", [{"role": "user", "content": "x"}])
    assert seen == ["SYS v1", "SYS v1"]


async def test_system_tail_follows_the_breakpoint_and_joins_the_prompt_when_caching_is_off(captured, monkeypatch):
    await oc.request_chat_completion(
        model="anthropic/claude-haiku-5.5", messages=[], system="shared head", system_tail=" own tail"
    )
    assert captured["payload"]["messages"][0]["content"] == [
        {"type": "text", "text": "shared head", "cache_control": {"type": "ephemeral"}},
        {"type": "text", "text": " own tail"},  # no breakpoint here: only the shared head is cached across callers
    ]
    await oc.request_chat_completion(model="openai/gpt-x", messages=[], system="shared head", system_tail=" own tail")
    assert captured["payload"]["messages"][0]["content"] == "shared head own tail"
