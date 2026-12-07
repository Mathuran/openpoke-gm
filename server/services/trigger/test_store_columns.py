"""Column names go into the SQL text, so the store accepts only its own columns (static review, security triage)."""

from __future__ import annotations

from pathlib import Path

import pytest

from server.services.trigger.store import WRITABLE_COLUMNS, TriggerStore

ROW = {
    "agent_name": "A",
    "payload": "do it",
    "created_at": "2026-12-07T00:00:00+00:00",
    "updated_at": "2026-12-07T00:00:00+00:00",
}


@pytest.fixture
def store(tmp_path: Path) -> TriggerStore:
    return TriggerStore(tmp_path / "triggers.db")


def test_an_unknown_column_is_rejected_on_insert_and_nothing_is_written(store: TriggerStore) -> None:
    with pytest.raises(ValueError, match="unknown trigger column"):
        store.insert({**ROW, "status) VALUES ('x'); DROP TABLE triggers; --": "x"})
    assert store.list_all() == []


def test_an_unknown_column_is_rejected_on_update(store: TriggerStore) -> None:
    trigger_id = store.insert(ROW)

    with pytest.raises(ValueError, match="unknown trigger column"):
        store.update(trigger_id, "A", {"id": 99})
    assert store.fetch_one(trigger_id, "A") is not None


def test_every_column_the_table_has_is_writable(store: TriggerStore) -> None:
    columns = {row[1] for row in store._connect().execute("PRAGMA table_info(triggers)")}
    assert columns - {"id"} == set(WRITABLE_COLUMNS)


def test_a_normal_insert_and_update_still_work(store: TriggerStore) -> None:
    trigger_id = store.insert(ROW)

    assert store.update(trigger_id, "A", {"status": "paused", "failure_count": 2}) is True
    record = store.fetch_one(trigger_id, "A")
    assert record is not None and record.status == "paused"
