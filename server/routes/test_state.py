"""GET /api/v1/state: core memory, agent directory and triggers, read through each store."""

from __future__ import annotations

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from server.routes import api_router
from server.services import triggers as triggers_pkg
from server.services.conversation import core_memory
from server.services.execution import directory
from server.services.triggers.service import TriggerService
from server.services.triggers.store import TriggerStore


@pytest.fixture
def client(tmp_path, monkeypatch):
    memory = core_memory.CoreMemory(tmp_path / "core_memory.md", identity_check=None)
    agents = directory.AgentDirectory(tmp_path / "agents.db")
    service = TriggerService(TriggerStore(tmp_path / "triggers.db"))
    monkeypatch.setattr(core_memory, "_core_memory", memory)
    monkeypatch.setattr(directory, "_directory", agents)
    monkeypatch.setattr(triggers_pkg, "get_trigger_service", lambda: service)
    app = FastAPI()
    app.include_router(api_router)
    return TestClient(app), agents, service


def test_state_lists_memory_agents_and_triggers(client):
    http, agents, service = client
    agents.touch_request("Acme invoices", "Find Alice's Q4 invoice")
    service.create_trigger(agent_name="Acme invoices", payload="Check for Alice's reply", start_time=None)

    state = http.get("/api/v1/state").json()

    assert state["memory"]["ok"] and "## " in state["memory"]["data"]["text"]
    assert [a["name"] for a in state["agents"]["data"]] == ["Acme invoices"]
    assert state["agents"]["data"][0]["use_count"] >= 1
    (trigger,) = state["triggers"]["data"]
    assert trigger["agent_name"] == "Acme invoices" and trigger["payload"] == "Check for Alice's reply"


def test_a_broken_store_does_not_fail_the_drawer(client, monkeypatch):
    http, _, _ = client

    def broken():
        raise RuntimeError("db locked")

    monkeypatch.setattr(triggers_pkg, "get_trigger_service", broken)
    state = http.get("/api/v1/state").json()

    assert state["triggers"] == {"ok": False, "error": "db locked"}
    assert state["memory"]["ok"] and state["agents"]["ok"]
