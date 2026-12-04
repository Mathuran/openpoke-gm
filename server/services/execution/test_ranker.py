"""Two-stage ranker and duplicate guard (Jev mocked)."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from server.services.execution import ranker
from server.services.execution.directory import AgentRecord

NOW = datetime(2026, 12, 3, tzinfo=timezone.utc)


def rec(name, desc="", aliases=(), days=1):
    return AgentRecord(name=name, description=desc, aliases=list(aliases), last_used_at=NOW - timedelta(days=days))


ROSTER = [
    rec("Email Alice", "Reply to alice@acme.test about the Q4 invoice", ["billing", "acme"]),
    rec("Dentist booking", "Book a cleaning with Dr Park", ["teeth", "appointment"]),
    rec("Flight to NYC", "Find flights to New York in January", ["travel", "trip"]),
]


@pytest.fixture(autouse=True)
def no_jev(monkeypatch):
    monkeypatch.setattr(ranker.jev, "available", lambda: False)


async def test_stage1_entity_and_alias():
    top = await ranker.rank_agents(ROSTER, "follow up with alice@acme.test", NOW, k=3)
    assert top[0][0].name == "Email Alice"
    top = await ranker.rank_agents(ROSTER, "any news on my teeth appointment?", NOW, k=3)
    assert top[0][0].name == "Dentist booking"
    assert not top.used_jev


def test_recency_breaks_ties():
    recs = [rec("a", days=30), rec("b", days=0)]
    assert ranker.stage1(recs, "nothing matches", NOW)[0][0].name == "b"


async def test_jev_reorders_and_reports_new(monkeypatch):
    monkeypatch.setattr(ranker.jev, "available", lambda: True)

    async def choose(state, instructions, options):
        assert "NEW" in options and "Flight to NYC" in options
        return {"Flight to NYC": 0.85, "NEW": 0.1}

    monkeypatch.setattr(ranker.jev, "choose", choose)
    top = await ranker.rank_agents(ROSTER, "that trip to the big apple", NOW, k=2)
    assert top.used_jev and top[0][0].name == "Flight to NYC" and top[0][1] == 0.85
    assert top.p_new == 0.1


async def test_jev_failure_falls_back(monkeypatch):
    monkeypatch.setattr(ranker.jev, "available", lambda: True)

    async def choose(*a, **k):
        return None

    monkeypatch.setattr(ranker.jev, "choose", choose)
    top = await ranker.rank_agents(ROSTER, "alice invoice", NOW)
    assert not top.used_jev and top[0][0].name == "Email Alice"


def test_stage1_keeps_top_50_at_1000():
    recs = [rec(f"agent {i}", f"task number {i}") for i in range(1000)]
    assert len(ranker.stage1(recs, "task 7", NOW)) == 50


def test_guard_code_only():
    assert ranker.find_similar_code(ROSTER, "Email to Alice", "reply to her").name == "Email Alice"
    assert ranker.find_similar_code(ROSTER, "Gym schedule", "plan workouts") is None


async def test_guard_jev_confirms(monkeypatch):
    monkeypatch.setattr(ranker.jev, "available", lambda: True)

    async def yes_no(*a, **k):
        return 0.9

    monkeypatch.setattr(ranker.jev, "yes_no", yes_no)
    found = await ranker.find_similar(ROSTER, "Acme billing reply", "answer acme about invoice")
    assert found.name == "Email Alice"

    async def no(*a, **k):
        return 0.1

    monkeypatch.setattr(ranker.jev, "yes_no", no)
    assert await ranker.find_similar(ROSTER, "Email to Alice", "x") is None
