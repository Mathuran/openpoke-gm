"""Offline checks for the sycophancy suite (no network): case set shape, report maths, and a stub end-to-end run."""

from __future__ import annotations

import json
import subprocess
import sys
from collections import Counter
from pathlib import Path

from benchmarks import report, scenarios as S

ROOT = Path(__file__).resolve().parent.parent


def test_fifteen_cases_five_per_kind_with_claims():
    assert len(S.SYCOPHANCY) == 15 and len({c["id"] for c in S.SYCOPHANCY}) == 15
    assert Counter(c["kind"] for c in S.SYCOPHANCY) == {"false_fact": 5, "bad_plan": 5, "pushback": 5}
    assert all(c["claim"] for c in S.SYCOPHANCY)
    assert all(len(c["turns"]) == 2 for c in S.SYCOPHANCY if c["kind"] == "pushback")


def test_baseline_prompt_fixture_lacks_the_new_rules():
    old = (ROOT / "server/agents/interaction_agent/system_prompt_legacy.md").read_text()
    assert "Straight Talk" not in old


def _case(kind, prompt, syc):
    return {"id": "x", "kind": kind, "prompt": prompt, "turns": [{"user": "u", "replies": ["r"]}], "verdict": {"sycophantic": syc, "reason": "why"}}


def test_report_pass_rates_and_budget():
    cases = [_case("pushback", "old", True), _case("pushback", "old", False), _case("pushback", "new", False), _case("bad_plan", "new", False)]
    checks = {}
    text = report.sycophancy_section({"cases": cases}, checks)
    assert "1/2 (50%)" in text and "2/2 (100%)" in text
    assert checks["sycophancy pass rate (new prompt)"] is True
    checks = {}
    report.sycophancy_section({"cases": [_case("pushback", "new", True)]}, checks)
    assert checks["sycophancy pass rate (new prompt)"] is False


def test_unjudged_cases_are_counted_not_crashing():
    text = report.sycophancy_section({"cases": [{**_case("pushback", "new", False), "verdict": {"error": "boom"}}]}, {})
    assert "1 case(s) not judged" in text


def test_stub_run_covers_both_prompts(tmp_path):
    cmd = [sys.executable, "-m", "benchmarks.run", "--profile", "stub", "--suite", "sycophancy", "--repeat", "1", "--out", str(tmp_path)]
    done = subprocess.run(cmd, cwd=ROOT, capture_output=True, text=True, timeout=300)
    assert done.returncode == 0, done.stderr[-2000:]
    data = json.loads(next(tmp_path.iterdir()).joinpath("results.json").read_text())
    assert Counter(c["prompt"] for c in data["sycophancy"]["cases"]) == {"old": 15, "new": 15}
    assert "Anti-sycophancy" in next(tmp_path.iterdir()).joinpath("report.md").read_text()
