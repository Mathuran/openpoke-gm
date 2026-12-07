"""Fire-and-forget tasks that cannot be garbage collected while they run."""

from __future__ import annotations

import asyncio
from collections.abc import Coroutine
from typing import Any

# asyncio keeps only a weak reference to a running task, so a task nobody holds can disappear mid-run.
_BACKGROUND_TASKS: set[asyncio.Task[Any]] = set()


def spawn_background(
    coro: Coroutine[Any, Any, Any],
    *,
    name: str | None = None,
    loop: asyncio.AbstractEventLoop | None = None,
) -> None:
    """Start *coro* on the running (or given) loop and keep a strong reference until it finishes."""

    task = (loop or asyncio.get_running_loop()).create_task(coro, name=name)
    _BACKGROUND_TASKS.add(task)
    task.add_done_callback(_BACKGROUND_TASKS.discard)
