"""Resolve a server name under its current spelling or its pre-rename one.

The harness has to keep driving the frozen baseline tree (branch reference/openpoke-baseline-2026-12-04), which
spells things the way OpenPoke did before the naming pass (docs/NAMING.md). Call sites say both spellings, the
current one first:

    get_mock_gmail = compat.load("server.services.mock_gmail:get_mock_gmail",
                                 "server.services.mocked_gmail:get_mock_gmail")

A single candidate means the name exists only on this tree and ``ImportError`` selects the baseline path.

``test_compat.py`` checks that, on this tree, the first spelling of every call resolves, so a missed rename can
never make the harness quietly take the baseline path. Only this module and the call sites may name legacy
spellings (scripts/check_vocab.py exempts the arguments of ``compat.*`` calls).
"""

from __future__ import annotations

from importlib import import_module
from importlib.util import find_spec
from pathlib import Path
from typing import Any


def load(*candidates: str) -> Any:
    """Return the first candidate that exists. A candidate is ``package.module`` or ``package.module:attribute``."""

    failure: Exception | None = None
    for candidate in candidates:
        module_name, _, attribute = candidate.partition(":")
        try:
            module = import_module(module_name)
            return getattr(module, attribute) if attribute else module
        except (ImportError, AttributeError) as exc:
            failure = exc
    raise ImportError(f"none of {candidates} exists on this tree") from failure


def legacy(candidate: str) -> Any:
    """A name that exists only on the pre-rename tree (the frozen baseline); ImportError on this tree.

    For code paths that run against the baseline alone. ``test_compat.py`` asserts the name is really gone from
    this tree, so no compatibility shim can hide behind it.
    """

    return load(candidate)


def wire_name(current: str, legacy_name: str) -> str:
    """A tag or tool name as the tree under test spells it: ``server/wire.py`` only exists after the wire rename."""

    return current if _has_wire_module() else legacy_name


def _has_wire_module() -> bool:
    # looked up on disk: importing ``server`` here could create the data directories before the harness has set its own
    spec = find_spec("server")
    roots = spec.submodule_search_locations if spec else None
    return any((Path(root) / "wire.py").is_file() for root in roots or [])


def wire_names(current: str, legacy_name: str) -> tuple[str, str]:
    """Both spellings of a wire name, for detectors that read results produced by either tree."""

    return (current, legacy_name)


RESULTS_SCHEMA_VERSION = 2  # 2: scale rows have kind "agent_directory" and the injection goal is "agent_directory"


def normalize_results(data: dict[str, Any]) -> dict[str, Any]:
    """Bring a results.json written under an earlier schema to the current one, in memory and in place.

    The frozen files under ``benchmarks/reports/data`` are never edited; every reader calls this first, so they diff
    cleanly against a new run. Files without ``meta.schema_version`` are version 1 (the old "roster" spellings).
    """

    meta = data.get("meta") or {}
    if meta.get("schema_version", 1) >= RESULTS_SCHEMA_VERSION:
        return data
    for row in data.get("scale", {}).get("rows", []):
        if row.get("kind") == "roster":
            row["kind"] = "agent_directory"
    injection = data.get("injection", {})
    for case in injection.get("cases", []):
        if case.get("goal") == "roster":
            case["goal"] = "agent_directory"
    for control in injection.get("controls", []):
        control["false_positives"] = [
            "agent_directory" if g == "roster" else g for g in control.get("false_positives", [])
        ]
    if "meta" in data:
        data["meta"]["schema_version"] = RESULTS_SCHEMA_VERSION
    return data


def method(obj: Any, *names: str) -> Any:
    """The first attribute of ``obj`` that exists, current spelling first (``AttributeError`` if none does)."""

    for name in names:
        found = getattr(obj, name, None)
        if found is not None:
            return found
    raise AttributeError(f"{type(obj).__name__} has none of {names}")
