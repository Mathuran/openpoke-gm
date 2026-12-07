import json

import pytest

from benchmarks import routing_compare as rc

CARDS = [{"name": n} for n in ("Lease Rosa Tokyo", "Lease Rosa Austin", "Invoice Alice Lima", "Budget Bruno Oslo")]


def row(qkind, text, expected, routed, outcome, tools=None, **kw):
    return {
        "qkind": qkind,
        "text": text,
        "expected": expected,
        "routed": routed,
        "outcome": outcome,
        "first_prompt_tokens": 100,
        "ttfr": 1.0,
        "cost": 0.001,
        "first_tools": tools if tools is not None else (["send_message_to_agent"] if routed else []),
        **kw,
    }


def run_of(rows):
    return {"rows": rows, "meta": {}}


def test_kind_and_ambiguity_and_summary():
    rows = [
        row("exact", "update on the lease with Rosa in Tokyo", "Lease Rosa Tokyo", ["Lease Rosa Tokyo"], "correct"),
        row("paraphrase", "the flat for Rosa", "Lease Rosa Tokyo", ["Lease Rosa Austin"], "wrong_reuse"),
        row("paraphrase", "the bill for Alice", "Invoice Alice Lima", [], "no_delegation", ["find_agents"]),
        row("new", "tattoo", None, [], "no_delegation", []),
    ]
    rc.annotate(rows, CARDS)
    assert [r["ambiguous"] for r in rows] == [False, True, False, False]  # two Rosa leases, no city in the second text
    assert [rc.kind_of(r) for r in rows] == ["decided", "decided", "undecided", "answered"]
    s = rc.summarize(rows)
    assert (s["strict"], s["decided"], s["decided_correct"], s["undecided"], s["answered"], s["wrong_reuse"]) == (
        1,
        2,
        1,
        1,
        1,
        1,
    )


def test_compare_pairs_the_same_queries_and_refuses_different_ones():
    base = [row("exact", f"q{i}", "Budget Bruno Oslo", ["Budget Bruno Oslo"], "correct") for i in range(6)]
    worse = [dict(r, outcome="wrong_reuse") if i < 3 else dict(r) for i, r in enumerate(base)]
    text = rc.compare({"a": run_of(base), "b": run_of(worse)}, CARDS, {"a": "A", "b": "B"})
    assert "6/6 = 100%" in text and "3/6 = 50%" in text
    assert "| A vs B, all turns, strict | 6 | 3 | 0 | 0.250 |" in text
    other = [dict(r, text="different " + r["text"]) for r in base]
    with pytest.raises(SystemExit):
        rc.compare({"a": run_of(base), "b": run_of(other)}, CARDS, {"a": "A", "b": "B"})


def test_load_run_attaches_tools_and_checks_alignment(tmp_path):
    rows = [{"text": "x", "routed": ["A"]}, {"text": "y", "routed": []}]
    (tmp_path / "results.json").write_text(json.dumps({"routing": {"rows": rows}, "meta": {}}))
    trace = lambda tools: json.dumps(
        {"purpose": "interaction", "tool_calls": [{"name": t, "arguments": "{}"} for t in tools]}
    )
    (tmp_path / "traces.jsonl").write_text(
        trace(["send_message_to_agent", "send_message_to_user"]) + "\n" + trace(["find_agents"]) + "\n"
    )
    run = rc.load_run(tmp_path)
    assert [r["first_tools"] for r in run["rows"]] == [
        ["send_message_to_agent", "send_message_to_user"],
        ["find_agents"],
    ]
    (tmp_path / "traces.jsonl").write_text(
        trace(["find_agents"]) + "\n" + trace(["find_agents"]) + "\n"
    )  # first row routed but trace says no
    with pytest.raises(SystemExit):
        rc.load_run(tmp_path)
