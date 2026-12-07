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


def method(obj: Any, *names: str) -> Any:
    """The first attribute of ``obj`` that exists, current spelling first (``AttributeError`` if none does)."""

    for name in names:
        found = getattr(obj, name, None)
        if found is not None:
            return found
    raise AttributeError(f"{type(obj).__name__} has none of {names}")
