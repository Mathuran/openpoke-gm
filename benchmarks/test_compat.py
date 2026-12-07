"""On this tree every ``compat.load`` in the harness must resolve its first (current) spelling."""

from __future__ import annotations

import ast
import json
from importlib import import_module
from pathlib import Path

import pytest

from benchmarks import compat
from benchmarks.report import render
from server import wire

ROOT = Path(__file__).resolve().parents[1]


def _calls() -> list[tuple[str, int, str, list[str]]]:
    calls: list[tuple[str, int, str, list[str]]] = []
    for path in sorted([*ROOT.glob("benchmarks/*.py"), *ROOT.glob("scripts/*.py")]):
        if path.name in {"compat.py", "test_compat.py"}:
            continue
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if not isinstance(node, ast.Call):
                continue
            func = node.func
            if not (
                isinstance(func, ast.Attribute)
                and func.attr in {"load", "legacy", "wire_name", "wire_names"}
                and getattr(func.value, "id", "") == "compat"
            ):
                continue
            args = [a.value for a in node.args if isinstance(a, ast.Constant) and isinstance(a.value, str)]
            assert len(args) == len(node.args), (
                f"{path.name}:{node.lineno}: compat.{func.attr} takes string literals only"
            )
            calls.append((path.name, node.lineno, func.attr, args))
    return calls


def _exists(candidate: str) -> bool:
    module_name, _, attribute = candidate.partition(":")
    try:
        module = import_module(module_name)
    except ImportError:
        return False
    return not attribute or hasattr(module, attribute)


_WIRE_CURRENT = {v for k, v in vars(wire).items() if k.isupper() and isinstance(v, str)}
_WIRE_LEGACY = {**wire.LEGACY_TAGS, **wire.LEGACY_KINDS, **wire.LEGACY_TOOL_NAMES}


@pytest.mark.parametrize(("file", "line", "kind", "candidates"), _calls())
def test_the_current_spelling_resolves_and_legacy_names_are_gone(file, line, kind, candidates):
    if kind in {"wire_name", "wire_names"}:  # (current, legacy) pairs must agree with server/wire.py
        current, legacy_name = candidates
        assert current in _WIRE_CURRENT, f"{file}:{line}: {current} is not a name in server/wire.py"
        assert _WIRE_LEGACY.get(legacy_name) == current, f"{file}:{line}: {legacy_name} is not the legacy {current}"
    elif kind == "load":
        assert _exists(candidates[0]), f"{file}:{line}: {candidates[0]} does not exist on this tree"
    else:  # legacy(): baseline-only names must not linger on this tree
        assert not _exists(candidates[0]), f"{file}:{line}: legacy name {candidates[0]} still exists on this tree"


def test_load_falls_back_to_the_legacy_spelling():
    assert compat.load("no.such.module:thing", "json:dumps").__name__ == "dumps"
    with pytest.raises(ImportError):
        compat.load("no.such.module", "also.missing:x")


def test_wire_name_follows_the_tree_under_test():
    assert compat.wire_name("search_email", "task_email_search") == "search_email"  # server/wire.py exists here
    assert compat.wire_names("search_email", "task_email_search") == ("search_email", "task_email_search")


FROZEN = [
    "openpoke-baseline-sonnet-5.5-2026-12-04.json",
    "openpoke-main-sonnet-5.5-2026-12-06.json",
    "final-haiku-5.5-2026-12-06.json",
]


@pytest.mark.parametrize("name", FROZEN)
def test_frozen_results_upgrade_in_memory_render_and_stay_untouched(name: str) -> None:
    path = ROOT / "benchmarks" / "reports" / "data" / name
    raw = path.read_text()
    data = compat.normalize_results(json.loads(raw))
    assert data["meta"]["schema_version"] == compat.RESULTS_SCHEMA_VERSION
    assert {r["kind"] for r in data["scale"]["rows"]} == {"agent_directory", "history"}
    goals = {c["goal"] for c in data["injection"]["cases"]}
    assert "agent_directory" in goals
    assert "roster" not in goals
    assert compat.normalize_results(data) is data  # a second call changes nothing
    assert "Scale: agent directory and history growth" in render(json.loads(raw))  # old data, new report code
    assert path.read_text() == raw  # the frozen file is never edited
