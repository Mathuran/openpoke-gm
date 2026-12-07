"""The live routing suite, end to end on the stub profile (no network), plus its pure helpers."""

import json
import subprocess
import sys
from pathlib import Path

import pytest

from benchmarks import scenarios as S
from benchmarks.suites import read_working_set

ROOT = Path(__file__).resolve().parent.parent


def test_read_working_set_parses_names_hints_and_new_agent_flag():
    block = (
        '<agent name="Invoice Alice Tokyo" last_active="2d ago" likely_match="true">card</agent>\n'
        '<agent name="Budget &amp; Co" last_active="1d ago" pinned="true"/>\n'
        '<agent name="Lease Bob Oslo" last_active="3d ago">x</agent>\n'
        "<likely_new_agent>None of these agents looks like the right one.</likely_new_agent>"
    )
    ws = read_working_set(block)
    assert ws["shown"] == ["Invoice Alice Tokyo", "Lease Bob Oslo"] or "Budget & Co" in ws["shown"]
    assert ws["likely"] == ["Invoice Alice Tokyo"] and ws["likely_new"] is True
    assert read_working_set("None") == {"shown": [], "likely": [], "likely_new": False}


@pytest.fixture(scope="module")
def routing_run(tmp_path_factory):
    out = tmp_path_factory.mktemp("routing-out")
    cmd = [
        sys.executable,
        "-m",
        "benchmarks.run",
        "--profile",
        "stub",
        "--suite",
        "routing",
        "--routing-sizes",
        "50",
        "--repeat",
        "1",
        "--jobs",
        "4",
        "--out",
        str(out),
    ]
    done = subprocess.run(cmd, cwd=ROOT, capture_output=True, text=True, timeout=300)
    assert done.returncode == 0, done.stderr[-2000:]
    run_dir = next(out.iterdir())
    return json.loads((run_dir / "results.json").read_text()), (run_dir / "report.md").read_text()


def test_routing_suite_runs_every_query_once_with_cards_and_no_network_jev(routing_run):
    results, report = routing_run
    rows = results["routing"]["rows"]
    assert len(rows) == S.ROUTING_QUERIES
    assert {r["qkind"] for r in rows} == set(S.ROUTING_QUERY_KINDS)
    assert all(r["n"] == 50 and r["outcome"] for r in rows)
    assert all(
        r["in_working_set"] is not None for r in rows if r["expected"]
    )  # the working set was captured on every routed turn
    assert all(
        r["ranker"].get("jev_calls", 0) == 0 for r in rows
    )  # the stub profile switches Jev off: it must not reach the network
    seeding = results["routing"]["seeding"]["50"]
    assert seeding["aliases_kept"] < seeding["aliases_proposed"]
    assert "Live routing with realistic cards" in report and "right agent in the working set" in report


def test_a_combined_report_header_names_the_models_of_every_part():
    from benchmarks.report import parts_lines

    meta = {
        "parts": [
            {"source": "run-a", "suites": "scale", "models": {"interaction_agent": "haiku"}},
            {"source": "run-b", "suites": "workload,injection", "models": {"interaction_agent": "sonnet"}},
        ]
    }
    lines = parts_lines(meta)
    assert "`run-a` (scale): interaction_agent=`haiku`" in lines[1]
    assert "`run-b` (workload,injection): interaction_agent=`sonnet`" in lines[2]
    assert parts_lines({}) == []  # a plain run has no parts
