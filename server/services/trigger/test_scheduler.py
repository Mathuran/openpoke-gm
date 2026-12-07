"""A trigger run updates the agent's card the same way a chat-driven run does."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from server.services.execution import results
from server.services.execution.directory import AgentDirectory
from server.services.trigger import scheduler as ts


@pytest.fixture
def scheduler(tmp_path, monkeypatch):
    d = AgentDirectory(tmp_path / "agents.db")
    d.touch_request("Daily digest", "send me a digest every morning")
    monkeypatch.setattr(results, "get_agent_directory", lambda: d)
    monkeypatch.setattr(
        results, "get_execution_agent_log_store", lambda: SimpleNamespace(iter_entries=lambda name: iter(()))
    )
    monkeypatch.setattr(results, "get_conversation_log", lambda: SimpleNamespace(iter_entries=lambda: iter(())))
    s = ts.TriggerScheduler()
    s._service = SimpleNamespace(
        schedule_next_occurrence=lambda *a, **k: calls.append("next"),
        record_failure=lambda *a, **k: calls.append("failure"),
        retry_or_fail=lambda *a, **k: calls.append("retry"),
    )
    calls: list[str] = []
    s.directory, s.calls = d, calls
    return s


def _trigger():
    return SimpleNamespace(
        id=1,
        agent_name="Daily digest",
        payload="do it",
        recurrence_rule=None,
        next_fire_at=None,
        timezone="UTC",
        start_time=None,
    )


def _patch_run(monkeypatch, result):
    async def execute_agent(self, name, instructions, request_id=None):
        return result

    monkeypatch.setattr(ts.ExecutionBatchManager, "execute_agent", execute_agent)


async def test_trigger_run_records_result_and_entities(scheduler, monkeypatch):
    _patch_run(
        monkeypatch,
        SimpleNamespace(
            success=True,
            response="Digest sent.\nALIASES: digest",
            error=None,
            tool_args=['{"recipient_email": "me@home.test", "subject": "Morning digest"}'],
        ),
    )
    await scheduler._execute_trigger(_trigger())
    card = scheduler.directory.get("Daily digest")
    assert card.summary == "Digest sent." and card.aliases == ["digest"]
    assert "me@home.test" in card.entities and "morning digest" in card.entities
    assert scheduler.calls == ["next"]


async def test_failed_trigger_run_does_not_touch_card(scheduler, monkeypatch):
    _patch_run(monkeypatch, SimpleNamespace(success=False, response="Execution failed", error="Timeout", tool_args=[]))
    await scheduler._execute_trigger(_trigger())
    assert scheduler.directory.get("Daily digest").summary == "" and scheduler.calls == ["failure", "retry"]


async def test_card_update_error_never_fails_the_trigger(scheduler, monkeypatch):
    _patch_run(monkeypatch, SimpleNamespace(success=True, response="ok", error=None, tool_args=[]))

    def boom(*a, **k):
        raise RuntimeError("db locked")

    monkeypatch.setattr(ts, "record_execution_result", boom)
    await scheduler._execute_trigger(_trigger())
    assert scheduler.calls == ["next"]
