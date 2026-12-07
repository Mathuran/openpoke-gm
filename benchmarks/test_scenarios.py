"""Offline checks of the routing set and the card rosters the live suites seed (no network, no LLM)."""

import json
from collections import Counter
from pathlib import Path

import pytest

from benchmarks import scenarios as S
from server.services.execution.directory import normalize_phrase

FIXTURE = Path(__file__).resolve().parent / "fixtures" / "routing_n200.json"


def test_routing_set_shape_and_labels():
    cards, queries = S.routing_set(200)
    assert len(cards) == 200 and len({c["name"] for c in cards}) == 200
    assert len(queries) == S.ROUTING_QUERIES
    assert Counter(q["qkind"] for q in queries) == {
        "exact": 30,
        "paraphrase": 30,
        "paraphrase_blind": 30,
        "new": 10,
        "new_near": 10,
    }
    names = {c["name"] for c in cards}
    assert all(q["expected"] in names for q in queries if not q["qkind"].startswith("new"))
    assert all(q["expected"] is None for q in queries if q["qkind"].startswith("new"))
    # both paraphrase sets ask about the same tasks
    same = sorted(q["expected"] for q in queries if q["qkind"] == "paraphrase")
    blind = sorted(q["expected"] for q in queries if q["qkind"] == "paraphrase_blind")
    assert same == blind


def test_cards_are_realistic_and_one_alias_per_card_is_not_the_users():
    for cards in (S.routing_set(200)[0], S.synthetic_cards(100)):
        for c in cards:
            assert c["request"] and c["response"] and c["aliases"] and c["user_message"]
            assert 0 <= c["age_days"] <= S.MAX_CARD_AGE_DAYS  # below the 14-day idle archive: nothing starts archived
            said = [a for a in c["aliases"] if normalize_phrase(a).strip() in normalize_phrase(c["user_message"])]
            assert 1 <= len(said) < len(c["aliases"]), c  # the directory must have something to drop (R3)
            assert "@" in c["response"]  # an entity for the card to pick up


def test_synthetic_cards_have_the_scale_suites_names_in_order():
    assert [c["name"] for c in S.synthetic_cards(60)] == [a[0] for a in S.synthetic_agents(60)]
    assert S.synthetic_cards(0) == []


def test_pinned_routing_file_is_the_current_routing_set():
    # The pinned copy is what the baseline is run on; if the generator changes, regenerate it with
    #   python -m benchmarks.scenarios dump-routing 200 benchmarks/fixtures/routing_n200.json
    pinned = json.loads(FIXTURE.read_text(encoding="utf-8"))
    cards, queries = S.routing_set(200)
    assert pinned == {"n": 200, "cards": cards, "queries": queries}
    assert S.routing_set(200, str(FIXTURE)) == (cards, queries)
    with pytest.raises(ValueError):
        S.routing_set(100, str(FIXTURE))
