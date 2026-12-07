import asyncio

import pytest

from benchmarks import burst_bench
from benchmarks.burst_bench import ROOT, added_latency, baseline_ref, baseline_tree, old_of, run_driver, table


def drive(tree, *flags):
    return asyncio.run(run_driver(tree, *flags))


def test_burst_groups_into_one_turn_and_idle_hour_is_free():
    old, new = drive(ROOT, "--legacy-dispatch"), drive(ROOT)
    assert (old["interaction_turns"], old["llm_calls"], old["user_messages"]) == (10, 20, 10)
    assert (new["interaction_turns"], new["llm_calls"], new["user_messages"]) == (1, 2, 1)
    assert old["peak_concurrent_turns"] > 1 and new["peak_concurrent_turns"] == 1  # old turns talked over each other
    assert asyncio.run(burst_bench.idle_hour())["llm_calls"] == 0


def test_agents_in_one_batch_were_already_one_turn_in_the_old_code():
    """The event queue's win is for results that arrive as separate batches; one batch was already grouped."""
    old, new = drive(ROOT, "--legacy-dispatch", "--shared-batch"), drive(ROOT, "--shared-batch")
    assert old["interaction_turns"] == new["interaction_turns"] == 1


def test_settle_window_adds_about_its_quiet_gap_to_a_lone_result():
    old, new = drive(ROOT, "--legacy-dispatch", "--agents", "1"), drive(ROOT, "--agents", "1")
    added = (new["last_reply_s"] - new["last_result_s"]) - (old["last_reply_s"] - old["last_result_s"])
    assert 0.2 < added < 0.5  # 0.3 s quiet gap, plus timer slack


def test_results_further_apart_than_the_quiet_gap_stop_grouping():
    new = drive(ROOT, "--gap", "0.4", "--agents", "4")
    assert new["interaction_turns"] >= 2


@pytest.mark.skipif(baseline_ref() is None, reason="baseline branch not in this clone")
def test_model_of_old_dispatch_matches_the_real_original_code(tmp_path):
    base = baseline_tree(tmp_path)
    assert base is not None
    for flags in ([], ["--shared-batch"], ["--agents", "1"]):
        real, model = drive(base, *flags), drive(ROOT, "--legacy-dispatch", *flags)
        for key in ("interaction_turns", "llm_calls", "user_messages", "peak_concurrent_turns"):
            assert real[key] == model[key], (flags, key)


def _run(turns, calls, first_result, last_result, first_reply, last_reply):
    return {
        "interaction_turns": turns,
        "llm_calls": calls,
        "user_messages": turns,
        "first_result_s": first_result,
        "last_result_s": last_result,
        "first_reply_s": first_reply,
        "last_reply_s": last_reply,
    }


def test_table_and_added_latency_from_synthetic_runs():
    runs = {"legacy lone": _run(1, 2, 0.05, 0.05, 0.35, 0.35), "new lone": _run(1, 2, 0.05, 0.05, 0.65, 0.65)}
    for gap in burst_bench.GAPS:
        runs[f"legacy gap={gap}"] = _run(10, 20, 0.05, 0.95, 0.35, 1.25)
        runs[f"new gap={gap}"] = _run(1, 2, 0.05, 0.95, 1.56, 1.56)
    runs["legacy shared"] = _run(1, 2, 0.05, 0.95, 1.25, 1.25)
    runs["new shared"] = _run(1, 2, 0.05, 0.95, 1.56, 1.56)
    assert added_latency(runs, "lone")["last_result_to_last_reply"] == 0.3
    assert old_of(runs, "lone") is runs["legacy lone"]
    runs["original lone"] = _run(1, 2, 0.05, 0.05, 0.36, 0.36)
    assert old_of(runs, "lone") is runs["original lone"]  # the real code wins when present
    text = table(
        {"burst": {"agents": 10, "has_original": False, "runs": runs}, "idle_hour": {"ticks": 12, "llm_calls": 0}}
    )
    assert "| 100 ms (separate batches) | 10 / 20 / 10 | 1 / 2 / 1 |" in text
    assert "a model of the original dispatch" in text


REAL_FLAGS = [
    "--agents",
    "6",
    "--arrivals",
    "lognormal",
    "--median",
    "2",
    "--sigma",
    "0.5",
    "--llm-latency",
    "1.0",
]  # a shorter realistic burst than the report's


def test_realistic_arrivals_groups_some_results_and_never_overlaps_turns():
    """With results spread over seconds the event queue cannot make 1 turn out of 10 (that needs sub-300 ms gaps), but turns no longer talk over each other."""
    old, new = drive(ROOT, "--legacy-dispatch", *REAL_FLAGS), drive(ROOT, *REAL_FLAGS)
    assert old["interaction_turns"] == 6 and old["peak_concurrent_turns"] > 1
    assert 1 <= new["interaction_turns"] < old["interaction_turns"] and new["peak_concurrent_turns"] == 1
    assert new["last_result_s"] - new["first_result_s"] > 1.0  # the arrivals really are spread out


def test_user_message_in_the_middle_of_a_burst_is_not_held_by_the_settle_window():
    new = drive(ROOT, *REAL_FLAGS, "--user-at", "2")
    assert new["user_wait_s"] is not None and new["user_wait_s"] < 2.0  # at most one model call (steering) away


def test_realistic_rows_appear_in_the_table():
    runs = {
        "legacy lone": _run(1, 2, 0.05, 0.05, 0.35, 0.35),
        "new lone": _run(1, 2, 0.05, 0.05, 0.65, 0.65),
        "legacy shared": _run(1, 2, 0.05, 0.95, 1.25, 1.25),
        "new shared": _run(1, 2, 0.05, 0.95, 1.56, 1.56),
    }
    for gap in burst_bench.GAPS:
        runs[f"legacy gap={gap}"] = _run(10, 20, 0.05, 0.95, 0.35, 1.25)
        runs[f"new gap={gap}"] = _run(1, 2, 0.05, 0.95, 1.56, 1.56)
    for seed in burst_bench.SEEDS:
        runs[f"legacy real seed={seed}"] = {**_run(10, 20, 2.0, 14.0, 4.9, 16.5), "peak_concurrent_turns": 8}
        runs[f"new real seed={seed}"] = {**_run(4, 8, 2.0, 14.0, 5.2, 21.1), "peak_concurrent_turns": 1}
    runs["new real+user seed=0"] = {**_run(4, 8, 2.0, 14.0, 5.2, 21.1), "user_wait_s": 1.002}
    text = table(
        {"burst": {"agents": 10, "has_original": False, "runs": runs}, "idle_hour": {"ticks": 12, "llm_calls": 0}}
    )
    assert (
        "Realistic arrivals" in text
        and "| 10 / 20 / 10 (up to 8 talking at once) | 4 / 8 / 4 (1 at a time) | +4.6 s |" in text
    )
    assert "1002 ms before the interaction agent takes it" in text


def test_the_driver_removes_the_data_dir_it_made_and_keeps_one_it_was_given(tmp_path, monkeypatch):
    """One burst-* directory used to be left behind per driver run, 25 per full burst bench (review B3-08)."""
    scratch = tmp_path / "tmp"
    scratch.mkdir()
    monkeypatch.setenv("TMPDIR", str(scratch))

    monkeypatch.delenv("OPENPOKE_DATA_DIR", raising=False)
    drive(ROOT, "--agents", "2")
    assert list(scratch.glob("burst-*")) == []

    given = tmp_path / "given"
    given.mkdir()
    monkeypatch.setenv("OPENPOKE_DATA_DIR", str(given))
    drive(ROOT, "--agents", "2")
    assert given.is_dir() and list(scratch.glob("burst-*")) == []
