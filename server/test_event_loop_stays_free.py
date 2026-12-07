"""A slow Gmail (Composio) call must not freeze the server (review S2-06, S3-02).

The Composio SDK blocks. Each test runs one real code path with a blocking stand-in for the call and a 10 ms ticker
beside it; the ticker's worst gap is how long the event loop was held.
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Awaitable, Callable
from typing import Any

import httpx
import pytest
from fastapi.responses import JSONResponse

from server.agents.execution_agent import runtime as execution_runtime
from server.agents.execution_agent.tasks.search_email import tool as search_tool
from server.app import app
from server.routes import gmail as gmail_routes
from server.services.gmail import important_email_watcher as iw
from server.services.gmail.seen_store import GmailSeenStore

BLOCK_SECONDS = 0.4
MAX_STALL_SECONDS = 0.15  # well under the blocking time; the ticker itself ticks every 10 ms


async def worst_stall(work: Callable[[], Awaitable[object]]) -> float:
    loop = asyncio.get_running_loop()
    gaps: list[float] = []
    stop = asyncio.Event()

    async def ticker() -> None:
        last = loop.time()
        while not stop.is_set():
            await asyncio.sleep(0.01)
            now = loop.time()
            gaps.append(now - last)
            last = now

    task = loop.create_task(ticker())
    await asyncio.sleep(0.05)  # the ticker is running
    try:
        await work()
    finally:
        stop.set()
        await task
    return max(gaps)


def blocking_call(*args: Any, **kwargs: Any) -> dict[str, Any]:
    time.sleep(BLOCK_SECONDS)
    return {"data": {"messages": []}}


async def test_the_watcher_poll_does_not_hold_the_loop_while_gmail_answers(
    tmp_path: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    watcher = iw.ImportantEmailWatcher(seen_store=GmailSeenStore(tmp_path / "seen.json"))
    watcher._has_seeded_initial_snapshot = True
    monkeypatch.setattr(iw, "get_active_gmail_user_id", lambda: "u")
    monkeypatch.setattr(iw, "execute_gmail_tool", blocking_call)

    assert await worst_stall(watcher._poll_once) < MAX_STALL_SECONDS


async def test_an_execution_tool_that_blocks_does_not_hold_the_loop(monkeypatch: pytest.MonkeyPatch) -> None:
    runtime = execution_runtime.ExecutionAgentRuntime.__new__(execution_runtime.ExecutionAgentRuntime)
    runtime.tool_registry = {"slow": blocking_call}

    async def run() -> None:
        assert await runtime._execute_tool("slow", {}) == (True, {"data": {"messages": []}})

    assert await worst_stall(run) < MAX_STALL_SECONDS


async def test_async_and_sync_tools_still_return_their_results() -> None:
    runtime = execution_runtime.ExecutionAgentRuntime.__new__(execution_runtime.ExecutionAgentRuntime)

    async def coroutine_tool(x: int) -> int:
        return x + 1

    def returns_a_coroutine(x: int) -> Awaitable[int]:  # what the trigger tools' bound wrapper does for an async tool
        return coroutine_tool(x)

    def broken() -> None:
        raise RuntimeError("no network")

    runtime.tool_registry = {
        "sync": lambda x: x * 2,
        "async": coroutine_tool,
        "wrapped": returns_a_coroutine,
        "broken": broken,
    }

    assert await runtime._execute_tool("sync", {"x": 2}) == (True, 4)
    assert await runtime._execute_tool("async", {"x": 2}) == (True, 3)
    assert await runtime._execute_tool("wrapped", {"x": 2}) == (True, 3)
    assert await runtime._execute_tool("broken", {}) == (False, {"error": "no network"})
    assert await runtime._execute_tool("missing", {}) == (False, {"error": "Unknown tool: missing"})


async def test_the_email_search_does_not_hold_the_loop(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(search_tool, "execute_gmail_tool", blocking_call)

    async def search() -> None:
        result = await search_tool._perform_search(
            arguments={"query": "invoice"}, queries=[], emails={}, composio_user_id="u"
        )
        assert result.status == "success"

    assert await worst_stall(search) < MAX_STALL_SECONDS


@pytest.mark.parametrize("name", ["gmail_connect", "gmail_status", "gmail_disconnect"])
def test_the_gmail_routes_are_plain_functions_so_fastapi_runs_them_in_its_thread_pool(name: str) -> None:
    assert not asyncio.iscoroutinefunction(getattr(gmail_routes, name))


async def test_a_slow_gmail_status_request_does_not_hold_the_loop(monkeypatch: pytest.MonkeyPatch) -> None:
    def slow_status(payload: object) -> JSONResponse:
        time.sleep(BLOCK_SECONDS)
        return JSONResponse({"ok": True})

    monkeypatch.setattr(gmail_routes, "fetch_status", slow_status)

    async def request() -> None:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as http:
            response = await http.post("/api/v1/gmail/status", json={"user_id": "u"})
        assert response.json() == {"ok": True}

    assert await worst_stall(request) < MAX_STALL_SECONDS
