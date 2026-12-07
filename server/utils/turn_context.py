"""The id of the interaction agent turn the current code runs under.

The event queue consumer sets it around each turn. Execution agents dispatched during
a turn are asyncio tasks, which copy the context when they are created, so their
LLM calls and tool calls carry the turn that dispatched them even after that
turn has ended. Outside a turn (startup, the important email watcher, tests) it is
``None``.
"""

from __future__ import annotations

import contextvars
import uuid
from collections.abc import Iterator
from contextlib import contextmanager

_TURN: contextvars.ContextVar[str | None] = contextvars.ContextVar("openpoke_turn", default=None)


def new_turn_id() -> str:
    return "t_" + uuid.uuid4().hex[:12]


def current_turn() -> str | None:
    return _TURN.get()


@contextmanager
def turn_scope(turn_id: str | None = None) -> Iterator[str]:
    """Run the block as one turn; yields the id."""

    tid = turn_id or new_turn_id()
    token = _TURN.set(tid)
    try:
        yield tid
    finally:
        _TURN.reset(token)


__all__ = ["current_turn", "new_turn_id", "turn_scope"]
