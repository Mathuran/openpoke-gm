import asyncio

import pytest

from server.agents.execution_agent import batch_manager as bm
from server.agents.execution_agent.batch_manager import ExecutionBatchManager
from server.agents.execution_agent.runtime import ExecutionResult
from server.utils.turn_context import turn_scope


def test_batch_payload_hides_aliases_line_from_interaction_agent():
    manager = ExecutionBatchManager()
    payload = manager._format_batch_payload(
        [
            ExecutionResult(
                agent_name="Email Alice",
                success=True,
                response="Sent the invoice to Alice.\nALIASES: alice, invoice, billing",
            ),
            ExecutionResult(agent_name="Only Aliases", success=True, response="ALIASES: x, y"),
        ]
    )
    assert "ALIASES" not in payload
    assert "[SUCCESS] Email Alice: Sent the invoice to Alice." in payload
    assert "[SUCCESS] Only Aliases: (no response provided)" in payload


class Helpers:
    """Fake execution agents that finish only when the test says so."""

    def __init__(self, monkeypatch):
        self.gates = {}
        self.changes = {}
        self.delivered = []
        self.tasks = []
        helpers = self

        class FakeRuntime:
            def __init__(self, agent_name):
                self.agent_name = agent_name
                self.changes = []

            async def execute(self, instructions):
                self.changes.extend(helpers.changes.get(instructions, []))
                gate = helpers.gates.setdefault(instructions, asyncio.Event())
                await gate.wait()
                return ExecutionResult(agent_name=self.agent_name, success=True, response=instructions)

        async def dispatch(manager, payload, agents=()):
            helpers.delivered.append(payload.splitlines())

        monkeypatch.setattr(bm, "ExecutionAgentRuntime", FakeRuntime)
        monkeypatch.setattr(ExecutionBatchManager, "_dispatch_to_interaction_agent", dispatch)
        self.manager = ExecutionBatchManager()

    async def start(self, agent, instructions, **flags):
        task = asyncio.create_task(self.manager.execute_agent(agent, instructions, **flags))
        self.tasks.append(task)
        await asyncio.sleep(0.01)
        return task

    async def finish(self, instructions):
        self.gates.setdefault(instructions, asyncio.Event()).set()
        await asyncio.sleep(0.01)


@pytest.fixture
def helpers(monkeypatch):
    return Helpers(monkeypatch)


async def test_calls_from_one_turn_are_answered_together(helpers):
    with turn_scope():
        await helpers.start("A", "a")
        await helpers.start("B", "b")
    await helpers.finish("a")
    assert helpers.delivered == []
    await helpers.finish("b")
    assert helpers.delivered == [["[SUCCESS] A: a", "[SUCCESS] B: b"]]


async def test_a_later_turn_is_answered_on_its_own(helpers):
    with turn_scope():
        await helpers.start("Draft", "slow")
    with turn_scope():
        await helpers.start("Dentist", "quick")
    await helpers.finish("quick")
    assert helpers.delivered == [["[SUCCESS] Dentist: quick"]]
    await helpers.finish("slow")
    assert helpers.delivered[1] == ["[SUCCESS] Draft: slow"]


async def test_separate_calls_in_one_turn_are_answered_as_they_finish(helpers):
    with turn_scope():
        await helpers.start("Draft", "slow", separate=True)
        await helpers.start("Dentist", "quick", separate=True)
    await helpers.finish("quick")
    assert helpers.delivered == [["[SUCCESS] Dentist: quick"]]


async def test_an_addition_to_a_working_agent_joins_its_answer(helpers):
    with turn_scope():
        await helpers.start("Meetings", "tuesday")
    with turn_scope():
        await helpers.start("Meetings", "wednesday")
    await helpers.finish("tuesday")
    assert helpers.delivered == []
    await helpers.finish("wednesday")
    assert helpers.delivered == [["[SUCCESS] Meetings: tuesday", "[SUCCESS] Meetings: wednesday"]]


async def test_a_replaced_run_is_dropped_and_its_batch_waits_for_the_new_one(helpers):
    with turn_scope():
        await helpers.start("Contacts", "address")
        old = await helpers.start("Draft", "thursday")
    await helpers.finish("address")
    with turn_scope():
        await helpers.start("Draft", "friday", replaces_running=True)
    assert old.result().cancelled
    assert helpers.delivered == []  # the address result still waits for the redone draft
    await helpers.finish("friday")
    assert helpers.delivered == [["[SUCCESS] Contacts: address", "[SUCCESS] Draft: friday"]]


async def test_stopping_reports_only_what_was_already_changed(helpers):
    helpers.changes["send"] = ["sent an email"]
    await helpers.start("Quiet", "search")
    assert helpers.manager.cancel_agent("Quiet")
    await asyncio.sleep(0.01)
    assert helpers.delivered == []

    await helpers.start("Mail", "send")
    helpers.manager.cancel_agent("Mail")
    await asyncio.sleep(0.01)
    assert helpers.delivered == [
        ["[STOPPED] Mail: Stopped: replaced by a newer request. Before stopping it had already: sent an email."]
    ]
    assert helpers.manager.get_pending_executions() == []
    assert helpers.manager.cancel_agent("Mail") is None


async def test_a_shutdown_cancel_is_not_swallowed(helpers):
    task = await helpers.start("A", "a")
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
