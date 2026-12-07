"""The execution agents feed the avatar: one run per stretch of work, a pose per LLM and tool call."""

from __future__ import annotations

import asyncio
from typing import cast

import pytest

from server import wire
from server.agents.execution_agent import batch_manager as bm
from server.agents.execution_agent.agent import ExecutionAgent
from server.agents.execution_agent.batch_manager import ExecutionBatchManager
from server.agents.execution_agent.runtime import ExecutionAgentRuntime, ExecutionResult
from server.services import avatar
from server.services.avatar import AvatarBus


@pytest.fixture
def bus():
    bus = AvatarBus()
    avatar.set_avatar_bus(bus)
    yield bus
    avatar.set_avatar_bus(None)


def types(bus):
    return [e.type for e in bus.events_after(0)]


def manager_with(monkeypatch, outcomes):
    """A manager whose agents finish when their gate opens, with the success/failure in ``outcomes``."""

    gates: dict[str, asyncio.Event] = {}

    class FakeRuntime:
        def __init__(self, agent_name):
            self.agent_name = agent_name
            self.changes = []
            self.in_flight = None

        async def execute(self, instructions):
            await gates.setdefault(instructions, asyncio.Event()).wait()
            ok = outcomes.get(instructions, True)
            return ExecutionResult(
                agent_name=self.agent_name, success=ok, response="done" if ok else "no", error=None if ok else "x"
            )

    async def dispatch(manager, payload, agents=()):
        pass

    monkeypatch.setattr(bm, "ExecutionAgentRuntime", FakeRuntime)
    monkeypatch.setattr(ExecutionBatchManager, "_dispatch_to_interaction_agent", dispatch)
    return ExecutionBatchManager(), gates


async def open_gate(gates, name):
    gates.setdefault(name, asyncio.Event()).set()
    await asyncio.sleep(0.01)


async def test_two_overlapping_executions_are_one_run(bus, monkeypatch):
    manager, gates = manager_with(monkeypatch, {})
    a = asyncio.create_task(manager.execute_agent("Email Alice", "a"))
    b = asyncio.create_task(manager.execute_agent("Email Bob", "b"))
    await asyncio.sleep(0.01)
    assert types(bus) == ["run_started"]
    await open_gate(gates, "a")
    assert types(bus) == ["run_started"]
    await open_gate(gates, "b")
    await asyncio.gather(a, b)
    assert types(bus) == ["run_started", "run_finished"]


async def test_a_failed_execution_ends_the_run_with_error(bus, monkeypatch):
    manager, gates = manager_with(monkeypatch, {"a": False})
    task = asyncio.create_task(manager.execute_agent("Email Alice", "a"))
    await open_gate(gates, "a")
    await task
    assert types(bus) == ["run_started", "error"]


async def test_a_timeout_ends_the_run_with_error(bus, monkeypatch):
    manager, _ = manager_with(monkeypatch, {})
    manager.timeout_seconds = 0.01
    await manager.execute_agent("Email Alice", "never opens")
    assert types(bus) == ["run_started", "error"]


async def test_an_execution_replaced_by_a_correction_is_not_an_error(bus, monkeypatch):
    manager, gates = manager_with(monkeypatch, {})
    first = asyncio.create_task(manager.execute_agent("Email Alice", "old"))
    await asyncio.sleep(0.01)
    second = asyncio.create_task(manager.execute_agent("Email Alice", "new", replaces_running=True))
    await asyncio.sleep(0.01)
    await open_gate(gates, "new")
    await asyncio.gather(first, second)
    assert types(bus) == ["run_started", "run_finished"]


async def test_a_broken_avatar_never_breaks_the_work(monkeypatch):
    class Broken(AvatarBus):
        @staticmethod
        def _deliver(queue, event):
            raise RuntimeError("avatar is down")

    broken = Broken()
    avatar.set_avatar_bus(broken)
    broken.subscribe().__enter__()  # a live stream, so delivery is attempted
    try:
        manager, gates = manager_with(monkeypatch, {})
        task = asyncio.create_task(manager.execute_agent("Email Alice", "a"))
        await open_gate(gates, "a")
        assert (await task).success
    finally:
        avatar.set_avatar_bus(None)


class FakeAgent:
    name = "Email Alice"

    def build_system_prompt_with_history(self):
        return "system"

    def record_tool_execution(self, *a):
        pass

    def record_response(self, *a):
        pass


def runtime_that(monkeypatch, replies):
    runtime = object.__new__(ExecutionAgentRuntime)
    runtime.agent, runtime.changes, runtime.tool_schemas = cast(ExecutionAgent, FakeAgent()), [], []
    queue = list(replies)

    async def llm(system, messages, with_tools):
        return {"choices": [{"message": queue.pop(0)}]}

    async def run_tool(name, args):
        return True, {"ok": True}

    monkeypatch.setattr(runtime, "_make_llm_call", llm)
    monkeypatch.setattr(runtime, "_execute_tool", run_tool)
    return runtime


def call(name):
    return {"id": "c1", "type": "function", "function": {"name": name, "arguments": "{}"}}


async def test_each_llm_call_and_tool_call_is_an_event_without_arguments_or_mail(bus, monkeypatch):
    runtime = runtime_that(
        monkeypatch,
        [{"content": "", "tool_calls": [call(wire.SEARCH_EMAIL)]}, {"content": "Found it."}],
    )
    result = await runtime.execute("find the invoice")
    assert result.success
    assert types(bus) == ["thinking", "tool_started", "tool_finished", "thinking"]
    started = bus.events_after(0)[1]
    assert started.tool == wire.SEARCH_EMAIL and started.label == "Searching your inbox…"
    assert all(e.text is None for e in bus.events_after(0))  # nothing from the mail or the reply
