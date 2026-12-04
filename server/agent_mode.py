"""Which agent setup OpenPoke runs: the upgraded one ("new") or the original ("legacy").

One switch, read on every call, so it can be flipped from the web app's settings or the
environment without a restart and the benchmark can run both setups from the same code.

    new      agent directory + ranker, inbox with batching and steering, core memory,
             find_agents, heartbeat, windowed execution-agent history, prompt caching
    legacy   the original OpenPoke: name-only roster, one turn per message, no memory,
             the original system prompt and tools, whole-log execution history, no caching

Resolution order (first that is set wins):
    1. ``forced_agent_mode()`` (in-process, for tests and benchmark suites that compare setups)
    2. the saved runtime choice, ``<data dir>/agent_mode.json`` (written by the settings API)
    3. the ``OPENPOKE_AGENT_MODE`` environment variable
    4. ``new``

Bookkeeping that is not behaviour (the agent directory's cards, the conversation log) is
kept up to date in both modes, so switching back and forth never loses or corrupts state.
A switch applies from the next turn; a turn already running finishes as it started.
"""

from __future__ import annotations

import json
import os
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator, Optional, Tuple

from .config import data_dir

NEW = "new"
LEGACY = "legacy"
MODES = (NEW, LEGACY)
DEFAULT_MODE = NEW
ENV_VAR = "OPENPOKE_AGENT_MODE"

_ALIASES = {"new": NEW, "upgraded": NEW, "legacy": LEGACY, "original": LEGACY, "old": LEGACY, "baseline": LEGACY}

_forced: Optional[str] = None


def normalize_mode(value: object) -> Optional[str]:
    """``"new"`` / ``"legacy"`` for a recognised value (case-insensitive, a few aliases), else None."""

    if not isinstance(value, str):
        return None
    return _ALIASES.get(value.strip().lower())


def _state_path() -> Path:
    return data_dir() / "agent_mode.json"


def _saved_mode() -> Optional[str]:
    try:
        return normalize_mode(json.loads(_state_path().read_text(encoding="utf-8")).get("mode"))
    except (OSError, ValueError, AttributeError):
        return None


def agent_mode_with_source() -> Tuple[str, str]:
    """(mode, where it came from): ``forced``, ``settings``, ``env`` or ``default``."""

    if _forced is not None:
        return _forced, "forced"
    saved = _saved_mode()
    if saved is not None:
        return saved, "settings"
    from_env = normalize_mode(os.getenv(ENV_VAR))
    if from_env is not None:
        return from_env, "env"
    return DEFAULT_MODE, "default"


def get_agent_mode() -> str:
    return agent_mode_with_source()[0]


def is_legacy() -> bool:
    return get_agent_mode() == LEGACY


def set_agent_mode(mode: str) -> str:
    """Save the runtime choice (survives restarts, overrides the env var). Raises ValueError on an unknown mode."""

    normalized = normalize_mode(mode)
    if normalized is None:
        raise ValueError(f"unknown agent mode {mode!r}; expected one of {', '.join(MODES)}")
    path = _state_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps({"mode": normalized}), encoding="utf-8")
    os.replace(tmp, path)  # atomic: a reader never sees half a file
    return normalized


def clear_agent_mode() -> None:
    """Drop the saved choice so the env var (or the default) applies again."""

    try:
        _state_path().unlink()
    except FileNotFoundError:
        pass


@contextmanager
def forced_agent_mode(mode: str) -> Iterator[str]:
    """Pin the mode inside the block without touching what is saved (benchmark suites that compare setups, tests)."""

    global _forced
    normalized = normalize_mode(mode)
    if normalized is None:
        raise ValueError(f"unknown agent mode {mode!r}; expected one of {', '.join(MODES)}")
    previous, _forced = _forced, normalized
    try:
        yield normalized
    finally:
        _forced = previous
