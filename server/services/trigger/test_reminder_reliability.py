"""A reminder must fire, be retried, or say that it failed; it must never silently stop (review S4-01, S4-02, S4-06, S4-13).

Each test states the behaviour the product needs; they failed before the fixes (docs/review/units/04-triggers-directory-ranker.md).
"""

from __future__ import annotations

import asyncio
import sqlite3
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest

from server.services.execution import results
from server.services.execution.directory import AgentDirectory
from server.services.trigger import scheduler as ts
from server.services.trigger.records import TriggerRecord
from server.services.trigger.service import ONE_SHOT_RETRY_DELAYS, TriggerService
from server.services.trigger.store import TriggerStore
from server.services.trigger.utils import normalize_status


@pytest.fixture
def service(tmp_path: Path) -> TriggerService:
    return TriggerService(TriggerStore(tmp_path / "triggers.db"))


@pytest.fixture(autouse=True)
def card_doubles(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    directory = AgentDirectory(tmp_path / "agents.db")
    monkeypatch.setattr(results, "get_agent_directory", lambda: directory)
    monkeypatch.setattr(
        results, "get_execution_agent_log_store", lambda: SimpleNamespace(iter_entries=lambda name: iter(()))
    )
    monkeypatch.setattr(results, "get_conversation_log", lambda: SimpleNamespace(iter_entries=lambda: iter(())))


def _due_one_shot(service: TriggerService, agent: str = "A") -> int:
    start = (datetime.now(UTC) - timedelta(seconds=1)).isoformat()
    return service.create_trigger(agent_name=agent, payload="call the dentist", start_time=start).id


def _fail_with(monkeypatch: pytest.MonkeyPatch) -> None:
    async def execute_agent(self: object, name: str, instructions: str, request_id: object = None) -> SimpleNamespace:
        return SimpleNamespace(success=False, response="Execution failed", error="Timeout", tool_args=[])

    monkeypatch.setattr(ts.ExecutionBatchManager, "execute_agent", execute_agent)


async def test_the_scheduler_loop_survives_one_store_error(
    service: TriggerService, monkeypatch: pytest.MonkeyPatch
) -> None:
    fired: list[str] = []
    polls = {"count": 0}
    real = service.get_due_triggers

    def flaky(*, before: datetime, agent_name: str | None = None) -> list[TriggerRecord]:
        polls["count"] += 1
        if polls["count"] == 1:
            raise sqlite3.OperationalError("database is locked")
        return real(before=before, agent_name=agent_name)

    monkeypatch.setattr(service, "get_due_triggers", flaky)

    async def execute_agent(self: object, name: str, instructions: str, request_id: object = None) -> SimpleNamespace:
        fired.append(name)
        return SimpleNamespace(success=True, response="ok", error=None, tool_args=[])

    monkeypatch.setattr(ts.ExecutionBatchManager, "execute_agent", execute_agent)
    _due_one_shot(service)

    scheduler = ts.TriggerScheduler(poll_interval_seconds=0.01)
    scheduler._service = service
    scheduler._running = True
    task = asyncio.get_running_loop().create_task(scheduler._run())
    await asyncio.sleep(0.4)
    scheduler._running = False
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task

    assert polls["count"] > 1  # the loop went on after the error
    assert fired == ["A"]  # and the reminder that was due still fired


async def test_a_failed_one_shot_is_retried_then_marked_failed(
    service: TriggerService, monkeypatch: pytest.MonkeyPatch
) -> None:
    _fail_with(monkeypatch)
    trigger_id = _due_one_shot(service)
    scheduler = ts.TriggerScheduler()
    scheduler._service = service

    for attempt, delay in enumerate(ONE_SHOT_RETRY_DELAYS, start=1):
        record = service.get_due_triggers(before=datetime.now(UTC) + timedelta(days=1))[0]
        before = datetime.now(UTC)
        await scheduler._execute_trigger(record)
        after = service.list_triggers(agent_name="A")[0]
        assert after.status == "active"
        assert after.failure_count == attempt
        assert after.last_error == "Timeout"
        assert after.next_fire_at is not None
        next_fire = datetime.fromisoformat(after.next_fire_at.replace("Z", "+00:00"))
        assert before + delay - timedelta(seconds=2) <= next_fire <= datetime.now(UTC) + delay + timedelta(seconds=2)

    record = service.get_due_triggers(before=datetime.now(UTC) + timedelta(days=1))[0]
    await scheduler._execute_trigger(record)
    final = service.list_triggers(agent_name="A")[0]
    assert (final.id, final.status, final.next_fire_at) == (trigger_id, "failed", None)
    assert final.last_error == "Timeout"
    assert "A" not in service.agents_with_active_triggers()  # it no longer claims to be an active reminder
    assert service.get_due_triggers(before=datetime.now(UTC) + timedelta(days=365)) == []


def test_re_arming_a_failed_reminder_starts_a_clean_slate(service: TriggerService) -> None:
    trigger_id = _due_one_shot(service)
    record = service.get_due_triggers(before=datetime.now(UTC) + timedelta(days=1))[0]
    for _ in range(len(ONE_SHOT_RETRY_DELAYS) + 1):
        service.retry_or_fail(record, fired_at=datetime.now(UTC))
        record = service.list_triggers(agent_name="A")[0]
    assert record.status == "failed"

    revived = service.update_trigger(trigger_id, agent_name="A", status="active")

    assert revived is not None
    assert (revived.status, revived.failure_count) == ("active", 0)
    assert revived.next_fire_at is not None


def test_an_unknown_status_is_an_error_not_active(service: TriggerService) -> None:
    trigger_id = _due_one_shot(service)
    with pytest.raises(ValueError, match="status must be one of"):
        service.update_trigger(trigger_id, agent_name="A", status="deleted")
    assert service.list_triggers(agent_name="A")[0].status == "active"


def test_cancel_spellings_pause_the_reminder_instead_of_reactivating_it(service: TriggerService) -> None:
    trigger_id = _due_one_shot(service)
    for spelling in ("cancelled", "Canceled"):
        paused = service.update_trigger(trigger_id, agent_name="A", status=spelling)
        assert paused is not None and paused.status == "paused"
    assert normalize_status(None) == "active"
    assert normalize_status(" Paused ") == "paused"


def test_store_calls_close_their_connections(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    opened: list[sqlite3.Connection] = []
    closed: list[sqlite3.Connection] = []

    class Tracked(sqlite3.Connection):
        def close(self) -> None:
            closed.append(self)
            super().close()

    def connect(self: TriggerStore) -> sqlite3.Connection:
        conn = sqlite3.connect(tmp_path / "triggers.db", timeout=30, isolation_level=None, factory=Tracked)
        conn.row_factory = sqlite3.Row
        opened.append(conn)
        return conn

    monkeypatch.setattr(TriggerStore, "_connect", connect)
    store = TriggerStore(tmp_path / "triggers.db")
    service = TriggerService(store)
    trigger_id = _due_one_shot(service)
    service.list_triggers(agent_name="A")
    service.update_trigger(trigger_id, agent_name="A", payload="new")
    service.get_due_triggers(before=datetime.now(UTC) + timedelta(days=1))
    service.clear()

    assert opened and len(closed) == len(opened)
