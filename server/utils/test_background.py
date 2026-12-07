from __future__ import annotations

import asyncio
import gc

from .background import _BACKGROUND_TASKS, spawn_background


async def test_task_survives_garbage_collection_and_is_released_when_done():
    gate = asyncio.Event()
    results: list[str] = []

    async def work() -> str:
        await gate.wait()
        results.append("done")
        return "ok"

    before = set(_BACKGROUND_TASKS)
    spawn_background(work(), name="test-background")
    (task,) = _BACKGROUND_TASKS - before
    gc.collect()
    gate.set()
    assert await task == "ok"
    await asyncio.sleep(0)  # let the done-callback run
    assert results == ["done"]
    assert task not in _BACKGROUND_TASKS
