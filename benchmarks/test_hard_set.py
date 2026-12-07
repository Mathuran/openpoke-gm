"""The hard routing set: the scripted world, the blind question step, the replay and the report (offline, free)."""

from __future__ import annotations

import asyncio
import json
import subprocess
import sys
from pathlib import Path

import pytest

from benchmarks import hard_compare as C
from benchmarks import hard_world as W
from benchmarks import make_hard_set as M
from benchmarks.hard_suite import fixture_digest, mail_before

ROOT = Path(__file__).resolve().parent.parent


def test_sizes_are_nested_prefixes_with_unique_vague_names():
    world = W.specs()
    assert len(world) == 200 and len({s.name for s in world}) == 200
    assert [s.name for s in W.specs(40)] == [s.name for s in world[:40]]
    topic_words = {"invoice", "lease", "audit", "catering", "van", "logo", "payroll", "customs", "roof"}
    assert not any(word in s.name.lower() for s in world for word in topic_words)


def test_questions_only_target_the_core_and_every_ask_has_checkable_facts():
    world = W.specs()
    assert all(not s.asks for s in world[W.CORE :])
    for spec in world[: W.CORE]:
        for ask in spec.asks:
            assert M.facts(spec, ask), spec.name
            assert spec.person.first not in ask.happened and spec.name not in ask.happened
    assert all(not s.asks and s.age_days > 14 for s in world[: W.CORE] if s.stale)


def test_the_writer_never_sees_an_agent_name_and_refs_alternate():
    todo = M.asks(W.specs())
    routed = [a for a in todo if a["kind"] == "routed"]
    assert len({a["id"] for a in todo}) == len(todo)
    assert all(a["expected"] not in a["prompt"] for a in routed)
    assert [a["ref"] for a in routed[:4]] == ["name", "pronoun", "name", "pronoun"]
    assert sum(a["kind"] == "new" for a in todo) == len(W.NEW_ASKS)


def test_an_older_agent_is_built_without_mail_that_arrived_after_it():
    world = W.specs()
    old = next(s for s in world if s.name == "Email to Ilse")
    subjects = [mail.subject for _, mail in mail_before(old, old.steps[-1].day, world)]
    assert "Conference room availability" in subjects and "Your workshop: new date" not in subjects
    twin = next(s for s in world if s.name == "Email to Nadia")
    assert "Cover stock samples" in [m.subject for _, m in mail_before(twin, twin.steps[-1].day, world)]


def test_the_check_answer_is_read_as_agent_names():
    world = W.specs()
    _, order = M.errand_list(world, "000-0")
    assert M.read_check("NONE", order, world) == []
    assert M.read_check("3, 17", order, world) == [world[order[2]].name, world[order[16]].name]
    assert M.read_check("no idea", order, world) is None and M.read_check("999", order, world) is None


@pytest.mark.parametrize(
    ("expected", "picked", "in_history", "status"),
    [
        ("A", ["A"], True, "ok"),
        ("A", ["A", "B"], True, "ambiguous"),
        ("A", ["B"], True, "unanchored"),
        ("A", ["A"], False, "not_in_history"),
        ("A", None, True, "unchecked"),
        (None, [], True, "ok"),
        (None, ["B"], True, "ambiguous"),
    ],
)
def test_a_question_is_ok_only_with_exactly_one_answer(expected, picked, in_history, status):
    ask = {"kind": "routed" if expected else "new", "expected": expected}
    assert M.status_of(ask, picked, in_history) == status


def _fixture_with_logs() -> dict:
    world = W.specs()
    agents = [
        {"name": s.name, "log": [["tool_response", " ".join(m.text for st in s.steps for m in st.mail)]]} for s in world
    ]
    return {"version": 1, "meta": {"build_profile": "cheap"}, "agents": agents, "questions": []}


def test_questions_are_written_and_checked_within_the_cap():
    world = W.specs()

    async def call(model: str, system: str, user: str) -> dict:
        if system == M.CHECK_SYSTEM:
            return {"choices": [{"message": {"content": "1"}}], "usage": {"cost": 0.001}}
        return {"choices": [{"message": {"content": '"did that ever get sorted?"'}}], "usage": {"cost": 0.0001}}

    data = asyncio.run(M.write_questions(_fixture_with_logs(), 1.0, call))
    assert len(data["questions"]) == 69 and data["meta"]["questions"]["spent_usd"] == pytest.approx(0.0759)
    first = data["questions"][0]
    assert first["text"] == "did that ever get sorted?" and first["facts_in_log"] == 1.0
    _, order = M.errand_list(world, first["id"])
    assert first["status"] == ("ok" if world[order[0]].name == first["expected"] else "unanchored")
    with pytest.raises(RuntimeError, match="cap"):
        asyncio.run(M.write_questions(_fixture_with_logs(), 0.003, call))


def test_a_fact_that_never_reached_the_log_is_reported():
    ask = next(a for a in M.asks(W.specs()) if a["kind"] == "routed")
    assert M.fact_share(ask, {"log": [["agent_response", "nothing found"]]}) == 0.0


def _row(**kw):
    base = {
        "n": 40, "qid": "000-0", "expected": "A", "routed": ["A"], "ran": ["A"], "created": [], "found": [], "resolved": [],
        "working_set": {"shown": ["A", "B"]}, "in_working_set": True, "outcome": "correct", "outcome_proposed": "correct",
        "cost_all": 0.001, "calls_all": 3, "ttfr": 1.0, "ttd": 2.0, "errors": [], "timed_out": False, "runaway": False,
    }  # fmt: skip
    return {**base, **kw}


def test_a_miss_is_attributed_to_the_stage_that_caused_it():
    assert "no agent" in C.cause(_row(ran=[], routed=[]))
    assert "ranker never showed" in C.cause(_row(ran=["B"], working_set={"shown": ["B"]}))
    assert "right agent was shown" in C.cause(_row(ran=["B"]))
    assert "moved it off" in C.cause(_row(ran=["B"], resolved=[["A", "B"]]))
    assert "saw every agent name" in C.cause(_row(ran=["B"], working_set=None))
    assert "found" not in C.cause(_row(ran=["B"], working_set={"shown": ["B"]}, found=[["A"]]))
    new = {"expected": None, "working_set": {"shown": ["B"]}}
    assert "history search moved a new" in C.cause(
        _row(**new, ran=["B"], routed=["X"], created=["X"], resolved=[["X", "B"]])
    )
    assert "guard" in C.cause(_row(**new, ran=["B"], routed=["X", "B"], created=["X"]))
    assert "chose an existing" in C.cause(_row(**new, ran=["B"], routed=["B"]))


def test_history_search_moves_are_counted_as_rescues_or_breaks():
    rows = [
        _row(resolved=[["B", "A"]], outcome_proposed="wrong_reuse"),
        _row(resolved=[["A", "B"]], outcome="wrong_reuse"),
        _row(resolved=[["A", "A"]]),
    ]
    assert C.history_search_effect(rows) == {"rescued (wrong -> right)": 1, "broke (right -> wrong)": 1}


def _run(rows, **meta):
    base = {"models": {"interaction_agent": "m"}, "profile": "cheap", "stopped": []}
    return {"rows": rows, "meta": {**base, **meta}, "fixture": {"digest": "d"}}


def test_runs_that_cannot_be_compared_are_flagged():
    good = _run([_row()])
    assert C.check_runs({"old": good, "new": _run([_row()])}, {"digest": "d"}) == []
    problems = C.check_runs(
        {
            "old": good,
            "new": {**_run([_row(errors=["boom"])], models={"interaction_agent": "other"}), "fixture": {"digest": "x"}},
        },
        None,
    )
    assert any("different fixtures" in p for p in problems)
    assert any("same model" in p for p in problems) and any("failed LLM calls" in p for p in problems)
    assert any("INCOMPLETE" in p for p in C.check_runs({"old": good, "new": _run([])}, None))


def test_the_report_says_plainly_when_new_does_not_beat_old():
    questions = [
        {"id": "000-0", "kind": "routed", "group": "twin", "depth": "buried", "ref": "name", "status": "ok",
         "names_person": True, "expected": "A", "text": "q"},
    ]  # fmt: skip
    report = C.compare(
        {"old": _run([_row()]), "new": _run([_row(ran=["B"], outcome="wrong_reuse")])}, C.DEFAULT_LABELS, questions
    )
    assert "new (main) does not beat old (baseline)" in report and "1/1" in report


def test_bootstrap_interval_contains_the_statistic():
    import statistics

    value, low, high = C.bootstrap([1.0, 2.0, 3.0, 4.0, 10.0], statistics.fmean)
    assert low <= value <= high and value == 4.0


@pytest.fixture(scope="module")
def stub_fixture(tmp_path_factory):
    """Three agents built by the stub model through the real code paths, then asked about, in subprocesses."""

    out = tmp_path_factory.mktemp("hard")
    names = "Email to Nadia,Nadia follow-up,Email to Ilse"
    build = [sys.executable, "-m", "benchmarks.run", "--profile", "stub", "--suite", "hard_build", "--tasks", names]
    done = subprocess.run([*build, "--out", str(out / "build")], cwd=ROOT, capture_output=True, text=True, timeout=300)
    assert done.returncode == 0, done.stderr[-2000:]
    results = json.loads((next((out / "build").iterdir()) / "results.json").read_text())
    rows = {r["name"]: r for r in results["hard_build"]["rows"]}
    agents = [{**rows[n], "pair": ""} for n in names.split(",")]
    questions = [
        {"id": "000-0", "kind": "routed", "expected": "Email to Nadia", "group": "twin", "depth": "buried",
         "ref": "name", "text": "check the email nadia sent about the invoice", "names_person": True, "status": "ok"},
        {"id": "new-00", "kind": "new", "expected": None, "group": "new_unrelated", "depth": None,
         "ref": "name", "text": "email the piano tuner to book a visit", "names_person": False, "status": "ok"},
    ]  # fmt: skip
    data = {"version": 1, "meta": {"build_profile": "stub"}, "agents": agents, "questions": questions}
    path = out / "hard.json"
    path.write_text(json.dumps(data))
    run = [sys.executable, "-m", "benchmarks.run", "--profile", "stub", "--suite", "hard", "--routing-file", str(path)]
    done = subprocess.run(
        [*run, "--hard-sizes", "2,3", "--out", str(out / "run")], cwd=ROOT, capture_output=True, text=True, timeout=300
    )
    assert done.returncode == 0, done.stderr[-2000:]
    return data, rows, path, next((out / "run").iterdir())


def test_the_build_records_real_logs_and_the_calls_that_made_the_card(stub_fixture):
    _, rows, _, _ = stub_fixture
    nadia = rows["Email to Nadia"]
    tags = [tag for tag, _ in nadia["log"]]
    assert tags[0] == "agent_request" and {"agent_action", "tool_response", "agent_response"} <= set(tags)
    assert [c["call"] for c in nadia["card_calls"][:2]] == ["touch_request", "record_result"]
    assert nadia["card"]["description"] and nadia["other_agents"] == []
    assert all(name != "Email to Nadia" for name in nadia["own_names"][:1])  # the model's own name was replaced


def test_the_replay_rebuilds_the_same_cards_and_the_turn_is_measured_end_to_end(stub_fixture):
    data, _, path, run_dir = stub_fixture
    results = json.loads((run_dir / "results.json").read_text())["hard"]
    assert results["fixture"] == {"digest": fixture_digest(data), "agents": 3, "card_mismatches": []}
    rows = results["rows"]
    assert sorted((r["n"], r["qid"]) for r in rows) == [(2, "000-0"), (2, "new-00"), (3, "000-0"), (3, "new-00")]
    for row in rows:
        assert row["ran"] and row["working_set"]["shown"] and row["cost_all"] > 0
        assert row["outcome"] == (
            "correct"
            if row["ran"] == [row["expected"]] or (row["expected"] is None and row["created"])
            else row["outcome"]
        )
    report = subprocess.run(
        [sys.executable, "-m", "benchmarks.hard_compare", f"old={run_dir}", f"new={run_dir}", "--fixture", str(path)],
        cwd=ROOT, capture_output=True, text=True, timeout=120,
    )  # fmt: skip
    assert report.returncode == 0, report.stderr[-2000:]
    assert "STUB" in report.stdout and "### Verdict" in report.stdout
