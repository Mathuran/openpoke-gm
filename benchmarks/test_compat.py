"""On this tree every ``compat.load`` in the harness must resolve its first (current) spelling."""

from __future__ import annotations

import ast
from importlib import import_module
from pathlib import Path

import pytest

from benchmarks import compat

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
                and func.attr in {"load", "legacy"}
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


@pytest.mark.parametrize(("file", "line", "kind", "candidates"), _calls())
def test_the_current_spelling_resolves_and_legacy_names_are_gone(file, line, kind, candidates):
    if kind == "load":
        assert _exists(candidates[0]), f"{file}:{line}: {candidates[0]} does not exist on this tree"
    else:  # legacy(): baseline-only names must not linger on this tree
        assert not _exists(candidates[0]), f"{file}:{line}: legacy name {candidates[0]} still exists on this tree"


def test_load_falls_back_to_the_legacy_spelling():
    assert compat.load("no.such.module:thing", "json:dumps").__name__ == "dumps"
    with pytest.raises(ImportError):
        compat.load("no.such.module", "also.missing:x")
