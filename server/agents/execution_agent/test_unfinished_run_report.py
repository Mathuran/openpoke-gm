"""A run that times out or crashes after it changed something must say so (review S3-01).

The real batch manager and the real execution runtime (tool loop, change bookkeeping, the real `gmail_send_draft` tool)
run here; faked are the LLM (scripted), Composio and the event queue. The text queued for the interaction agent is what
decides whether the assistant tells the user "it failed" about an email that really went out.
"""

from __future__ import annotations

import asyncio
import json
import time
from types import SimpleNamespace
from typing import Any

import pytest

from server.agents.execution_agent import batch_manager as bm
from server.agents.execution_agent import runtime as rt
from server.agents.execution_agent.tools import gmail as gmail_tools
from server.services.conversation import event_queue

AGENT = "Email Alice"
INSTRUCTIONS = "send draft d1 (the user confirmed it)"
SEND_CALL = {
    "choices": [
        {
            "message": {
                "content": "Sending the confirmed draft.",
                "tool_calls": [
                    {
                        "id": "c1",
                        "type": "function",
                        "function": {"name": "gmail_send_draft", "arguments": json.dumps({"draft_id": "d1"})},
                    }
                ],
            }
        }
    ]
}


class Env:
    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.script: list[Any] = []  # per LLM call: a response dict, an Exception, or "hang"
        self.sent: list[str] = []  # what really reached "Gmail"
        self.queued: list[str] = []  # what the interaction agent was told
        self.runtimes: list[rt.ExecutionAgentRuntime] = []
        self.send_delay_s = 0.0
        env = self

        monkeypatch.setattr(
            rt, "get_settings", lambda: SimpleNamespace(openrouter_api_key="key", execution_agent_model="fake/model")
        )

        async def fake_llm(**kwargs: Any) -> Any:
            step = env.script.pop(0)
            if step == "hang":
                await asyncio.sleep(3600)
            if isinstance(step, Exception):
                raise step
            return step

        def record_composio_call(
            tool_name: str, user_id: str, arguments: dict[str, Any] | None = None
        ) -> dict[str, Any]:
            if env.send_delay_s:
                time.sleep(env.send_delay_s)  # runs in a worker thread, which a timeout cannot stop
            env.sent.append(tool_name)
            return {"successful": True, "data": {"id": "sent-1"}}

        class SpyRuntime(rt.ExecutionAgentRuntime):
            def __init__(self, agent_name: str) -> None:
                super().__init__(agent_name)
                env.runtimes.append(self)

        async def submit(event: Any) -> None:
            env.queued.append(event.text)

        monkeypatch.setattr(rt, "request_chat_completion", fake_llm)
        monkeypatch.setattr(gmail_tools, "execute_gmail_tool", record_composio_call)
        monkeypatch.setattr(gmail_tools, "get_active_gmail_user_id", lambda: "user")
        monkeypatch.setattr(bm, "ExecutionAgentRuntime", SpyRuntime)
        monkeypatch.setattr(event_queue, "submit", submit)


@pytest.fixture
def env(monkeypatch: pytest.MonkeyPatch) -> Env:
    return Env(monkeypatch)


async def test_a_crash_after_a_send_says_the_email_went_out(env: Env) -> None:
    env.script = [SEND_CALL, RuntimeError("OpenRouter 502 bad gateway")]

    await bm.ExecutionBatchManager(timeout_seconds=5).execute_agent(AGENT, INSTRUCTIONS)

    assert env.sent == ["GMAIL_SEND_DRAFT"]
    [text] = env.queued
    assert text.startswith("[FAILED]") and "502 bad gateway" in text
    assert "had already: sent an email" in text


async def test_a_timeout_after_a_send_says_the_email_went_out(env: Env) -> None:
    env.script = [SEND_CALL, "hang"]

    await bm.ExecutionBatchManager(timeout_seconds=0.4).execute_agent(AGENT, INSTRUCTIONS)

    [text] = env.queued
    assert "timed out" in text and "had already: sent an email" in text
    # the agent's own history says it too, so a later request to this agent can see it
    assert "sent an email" in env.runtimes[-1].agent.build_system_prompt_with_history()


async def test_a_timeout_in_the_middle_of_a_send_says_it_may_still_go_through(env: Env) -> None:
    env.send_delay_s = 0.8  # Composio is slow: the send finishes after the time limit
    env.script = [SEND_CALL, "hang"]

    await bm.ExecutionBatchManager(timeout_seconds=0.3).execute_agent(AGENT, INSTRUCTIONS)

    [text] = env.queued
    assert "timed out" in text
    assert "still in progress" in text and "may yet complete: sent an email" in text
    await asyncio.sleep(1.0)
    assert env.sent == ["GMAIL_SEND_DRAFT"]  # it did go through, as the report warned


async def test_a_run_that_changed_nothing_reports_the_bare_cause(env: Env) -> None:
    env.script = [RuntimeError("boom")]

    await bm.ExecutionBatchManager(timeout_seconds=5).execute_agent(AGENT, "look something up")

    [text] = env.queued
    assert "Failed to complete task: boom" in text
    assert "already" not in text and "in progress" not in text


async def test_a_run_that_is_replaced_still_reports_its_send(env: Env) -> None:
    """The stopped path already did this; it must keep working."""
    env.script = [SEND_CALL, "hang"]
    manager = bm.ExecutionBatchManager(timeout_seconds=5)
    task = asyncio.create_task(manager.execute_agent(AGENT, INSTRUCTIONS))
    await asyncio.sleep(0.3)
    manager.cancel_agent(AGENT)
    await task

    assert "sent an email" in env.queued[0]
