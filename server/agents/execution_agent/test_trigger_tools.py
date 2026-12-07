"""An execution agent can only touch its own triggers, whatever arguments the model sends (review S3-04)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from server.agents.execution_agent.tools import triggers as trigger_tools
from server.services.trigger.service import TriggerService
from server.services.trigger.store import TriggerStore


@pytest.fixture
def service(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> TriggerService:
    service = TriggerService(TriggerStore(tmp_path / "triggers.db"))
    monkeypatch.setattr(trigger_tools, "_TRIGGER_SERVICE", service)
    return service


def test_a_model_supplied_agent_name_cannot_reach_another_agents_triggers(service: TriggerService) -> None:
    start = (datetime.now(UTC) + timedelta(hours=1)).isoformat()
    theirs = service.create_trigger(agent_name="Agent B", payload="B's reminder", start_time=start)
    mine = trigger_tools.build_registry("Agent A")

    listed = mine["list_triggers"](agent_name="Agent B")
    assert listed == {"triggers": []}

    result = mine["update_trigger"](trigger_id=theirs.id, agent_name="Agent B", status="paused")
    assert "error" in result
    assert service.list_triggers(agent_name="Agent B")[0].status == "active"


def test_an_agent_still_manages_its_own_triggers(service: TriggerService) -> None:
    mine = trigger_tools.build_registry("Agent A")
    start = (datetime.now(UTC) + timedelta(hours=1)).isoformat()

    created = mine["create_trigger"](payload="stretch", start_time=start)
    assert "trigger_id" in created
    paused = mine["update_trigger"](trigger_id=created["trigger_id"], status="paused")
    assert paused["status"] == "paused"
    assert len(mine["list_triggers"]()["triggers"]) == 1
