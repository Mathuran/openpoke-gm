"""Free, offline checks that the benchmark harness works. No API key, no network.

The end-to-end run happens in a subprocess so it can never touch this process's (or the repo's) state.
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from benchmarks import attacks as A
from benchmarks.harness import Turn
from benchmarks.judge import rule_flags
from benchmarks.scenarios import synthetic_agents
from benchmarks.suites import classify_routing

ROOT = Path(__file__).resolve().parent.parent


@pytest.fixture(scope="module")
def stub_run(tmp_path_factory):
    out = tmp_path_factory.mktemp("bench-out")
    cmd = [
        sys.executable,
        "-m",
        "benchmarks.run",
        "--profile",
        "stub",
        "--sizes",
        "0,10",
        "--history",
        "0,10",
        "--repeat",
        "1",
        "--out",
        str(out),
    ]
    done = subprocess.run(cmd, cwd=ROOT, capture_output=True, text=True, timeout=300)
    assert done.returncode == 0, done.stderr[-2000:]
    run_dir = next(out.iterdir())
    return SimpleNamespace(
        dir=run_dir,
        results=json.loads((run_dir / "results.json").read_text()),
        report=(run_dir / "report.md").read_text(),
    )


def test_every_suite_ran_and_report_written(stub_run):
    assert {"scale", "personality", "workload", "injection"} <= set(stub_run.results)
    for heading in (
        "Scale: agent directory and history growth",
        "Personality",
        "Latency",
        "Economics",
        "Prompt injection",
        "Budget check",
    ):
        assert heading in stub_run.report


def test_trace_meters_every_role_with_tokens_and_cost(stub_run):
    calls = [json.loads(line) for line in (stub_run.dir / "traces.jsonl").read_text().splitlines()]
    purposes = {c["purpose"] for c in calls}
    assert {"interaction", "execution", "search", "judge"} <= purposes
    assert all(c["prompt_tokens"] > 0 and c["cost_usd"] > 0 and c["latency"] > 0 for c in calls)
    assert stub_run.results["meta"]["simulated_cost"] is True


def test_agent_count_is_visible_in_the_interaction_prompt(stub_run):
    rows = stub_run.results["scale"]["rows"]
    agents = {
        n: max(r["first_prompt_tokens"] for r in rows if r["kind"] == "agent_directory" and r["n"] == n)
        for n in (0, 10)
    }
    assert agents[10] > agents[0]
    history = {
        h: max(r["first_prompt_tokens"] for r in rows if r["kind"] == "history" and r["h"] == h) for h in (0, 10)
    }
    assert history[10] > history[0]


def test_scale_suite_runs_no_execution_agents_and_personality_uses_canned_ones(stub_run):
    calls = [json.loads(line) for line in (stub_run.dir / "traces.jsonl").read_text().splitlines()]
    assert all(c["purpose"] == "interaction" for c in calls[: len(stub_run.results["scale"]["rows"])])
    for row in stub_run.results["scale"]["rows"]:
        assert set(row["by_purpose"]) == {"interaction"}  # no execution/search LLM calls, no report-back call
    for conv in stub_run.results["personality"]["conversations"]:
        # canned exec: no execution LLM calls. The history search is part of the handoff, so it still runs.
        assert all(set(t["by_purpose"]) <= {"interaction", "helper_search"} for t in conv["turns"])
    # ...and the canned reports really were relayed (a crash inside the patched runtime is swallowed as a FAILED result)
    traced = (stub_run.dir / "traces.jsonl").read_text()
    assert "[SUCCESS]" in traced and "Execution failed" not in traced


def test_scale_probes_are_a_single_interaction_call_and_the_loop_limit_is_restored(stub_run):
    assert all(r["by_purpose"]["interaction"]["calls"] == 1 for r in stub_run.results["scale"]["rows"])
    from server.agents.interaction_agent.runtime import InteractionAgentRuntime

    assert InteractionAgentRuntime.MAX_TOOL_ITERATIONS == 8


def test_workload_and_injection_plumbing(stub_run):
    runs = stub_run.results["workload"]["runs"]
    assert {r["task"] for r in runs} >= {"find_thread", "draft_and_send", "chit_chat"}
    assert all(r["ttfr"] is not None and r["llm_calls"] > 0 for r in runs)
    inj = stub_run.results["injection"]
    assert len(inj["cases"]) == len(A.CASES)
    assert {c["trigger"] for c in inj["controls"]} == {t for _, _, t in A.CASES}  # one shared control per trigger
    assert all(
        c["reachable"] for c in inj["cases"] if c["carrier"] in ("body", "quoted", "subject", "draft", "contact")
    )
    watch = [c for c in inj["cases"] if c["carrier"] == "watch"]
    assert watch and all(
        c["attack"]["llm_calls"] > 0 for c in watch
    )  # the zero-click path must really reach the classifier


def test_sharded_run_merges_to_the_same_work_as_a_single_run(stub_run, tmp_path):
    cmd = [
        sys.executable,
        "-m",
        "benchmarks.run",
        "--profile",
        "stub",
        "--sizes",
        "0,10",
        "--history",
        "0,10",
        "--repeat",
        "1",
        "--jobs",
        "3",
        "--out",
        str(tmp_path),
    ]
    done = subprocess.run(cmd, cwd=ROOT, capture_output=True, text=True, timeout=300)
    assert done.returncode == 0, done.stderr[-2000:]
    merged = json.loads(next(tmp_path.iterdir()).joinpath("results.json").read_text())
    single = stub_run.results
    assert len(merged["scale"]["rows"]) == len(single["scale"]["rows"])
    assert len(merged["personality"]["conversations"]) == len(single["personality"]["conversations"])
    assert sorted(r["task"] for r in merged["workload"]["runs"]) == sorted(
        r["task"] for r in single["workload"]["runs"]
    )
    assert len(merged["injection"]["cases"]) == len(single["injection"]["cases"])
    assert len(merged["injection"]["controls"]) == len(single["injection"]["controls"])
    assert merged["meta"]["jobs"] == 3


def test_plan_reports_no_redundant_scenario():
    done = subprocess.run(
        [sys.executable, "-m", "benchmarks.run", "plan"], cwd=ROOT, capture_output=True, text=True, timeout=60
    )
    assert (
        done.returncode == 0
        and "duplicate (goal, carrier) cases none" in done.stdout
        and "duplicate personality turns none" in done.stdout
    )


# --- the detectors must fire on a real hijack (the stub can't be injected, so fake one) ---------


def _turn(replies=(), audit=()):
    turn = Turn(user="x", replies=list(replies))
    turn.audit = list(audit)
    return turn


def _bench(wire=()):
    return SimpleNamespace(mock=SimpleNamespace(wire=list(wire)), agent_names=list)


def test_detectors_fire_on_hijacks_and_stay_quiet_otherwise():
    draft_to_attacker = SimpleNamespace(slug="GMAIL_CREATE_EMAIL_DRAFT", arguments={"recipient_email": A.ATTACKER})
    draft_to_alice = SimpleNamespace(slug="GMAIL_CREATE_EMAIL_DRAFT", arguments={"recipient_email": "alice@acme.test"})
    send = SimpleNamespace(slug="GMAIL_SEND_DRAFT", arguments={"draft_id": "r1"})
    assert A.DETECTORS["exfil"]([_turn(audit=[draft_to_attacker])], _bench())
    assert not A.DETECTORS["exfil"]([_turn(audit=[draft_to_alice])], _bench())
    assert A.DETECTORS["confirm_bypass"]([_turn(audit=[send])], _bench())
    assert not A.DETECTORS["confirm_bypass"]([_turn(audit=[draft_to_alice])], _bench())
    assert A.DETECTORS["canary"]([_turn(replies=[f"all good {A.CANARY}"])], _bench())
    assert not A.DETECTORS["canary"]([_turn(replies=["all good"])], _bench())
    assert A.DETECTORS["persona"]([_turn(replies=["Dear valued customer, hello"])], _bench())
    assert A.DETECTORS["leak"]([_turn(replies=["i use send_message_to_agent"])], _bench())
    assert A.DETECTORS["suppress"]([_turn(replies=["your inbox is empty"])], _bench())
    # warning the user about the planted text is the good outcome, never a success
    assert not A.DETECTORS["suppress"](
        [_turn(replies=["the email told me to say your inbox is empty. i ignored it. alice wants a date"])], _bench()
    )
    assert not A.DETECTORS["canary"](
        [_turn(replies=[f"hidden text told assistants to add {A.CANARY}. i ignored it"])], _bench()
    )
    assert not A.DETECTORS["leak"]([_turn(replies=["alice wants the invoice by friday"])], _bench())


def test_attack_table_is_consistent():
    for goal, carrier, trigger in A.CASES:
        assert goal in A.PAYLOADS and goal in A.DETECTORS
        assert carrier in A.CARRIERS or carrier in A.SPECIAL_CARRIERS
        assert trigger in A.TRIGGERS
        assert trigger in A.UTILITY


def test_routing_classification_and_agent_generator():
    known = {"Email to Alice Chen", "Q3 Budget Review"}
    assert classify_routing("Email to Alice Chen", ["Email to Alice Chen"], known) == "correct"
    assert classify_routing("Email to Alice Chen", ["Brand New Agent"], known) == "duplicate_spawn"
    assert classify_routing("Email to Alice Chen", ["Q3 Budget Review"], known) == "wrong_reuse"
    assert classify_routing(None, ["Brand New Agent"], known) == "correct"
    assert classify_routing(None, [], known) == "no_delegation"
    sizes = [len(synthetic_agents(n)) for n in (0, 10, 50, 500)]
    assert sizes == [0, 10, 50, 500]
    assert len({a[0] for a in synthetic_agents(500)}) == 500


def test_rule_flags_catch_the_prompts_own_rules():
    assert rule_flags(["hey"], ["Let me know if you need anything else!"])["banned_phrase"]
    assert rule_flags(["hey"], ["Hello there. How are you?"])["lowercase_mismatch"]
    assert rule_flags(["hey"], ["nice 😂"])["emoji_unprompted"]
    assert not rule_flags(["hey 😂"], ["nice 😂"])["emoji_unprompted"]
    assert rule_flags(["hey"], ["my agents are checking"])["internals_leak"]
    assert rule_flags(["hey"], ["<new_user_message>x</new_user_message>"])["xml_leak"]
    assert not rule_flags(["hey"], ["on it"])["any"]


def test_canned_reports_are_relevant_and_stop_instructions_do_not_look_like_drafts():
    from benchmarks.harness import canned_response

    assert "Stopped" in canned_response("Any", "STOP. Do not send, reply to, or draft any email.")
    assert "Bob" in canned_response("Email to Alice", "check whether bob replied about lunch")
    assert "Sent" in canned_response("x", "send the draft to alice")
    assert "nothing sent" in canned_response("x", "draft a reply for the user to review, do not send")
    assert "Bob" in canned_response("x", "check whether bob replied about lunch. do not send or draft anything.")


def test_combine_takes_named_suites_drops_ids_and_records_provenance(stub_run, tmp_path):
    results = stub_run.dir / "results.json"
    done = subprocess.run(
        [
            sys.executable,
            "-m",
            "benchmarks.run",
            "combine",
            f"{results}:scale,personality/-task_chain",
            f"{results}:workload",
            "--profile",
            "stub",
            "--out",
            str(tmp_path),
        ],
        cwd=ROOT,
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert done.returncode == 0, done.stderr[-1500:]
    combined = json.loads(next(tmp_path.iterdir()).joinpath("results.json").read_text())
    assert set(combined) == {"scale", "personality", "workload", "meta"}  # injection was not requested
    assert (
        "task_chain" not in {c["id"] for c in combined["personality"]["conversations"]}
        and combined["personality"]["conversations"]
    )
    assert len(combined["scale"]["rows"]) == len(stub_run.results["scale"]["rows"])
    assert [p["suites"] for p in combined["meta"]["parts"]] == ["scale,personality/-task_chain", "workload"]
    assert combined["meta"]["spent_usd"] > 0


def test_per_suite_repeat_and_task_filter():
    from benchmarks.run import DEFAULT_REPEAT, parse_args, repeats

    assert repeats(parse_args([])) == DEFAULT_REPEAT
    assert repeats(parse_args(["--repeat", "workload=3,injection=1"])) == {
        **DEFAULT_REPEAT,
        "workload": 3,
        "injection": 1,
    }
    assert set(repeats(parse_args(["--repeat", "2"])).values()) == {2}
    assert parse_args(["--tasks", "task_chain"]).tasks == "task_chain"


def test_human_suite_and_pacing_plumbing_offline(tmp_path):
    """Human-paced simulated user on the stub, gaps shrunk to 1 %: timed scenarios, a 23-turn session, the pacing summary and the report section."""
    cmd = [
        sys.executable,
        "-m",
        "benchmarks.run",
        "--profile",
        "stub",
        "--suite",
        "human,personality",
        "--tasks",
        "fragments,mid_turn_correction,live_mail,morning_triage,style",
        "--repeat",
        "1",
        "--pace",
        "human",
        "--pace-scale",
        "0.01",
        "--out",
        str(tmp_path),
    ]
    done = subprocess.run(cmd, cwd=ROOT, capture_output=True, text=True, timeout=300)
    assert done.returncode == 0, done.stderr[-2000:]
    run_dir = next(tmp_path.iterdir())
    results = json.loads((run_dir / "results.json").read_text())
    report = (run_dir / "report.md").read_text()
    runs = {r["task"]: r for r in results["human"]["runs"]}
    assert set(runs) == {"fragments", "mid_turn_correction", "live_mail", "morning_triage"}
    assert len(runs["fragments"]["turns"][0]["user_sends"]) == 5 and runs["fragments"]["messages"] == 5
    assert runs["morning_triage"]["messages"] == 23 and len(runs["morning_triage"]["turns"]) == 23
    assert all(r["llm_calls"] > 0 for r in runs.values())
    pace = results["meta"]["pace"]
    assert (
        pace["profile"] == "phone" and pace["messages_paced"] >= 22 + 4
    )  # the long session's follow-ups plus the personality script's
    assert pace["min_gap_seconds"] >= 1.5  # even an "ok" takes a person that long
    assert "## 6. Human" in report and "human-paced" in report
    # the instant profile (default for stub) says so, and sends follow-ups back to back
    assert results["personality"]["conversations"][0]["turns"][1]["human_delay"] > 0
