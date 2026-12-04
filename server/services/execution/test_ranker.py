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


@pytest.mark.parametrize(
    "probs, likely, new",
    [
        ({"A": 0.85, "B": 0.05, "NEW": 0.1}, ["A"], False),  # clear leader (old p>=0.8 case)
        ({"A": 0.45, "B": 0.28, "NEW": 0.1}, ["A"], False),  # leads by >= margin
        ({"A": 0.36, "B": 0.33, "C": 0.25, "NEW": 0.06}, ["A", "B", "C"], False),  # close top 3
        ({"A": 0.24, "B": 0.23, "C": 0.22, "D": 0.21, "NEW": 0.1}, [], False),  # 4 close: no signal
        ({"A": 0.15, "B": 0.12, "NEW": 0.1}, [], False),  # all low
        ({"A": 0.15, "NEW": 0.6}, [], True),  # NEW leads by the margin
        ({"A": 0.3, "NEW": 0.35}, ["A"], False),  # NEW close to an agent: show the agent
        ({"A": 0.1, "B": 0.1, "NEW": 0.3}, [], False),  # NEW leads but too weak to claim
    ],
)
def test_likely_matches_by_gap(probs, likely, new):
    assert ranker.likely_matches(probs) == (likely, new)


async def test_rank_agents_sets_gap_likely(monkeypatch):
    monkeypatch.setattr(ranker.jev, "available", lambda: True)

    async def choose(state, instructions, options):
        return {"Email Alice": 0.4, "Flight to NYC": 0.35, "NEW": 0.05}

    monkeypatch.setattr(ranker.jev, "choose", choose)
    top = await ranker.rank_agents(ROSTER, "that thing", NOW)
    assert top.likely == ["Email Alice", "Flight to NYC"] and top.likely_new is False


BIG = [rec(f"Chore {i}", f"weekly chore number {i}") for i in range(47)] + [
    rec("Email Alice", "Reply to alice@acme.test about the Q4 invoice", ["billing", "acme"]),
    rec("Alice lunch", "Book lunch with Alice at Nopa", ["lunch", "nopa"]),
    rec("Alice birthday", "Plan Alice's birthday dinner", ["birthday", "dinner"]),
]


@pytest.fixture
def counting_jev(monkeypatch):
    monkeypatch.setattr(ranker.jev, "available", lambda: True)
    calls = []

    async def choose(state, instructions, options):
        calls.append(state)
        return {"Email Alice": 0.5, "Alice lunch": 0.4, "NEW": 0.1}

    monkeypatch.setattr(ranker.jev, "choose", choose)
    monkeypatch.setattr(ranker, "stats", {k: 0 for k in ranker.stats})
    return calls


async def test_decisive_bm25_skips_jev(counting_jev):
    top = await ranker.rank_agents(BIG, "did acme pay the q4 invoice? check alice@acme.test billing", NOW)
    assert counting_jev == [] and top.skipped_jev and not top.used_jev
    assert top[0][0].name == "Email Alice" and top.likely == ["Email Alice"] and top.p_new is None
    assert ranker.stats == {"rank_calls": 1, "jev_asked": 0, "jev_skipped_decisive": 1}


async def test_close_or_weak_bm25_asks_jev(counting_jev):
    # Near-duplicates: "alice" alone matches three cards about equally.
    top = await ranker.rank_agents(BIG, "what's up with alice", NOW)
    assert len(counting_jev) == 1 and top.used_jev and not top.skipped_jev
    # Weak leader (one weak term, might be a new task): Jev decides even when alone.
    top = await ranker.rank_agents(BIG[:1] + BIG[-1:], "dinner plans", NOW)
    assert len(counting_jev) == 2 and top.used_jev
    assert ranker.stats == {"rank_calls": 2, "jev_asked": 2, "jev_skipped_decisive": 0}


def test_bm25_decisive_thresholds():
    a, b = rec("a"), rec("b")
    assert ranker.bm25_decisive([(a, 8.0), (b, 3.9)])
    assert not ranker.bm25_decisive([(a, 8.0), (b, 4.1)])  # not 2x clear
    assert not ranker.bm25_decisive([(a, 3.9)])  # alone but weak
    assert ranker.bm25_decisive([(a, 4.0)])


def test_bm25_cache_follows_card_changes():
    """The token cache is keyed by card text, so an edited card is re-tokenized."""
    a, b = rec("Agent A", "plan workouts"), rec("Agent B", "book flights")
    assert ranker.stage1([a, b], "pelican", NOW)[0][1] < 0.5  # no match: recency only
    a.description = "feed the pelican"
    top = ranker.stage1([a, b], "pelican", NOW)
    assert top[0][0] is a and top[0][1] > 0.5
    a.description = "plan workouts"
    assert ranker.stage1([a, b], "pelican", NOW)[0][1] < 0.5
