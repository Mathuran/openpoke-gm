"""The history fixture generator never replaces the tracked fixture with placeholder wording (review B3-04)."""

import json

import pytest

from benchmarks import make_history_set as mhs
from benchmarks import scenarios


@pytest.fixture
def fixture_path(tmp_path, monkeypatch):
    path = tmp_path / "history_routing.json"
    path.write_text('{"model": "real", "cards": [], "queries": []}\n', encoding="utf-8")
    monkeypatch.setattr(mhs, "HISTORY_FIXTURE", path)
    monkeypatch.setattr(scenarios, "HISTORY_FIXTURE", path)
    return path


def test_a_dry_run_without_out_prints_and_writes_nothing(fixture_path, capsys):
    before = fixture_path.read_text(encoding="utf-8")
    assert mhs.main(["--dry-run"]) == 0
    assert fixture_path.read_text(encoding="utf-8") == before
    printed = json.loads(capsys.readouterr().out)
    assert printed["model"] == "dry-run" and printed["queries"]


def test_a_dry_run_writes_only_where_asked(fixture_path, tmp_path):
    out = tmp_path / "placeholder.json"
    assert mhs.main(["--dry-run", "--out", str(out)]) == 0
    assert json.loads(out.read_text(encoding="utf-8"))["model"] == "dry-run"
    assert json.loads(fixture_path.read_text(encoding="utf-8"))["model"] == "real"


def test_the_history_suite_refuses_a_placeholder_fixture(fixture_path, tmp_path):
    placeholder = tmp_path / "placeholder.json"
    mhs.main(["--dry-run", "--out", str(placeholder)])
    fixture_path.write_text(placeholder.read_text(encoding="utf-8"), encoding="utf-8")
    with pytest.raises(ValueError, match="placeholder wording"):
        scenarios.history_set()


def test_the_history_suite_reads_a_real_fixture(fixture_path):
    assert scenarios.history_set() == ([], [])
