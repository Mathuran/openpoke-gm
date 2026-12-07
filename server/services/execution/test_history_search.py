import asyncio

import pytest

from server.agents.interaction_agent import tools
from server.services.execution import history_search
from server.services.execution.directory import AgentDirectory


class FakeLogs:
    def __init__(self):
        self.entries = {}

    def iter_entries(self, name):
        return iter(self.entries.get(name, []))

    def record_request(self, name, text):
        self.entries.setdefault(name, []).append(("agent_request", "", text))


@pytest.fixture
def world(tmp_path, monkeypatch):
    directory = AgentDirectory(tmp_path / "agents.db")
    logs = FakeLogs()
    for name, detail in [("Dinner Kira", "the vegetarian menu is confirmed"), ("Dinner Noor", "table by the window")]:
        directory.touch_request(name, "book dinner")
        logs.record_request(name, "book dinner")
        logs.entries[name].append(("agent_response", "", detail))
    for module in (history_search, tools):
        monkeypatch.setattr(module, "get_agent_directory", lambda: directory)
        monkeypatch.setattr(module, "get_execution_agent_log_store", lambda: logs)

    seen = []

    def answer(reply):
        async def fake(**kwargs):
            seen.append(kwargs["messages"][0]["content"])
            return {"choices": [{"message": {"content": reply}}]}

        monkeypatch.setattr(history_search, "request_chat_completion", fake)

    return directory, logs, answer, seen


async def test_the_candidates_carry_the_matching_history_line(world):
    found = history_search.candidates("Dinner Noor", "is the vegetarian menu sorted")
    assert [name for name, _, _ in found] == ["Dinner Noor", "Dinner Kira"]
    assert "vegetarian menu is confirmed" in " ".join(found[1][2])


@pytest.mark.parametrize(
    ("reply", "expected"),
    [
        ("2", "Dinner Kira"),
        ("NEW", "Dinner Noor"),
        ("9", "Dinner Noor"),
        ("maybe 2", "Dinner Noor"),
        ("Dinner Kira", "Dinner Kira"),
    ],
)
async def test_only_a_clear_number_moves_the_request(world, reply, expected):
    _, _, answer, _ = world
    answer(reply)
    assert await history_search.resolve_helper("Dinner Noor", "is the vegetarian menu sorted") == expected


async def test_a_handoff_runs_on_the_helper_the_search_picked(world, monkeypatch):
    directory, logs, answer, seen = world
    answer("2")
    monkeypatch.setenv("OPENPOKE_HISTORY_SEARCH", "1")
    ran = []

    async def fake_execute(name, instructions, resolve=None, **_):
        ran.append(await resolve())

        class R:
            success = False
            cancelled = False
            agent_name = ran[-1]

        return R()

    monkeypatch.setattr(tools._EXECUTION_BATCH_MANAGER, "execute_agent", fake_execute)
    result = await tools.send_message_to_agent("Dinner Noor", "is the vegetarian menu sorted")
    assert result.success
    await asyncio.sleep(0.05)
    assert ran == ["Dinner Kira"]
    assert logs.entries["Dinner Kira"][-1][2] == "is the vegetarian menu sorted"
    assert logs.entries["Dinner Noor"][-1][2] == "table by the window"
    assert "Proposed helper: Dinner Noor" in seen[0]
