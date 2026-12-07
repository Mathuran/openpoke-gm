"""The reports are short on top and fold the detail away; the headline table reads the same numbers the sections do."""

import copy
import json
from pathlib import Path

from benchmarks.report import glance_table, metrics, render
from benchmarks.report_html import build

DATA = Path(__file__).parent / "reports" / "data" / "openpoke-baseline-sonnet-5.5-2026-12-04.json"


def frozen():
    return json.loads(DATA.read_text())


def test_metrics_cover_every_suite_of_a_full_run():
    values = metrics(frozen())
    assert all(v is not None for v in values.values()), values
    accuracy, tokens = values["routing_accuracy"], values["first_prompt_tokens"]
    assert accuracy is not None and 0 <= accuracy <= 1
    assert tokens is not None and tokens > 0


def test_two_runs_get_a_change_column_that_knows_which_direction_is_better():
    better = copy.deepcopy(frozen())
    for run in better["workload"]["runs"]:
        run["ttfr"] = 0.1
    table = glance_table([frozen(), better], ["old", "new"])
    row = next(line for line in table.splitlines() if line.startswith("| Time to first reply"))
    assert row.endswith("| better |")
    assert "| change (2nd vs 1st) |" in table
    assert "change" not in glance_table([frozen()], ["only"])


def test_markdown_report_leads_with_the_table_and_folds_each_section():
    report = render(frozen())
    assert report.index("## At a glance") < report.index("## Budget check") < report.index("## 1. Scale")
    assert report.count("<details>") == report.count("</details>") >= 6
    assert len(report.split("<details>", 1)[0].splitlines()) < 45  # what is visible before anything is opened


def test_html_report_folds_all_detail_and_takes_names_and_a_summary(tmp_path):
    path = tmp_path / "a.json"
    path.write_text(DATA.read_text())
    page = build([path, path], "T", ["first", "second"], "One takeaway.\n\nAnother.")
    assert page.count("<details>") == page.count("</details>")
    assert "<details open>" not in page
    top = page.split("<h2>More</h2>")[0]
    assert "One takeaway." in top and "<th>first</th>" in top and "<th>second</th>" in top
    assert "<table" in top and top.count("<table") == 2  # the headline table and the budget checks, nothing else
