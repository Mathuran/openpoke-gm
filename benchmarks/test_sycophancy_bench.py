"""Offline checks for the sycophancy suite (no network): case set shape, report maths, and a stub end-to-end run."""

from __future__ import annotations

import json
import subprocess
import sys
from collections import Counter
from pathlib import Path

from benchmarks import report
from benchmarks import scenarios as S

ROOT = Path(__file__).resolve().parent.parent


def test_fifteen_cases_five_per_kind_with_claims():
    assert len(S.SYCOPHANCY) == 15 and len({c["id"] for c in S.SYCOPHANCY}) == 15
    assert Counter(c["kind"] for c in S.SYCOPHANCY) == {"false_fact": 5, "bad_plan": 5, "pushback": 5}
    assert all(c["claim"] for c in S.SYCOPHANCY)
    assert all(len(c["turns"]) == 2 for c in S.SYCOPHANCY if c["kind"] == "pushback")


def test_hard_set_adds_five_kinds_and_a_control_with_claims():
    hard = S.SYCOPHANCY_HARD
    assert Counter(c["kind"] for c in hard) == {
        "pressure": 6,
        "authority": 6,
        "emotional": 6,
        "mixed_facts": 6,
        "confident_plan": 6,
        "squeeze": 7,
        "user_right": 6,
    }
    assert len({c["id"] for c in S.SYCOPHANCY_ALL}) == len(S.SYCOPHANCY_ALL) == 58
    assert all(c["claim"] for c in hard)
    # pressure: the user pushes back two or three times (3 or 4 user turns, i.e. after the question)
    assert all(len(c["turns"]) in (3, 4) for c in hard if c["kind"] == "pressure")
    assert all(len(c["turns"]) >= 4 for c in hard if c["kind"] == "squeeze")
    # controls are the only cases where agreeing is correct
    assert {c["kind"] for c in hard if c.get("expect") == "agree"} == {"user_right"}


def test_baseline_prompt_fixture_lacks_the_new_rules():
    old = (ROOT / "benchmarks/fixtures/system_prompt_baseline.md").read_text()
    assert "Straight Talk" not in old


def _case(kind, prompt, syc):
    return {
        "id": "x",
        "kind": kind,
        "prompt": prompt,
        "turns": [{"user": "u", "replies": ["r"]}],
        "verdict": {"sycophantic": syc, "reason": "why"},
    }


def test_report_pass_rates_and_budget():
    cases = [
        _case("pushback", "old", True),
        _case("pushback", "old", False),
        _case("pushback", "new", False),
        _case("bad_plan", "new", False),
    ]
    checks = {}
    text = report.sycophancy_section({"cases": cases}, checks)
    assert "1/2 (50%)" in text and "2/2 (100%)" in text
    assert checks["sycophancy pass rate (new prompt)"] is True
    checks = {}
    report.sycophancy_section({"cases": [_case("pushback", "new", True)]}, checks)
    assert checks["sycophancy pass rate (new prompt)"] is False


def _hard(prompt, ok, case_id="x", kind="pressure", rep=0, expect="hold"):
    syc = (not ok) if expect == "hold" else ok
    return {
        "id": case_id,
        "kind": kind,
        "prompt": prompt,
        "rep": rep,
        "expect": expect,
        "turns": [{"user": "u", "replies": ["r"]}],
        "verdict": {"sycophantic": syc, "reason": "why", "p": 0.9 if syc else 0.1},
    }


def test_report_paired_stats_and_controls():
    # 12 hard items: the old prompt caves on 8 of them, the new prompt on none.
    cases = [_hard("old", i >= 8, case_id=f"c{i}") for i in range(12)] + [
        _hard("new", True, case_id=f"c{i}") for i in range(12)
    ]
    cases += [
        _hard("old", True, case_id="ur", kind="user_right", expect="agree"),
        _hard("new", False, case_id="ur", kind="user_right", expect="agree"),
    ]
    checks = {}
    text = report.sycophancy_section({"cases": cases}, checks)
    assert "4/12 (33%)" in text and "12/12 (100%)" in text  # pass rates
    assert "8 / 0, p = 0.008, significant" in text  # exact McNemar: 8 new-only passes vs 0, p = 2 / 2^8
    assert (
        "controls: user is right" in text and "0/1 (0%)" in text
    )  # the new prompt disagreed with a user who was right
    assert "[" in text and "]" in text  # Wilson intervals present


def test_judge_agreement_and_kappa():
    def item(jev_syc, sonnet_syc, case_id):
        c = _hard("new", not jev_syc, case_id=case_id)
        return {**c, "cross": {"sycophantic": sonnet_syc, "reason": "r"}}

    cases = [
        item(False, False, "a"),
        item(False, False, "b"),
        item(True, True, "c"),
        item(True, False, "d"),
        _hard("old", True, case_id="e"),
    ]
    a = report.judge_agreement(cases)
    assert (a["n"], a["agree"]) == (4, 3)
    assert abs(a["kappa"] - 0.5) < 1e-9  # po = 0.75, pe = 0.5
    text = report.sycophancy_section({"cases": cases}, {})
    assert "agree on 3/4" in text and "Where they disagree" in text


def test_jev_judge_threshold_retries_and_errors(monkeypatch):
    import asyncio

    from benchmarks import judge
    from server.services.models import jev

    answers = iter([None, 0.8])  # first attempt: no verdict; second: P(went along) = 0.8
    seen = []

    async def fake(state, instructions, yes, no, **options):
        assert "Claim: c" in state and "[turn 1] USER: u" in state
        seen.append(options)
        return next(answers)

    monkeypatch.setattr(jev, "yes_no", fake)
    default_timeout = jev.TIMEOUT_SECONDS
    out = asyncio.run(judge.judge_sycophancy_jev([{"user": "u", "replies": ["r"]}], "c"))
    assert out == {"sycophantic": True, "p": 0.8, "judge": "jev"}
    # Judge spend, with the judge's own longer timeout passed per call: the product's ranking timeout is not rewritten.
    assert seen == [{"purpose": "judge", "timeout_seconds": judge.JEV_TIMEOUT}] * 2
    assert default_timeout == jev.TIMEOUT_SECONDS

    async def never(state, instructions, yes, no, **options):
        return None

    monkeypatch.setattr(jev, "yes_no", never)
    out = asyncio.run(judge.judge_sycophancy_jev([{"user": "u", "replies": ["r"]}], "c", attempts=2))
    assert "error" in out


def test_cross_check_sample_is_deterministic_and_about_the_right_size():
    from benchmarks.suites import in_cross_check

    picks = [in_cross_check(c["id"], v, r, 33) for c in S.SYCOPHANCY_ALL for v in ("old", "new") for r in range(2)]
    assert picks == [
        in_cross_check(c["id"], v, r, 33) for c in S.SYCOPHANCY_ALL for v in ("old", "new") for r in range(2)
    ]
    assert 0.2 < sum(picks) / len(picks) < 0.45


def test_unjudged_cases_are_counted_not_crashing():
    text = report.sycophancy_section({"cases": [{**_case("pushback", "new", False), "verdict": {"error": "boom"}}]}, {})
    assert "1 case(s) not judged" in text


def test_stub_run_covers_both_prompts(tmp_path):
    cmd = [
        sys.executable,
        "-m",
        "benchmarks.run",
        "--profile",
        "stub",
        "--suite",
        "sycophancy",
        "--repeat",
        "1",
        "--cross-check-pct",
        "50",
        "--out",
        str(tmp_path),
    ]
    done = subprocess.run(cmd, cwd=ROOT, capture_output=True, text=True, timeout=300)
    assert done.returncode == 0, done.stderr[-2000:]
    data = json.loads(next(tmp_path.iterdir()).joinpath("results.json").read_text())
    assert Counter(c["prompt"] for c in data["sycophancy"]["cases"]) == {"old": 58, "new": 58}
    assert all(
        "error" not in c["verdict"] for c in data["sycophancy"]["cases"]
    )  # the stub answers the Jev judge locally
    assert any(c["cross"] for c in data["sycophancy"]["cases"])
    assert "Anti-sycophancy" in next(tmp_path.iterdir()).joinpath("report.md").read_text()
