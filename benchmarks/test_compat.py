"""On this tree every ``compat.load`` in the harness must resolve its first (current) spelling."""

from __future__ import annotations

import ast
from importlib import import_module
from pathlib import Path

import pytest

from benchmarks import compat

ROOT = Path(__file__).resolve().parents[1]


def _load_calls() -> list[tuple[str, int, list[str]]]:
    calls = []
    for path in sorted([*ROOT.glob("benchmarks/*.py"), *ROOT.glob("scripts/*.py")]):
        if path.name in {"compat.py", "test_compat.py"}:
            continue
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if not isinstance(node, ast.Call):
                continue
            func = node.func
            is_load = (
                isinstance(func, ast.Attribute) and func.attr == "load" and getattr(func.value, "id", "") == "compat"
            )
            if is_load:
                args = [a.value for a in node.args if isinstance(a, ast.Constant) and isinstance(a.value, str)]
                assert len(args) == len(node.args), f"{path.name}:{node.lineno}: compat.load takes string literals only"
                calls.append((path.name, node.lineno, args))
    return calls


@pytest.mark.parametrize(("file", "line", "candidates"), _load_calls() or [pytest.param("-", 0, [], id="no-calls-yet")])
def test_the_current_spelling_resolves_on_this_tree(file, line, candidates):
    if not candidates:
        return
    module_name, _, attribute = candidates[0].partition(":")
    module = import_module(module_name)
    assert not attribute or hasattr(module, attribute), f"{file}:{line}: {candidates[0]} does not exist"


def test_load_falls_back_to_the_legacy_spelling():
    assert compat.load("no.such.module:thing", "json:dumps").__name__ == "dumps"
    with pytest.raises(ImportError):
        compat.load("no.such.module", "also.missing:x")
