"""One burst scenario, run against whichever OpenPoke tree the current directory holds. No LLM, no network.

This file imports nothing from `benchmarks`, so `burst_bench` can copy it into a checkout of the
original code (`git archive` of the baseline branch) and run it there, then run the very same file
against the current tree. The real `ExecutionBatchManager`, the real dispatch and the real
`InteractionAgentRuntime` loop run in both; only execution agents and the model are stubbed.

Stub model: a talker turn makes two LLM calls, `send_message_to_user` and then a plain stop. That is
the fewest calls a reply needs, so LLM calls here are a lower bound (real models add `wait` calls).

    cd <tree> && python burst_driver.py --agents 10 --gap 0.1 [--shared-batch] [--legacy-dispatch]

Prints one JSON object. Which code path runs is detected from the tree:
- tree has `server/services/conversation/inbox.py`: results go through the inbox (new), unless
  `--legacy-dispatch` puts the original `create_task` dispatch back on the new tree (a model of the old path);
- otherwise the tree is the original code and its own dispatch runs.
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import json
import os
import sys
import tempfile
import time
from pathlib import Path
from unittest import mock

LLM_LATENCY = 0.3


async def run(agents: int, gap: float, shared: bool, legacy: bool, llm_latency: float) -> dict:
    os.environ.setdefault("OPENPOKE_DATA_DIR", tempfile.mkdtemp(prefix="burst-"))
    os.environ["OPENPOKE_JEV"] = "off"
    sys.path.insert(0, os.getcwd())

    from server.agents.execution_agent import batch_manager as bm
    from server.agents.execution_agent.runtime import ExecutionResult
    from server.agents.interaction_agent import runtime as irt

    try:
        from server.services.conversation import inbox as inbox_mod
    except ImportError:
        inbox_mod = None  # the original code: no queue
    new_path = inbox_mod is not None and not legacy

    t0 = time.monotonic()
    now = lambda: round(time.monotonic() - t0, 3)  # noqa: E731
    state = {"turns": 0, "llm_calls": 0, "active": 0, "peak": 0}
    result_at, turn_start, reply_at = [], [], []

    class FakeExec:  # agent i finishes at 0.05 + i * gap seconds
        def __init__(self, agent_name: str) -> None:
            self.agent_name = agent_name

        async def execute(self, instructions: str) -> ExecutionResult:
            await asyncio.sleep(0.05 + int(self.agent_name.split("-")[1]) * gap)
            result_at.append(now())
            return ExecutionResult(agent_name=self.agent_name, success=True, response="done")

    async def llm(self, system_prompt, messages):  # replaces the talker's model call, in either tree
        state["llm_calls"] += 1
        await asyncio.sleep(llm_latency)
        if messages and messages[-1].get("role") == "tool":
            return {"choices": [{"message": {"content": ""}}]}
        reply_at.append(now())
        call = {"id": "c1", "type": "function", "function": {"name": "send_message_to_user", "arguments": json.dumps({"message": "all done"})}}
        return {"choices": [{"message": {"content": "", "tool_calls": [call]}}]}

    async def count_turn(coro):
        state["turns"] += 1
        turn_start.append(now())
        state["active"] += 1
        state["peak"] = max(state["peak"], state["active"])
        try:
            await coro
        finally:
            state["active"] -= 1

    tasks = []

    async def legacy_dispatch(self, payload, *_):  # the original code's dispatch: one task, one talker turn, per batch
        runtime = irt.InteractionAgentRuntime()
        tasks.append(asyncio.get_running_loop().create_task(count_turn(runtime.handle_agent_message(payload))))

    patches = [mock.patch.object(bm, "ExecutionAgentRuntime", FakeExec),
               mock.patch.object(irt.InteractionAgentRuntime, "_make_llm_call", llm)]
    if inbox_mod is None:  # original tree: keep its own dispatch, count the turns it starts
        original = irt.InteractionAgentRuntime.handle_agent_message

        async def counted(self, payload):
            await count_turn(original(self, payload))

        patches.append(mock.patch.object(irt.InteractionAgentRuntime, "handle_agent_message", counted))
    elif legacy:
        patches.append(mock.patch.object(bm.ExecutionBatchManager, "_dispatch_to_interaction_agent", legacy_dispatch))
    else:
        async def runner(events):
            await count_turn(irt.InteractionAgentRuntime().handle_events(events))

        inbox_mod.set_inbox(inbox_mod.Inbox(runner=runner))  # default settle: 1.5 s cap, 0.3 s quiet gap
        patches.append(mock.patch.object(irt, "render_jev_working_set", mock.AsyncMock(return_value=None)))

    def new_manager():
        # `event_kind` only exists on the new tree (it tags inbox events); the original takes no arguments.
        return bm.ExecutionBatchManager(event_kind="trigger") if inbox_mod is not None else bm.ExecutionBatchManager()

    names = [f"agent-{i}" for i in range(agents)]
    with contextlib.ExitStack() as stack:
        for p in patches:
            stack.enter_context(p)
        if shared:
            manager = new_manager()
            jobs = [manager.execute_agent(n, "go") for n in names]
        else:  # each result is its own batch, the way every trigger run and every later agent finishes
            jobs = [new_manager().execute_agent(n, "go") for n in names]
        await asyncio.gather(*jobs)
        # Let everything drain: settle window (new path) plus the slowest possible chain of turns.
        await asyncio.sleep((1.5 if new_path else 0) + llm_latency * 3)
        if tasks:
            await asyncio.gather(*tasks)
        for _ in range(100):  # the inbox consumer may still be mid-turn
            if state["active"] == 0 and (inbox_mod is None or legacy or not inbox_mod.get_inbox().pending()):
                break
            await asyncio.sleep(0.05)
        if new_path:
            await inbox_mod.get_inbox().close()
            inbox_mod.set_inbox(None)

    return {
        "path": "inbox" if new_path else ("legacy-dispatch-on-new-tree" if legacy and inbox_mod else "original-code"),
        "agents": agents, "gap": gap, "shared_batch": shared,
        "talker_turns": state["turns"], "llm_calls": state["llm_calls"], "user_messages": len(reply_at),
        "peak_concurrent_turns": state["peak"],
        "first_result_s": min(result_at), "last_result_s": max(result_at),
        "first_reply_s": min(reply_at) if reply_at else None, "last_reply_s": max(reply_at) if reply_at else None,
        "first_turn_start_s": min(turn_start) if turn_start else None,
    }


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--agents", type=int, default=10)
    ap.add_argument("--gap", type=float, default=0.1, help="seconds between consecutive agents finishing")
    ap.add_argument("--shared-batch", action="store_true", help="one batch manager for all agents (agents spawned by one talker turn)")
    ap.add_argument("--legacy-dispatch", action="store_true")
    ap.add_argument("--llm-latency", type=float, default=LLM_LATENCY)
    a = ap.parse_args()
    # Keep stdout clean: the app's logger prints to it.
    import logging

    logging.disable(logging.CRITICAL)
    with contextlib.redirect_stdout(sys.stderr):
        out = asyncio.run(run(a.agents, a.gap, a.shared_batch, a.legacy_dispatch, a.llm_latency))
    print(json.dumps(out))


if __name__ == "__main__":
    main()
