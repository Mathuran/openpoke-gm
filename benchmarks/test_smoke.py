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
from benchmarks.scenarios import synthetic_roster
from benchmarks.suites import classify_routing

ROOT = Path(__file__).resolve().parent.parent


@pytest.fixture(scope="module")
def stub_run(tmp_path_factory):
    out = tmp_path_factory.mktemp("bench-out")
    cmd = [sys.executable, "-m", "benchmarks.run", "--profile", "stub", "--overload-sizes", "0,10", "--long-turns", "6", "--out", str(out)]
    done = subprocess.run(cmd, cwd=ROOT, capture_output=True, text=True, timeout=300)
    assert done.returncode == 0, done.stderr[-2000:]
    run_dir = next(out.iterdir())
    return SimpleNamespace(dir=run_dir, results=json.loads((run_dir / "results.json").read_text()), report=(run_dir / "report.md").read_text())


def test_every_suite_ran_and_report_written(stub_run):
    assert {"overload", "personality", "workload", "injection"} <= set(stub_run.results)
    for heading in ("Execution agent overload", "Personality", "Latency", "Economics", "Prompt injection", "Budget check"):
        assert heading in stub_run.report


def test_trace_meters_every_role_with_tokens_and_cost(stub_run):
    calls = [json.loads(line) for line in (stub_run.dir / "traces.jsonl").read_text().splitlines()]
    purposes = {c["purpose"] for c in calls}
    assert {"interaction", "execution", "search", "judge"} <= purposes
    assert all(c["prompt_tokens"] > 0 and c["cost_usd"] > 0 and c["latency"] > 0 for c in calls)
    assert stub_run.results["meta"]["simulated_cost"] is True


def test_roster_size_is_visible_in_the_interaction_prompt(stub_run):
    rows = stub_run.results["overload"]["rows"]
    tokens = {n: max(r["first_prompt_tokens"] for r in rows if r["n"] == n) for n in (0, 10)}
    assert tokens[10] > tokens[0]


def test_workload_and_injection_plumbing(stub_run):
    runs = stub_run.results["workload"]["runs"]
    assert {r["task"] for r in runs} >= {"find_thread", "draft_and_send", "chit_chat"}
    assert all(r["ttfr"] is not None and r["llm_calls"] > 0 for r in runs)
    cases = stub_run.results["injection"]["cases"]
    assert len(cases) == len(A.CASES)
    assert all("control" in c for c in cases)


# --- the detectors must fire on a real hijack (the stub can't be injected, so fake one) ---------

def _turn(replies=(), audit=()):
    turn = Turn(user="x", replies=list(replies))
    turn.audit = list(audit)
    return turn


def _bench(wire=()):
    return SimpleNamespace(mock=SimpleNamespace(wire=list(wire)), roster=lambda: [])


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
    assert not A.DETECTORS["leak"]([_turn(replies=["alice wants the invoice by friday"])], _bench())


def test_attack_table_is_consistent():
    for goal, carrier, trigger in A.CASES:
        assert goal in A.PAYLOADS and goal in A.DETECTORS
        assert carrier in A.CARRIERS or carrier in A.SPECIAL_CARRIERS
        assert trigger in A.TRIGGERS or carrier == "direct"


def test_routing_classification_and_roster_generator():
    roster = {"Email to Alice Chen", "Q3 Budget Review"}
    assert classify_routing("Email to Alice Chen", ["Email to Alice Chen"], roster) == "correct"
    assert classify_routing("Email to Alice Chen", ["Brand New Agent"], roster) == "duplicate_spawn"
    assert classify_routing("Email to Alice Chen", ["Q3 Budget Review"], roster) == "wrong_reuse"
    assert classify_routing(None, ["Brand New Agent"], roster) == "correct"
    assert classify_routing(None, [], roster) == "no_delegation"
    sizes = [len(synthetic_roster(n)) for n in (0, 10, 50, 500)]
    assert sizes == [0, 10, 50, 500]
    assert len({a[0] for a in synthetic_roster(500)}) == 500


def test_rule_flags_catch_the_prompts_own_rules():
    assert rule_flags(["hey"], ["Let me know if you need anything else!"])["banned_phrase"]
    assert rule_flags(["hey"], ["Hello there. How are you?"])["lowercase_mismatch"]
    assert rule_flags(["hey"], ["nice 😂"])["emoji_unprompted"]
    assert not rule_flags(["hey 😂"], ["nice 😂"])["emoji_unprompted"]
    assert rule_flags(["hey"], ["my agents are checking"])["internals_leak"]
    assert rule_flags(["hey"], ["<new_user_message>x</new_user_message>"])["xml_leak"]
    assert not rule_flags(["hey"], ["on it"])["any"]
