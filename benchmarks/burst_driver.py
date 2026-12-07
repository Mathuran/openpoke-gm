"""One burst scenario, run against whichever OpenPoke tree the current directory holds. No LLM, no network.

This file imports nothing from `benchmarks`, so `burst_bench` can copy it into a checkout of the
original code (`git archive` of the baseline branch) and run it there, then run the very same file
against the current tree. The real `ExecutionBatchManager`, the real dispatch and the real
`InteractionAgentRuntime` loop run in both; only execution agents and the model are stubbed.

Stub model: an interaction agent turn makes two LLM calls, `send_message_to_user` and then a plain stop. That is
the fewest calls a reply needs, so LLM calls here are a lower bound (real models add `wait` calls).

    cd <tree> && python burst_driver.py --agents 10 --gap 0.1 [--shared-batch] [--legacy-dispatch]
    cd <tree> && python burst_driver.py --agents 10 --arrivals lognormal --llm-latency 2.5 [--user-at 8]

Prints one JSON object. Which code path runs is detected from the tree:
- tree has `server/services/conversation/event_queue.py`: results go through the event queue (new), unless
  `--legacy-dispatch` puts the original `create_task` dispatch back on the new tree (a model of the old path);
- otherwise the tree is the original code and its own dispatch runs.

Arrivals: `--arrivals gap` finishes agent i at 0.05 + i * gap seconds (a synthetic best case: results far closer together than any
real agents). `--arrivals lognormal` draws each agent's run time from a log-normal (median `--median` s, spread `--sigma`, seeded),
which is what LLM-bound agents look like, and pairs with `--llm-latency 2.5` (a real model's seconds per call).
`--user-at S` (new tree only) sends a user message S seconds in and reports how long it waited before the interaction agent took it.
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import json
import math
import os
import random
import shutil
import sys
import tempfile
import time
from unittest import mock

LLM_LATENCY = 0.3


async def run(
    agents: int,
    gap: float,
    shared: bool,
    legacy: bool,
    llm_latency: float,
    arrivals: str = "gap",
    seed: int = 0,
    median: float = 6.0,
    sigma: float = 0.6,
    user_at: float = 0.0,
) -> dict:
    os.environ["OPENPOKE_JEV"] = "off"
    sys.path.insert(0, os.getcwd())

    from server.agents.execution_agent import batch_manager as bm
    from server.agents.execution_agent.runtime import ExecutionResult
    from server.agents.interaction_agent import runtime as irt

    try:
        from server.services.conversation import event_queue as event_queue_mod
    except ImportError:
        event_queue_mod = None  # the original code: no queue
    new_path = event_queue_mod is not None and not legacy

    t0 = time.monotonic()
    now = lambda: round(time.monotonic() - t0, 3)  # noqa: E731
    state = {"turns": 0, "llm_calls": 0, "active": 0, "peak": 0}
    result_at, turn_start, reply_at = [], [], []

    rng = random.Random(seed)
    # lognormal: how long each agent runs (LLM-bound work: most finish in seconds, a few take much longer); gap: a synthetic best case
    durations = [max(0.2, rng.lognormvariate(math.log(median), sigma)) for _ in range(agents)]

    class FakeExec:  # gap mode: agent i finishes at 0.05 + i * gap seconds; lognormal mode: after its own drawn run time
        def __init__(self, agent_name: str) -> None:
            self.agent_name = agent_name

        async def execute(self, instructions: str) -> ExecutionResult:
            i = int(self.agent_name.split("-")[1])
            await asyncio.sleep(0.05 + i * gap if arrivals == "gap" else durations[i])
            result_at.append(now())
            return ExecutionResult(agent_name=self.agent_name, success=True, response="done")

    async def llm(self, system_prompt, messages):  # replaces the interaction agent's model call, in either tree
        state["llm_calls"] += 1
        await asyncio.sleep(llm_latency)
        if messages and messages[-1].get("role") == "tool":
            return {"choices": [{"message": {"content": ""}}]}
        reply_at.append(now())
        call = {
            "id": "c1",
            "type": "function",
            "function": {"name": "send_message_to_user", "arguments": json.dumps({"message": "all done"})},
        }
        return {"choices": [{"message": {"content": "", "tool_calls": [call]}}]}

    user = {"sent": None, "picked_up": None}

    async def send_user_message() -> None:
        await asyncio.sleep(user_at)
        user["sent"] = time.monotonic()
        await event_queue_mod.submit(event_queue_mod.InboundEvent(kind="user", text="hey, any news?"))
        while any(
            e.kind == "user" for e in event_queue_mod.get_event_queue().pending()
        ):  # taken by a new turn or by the running turn's steering
            await asyncio.sleep(0.01)
        user["picked_up"] = time.monotonic()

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

    async def legacy_dispatch(
        self, payload, *_
    ):  # the original code's dispatch: one task, one interaction agent turn, per batch
        runtime = irt.InteractionAgentRuntime()
        tasks.append(asyncio.get_running_loop().create_task(count_turn(runtime.handle_execution_message(payload))))

    patches = [
        mock.patch.object(bm, "ExecutionAgentRuntime", FakeExec),
        mock.patch.object(irt.InteractionAgentRuntime, "_make_llm_call", llm),
    ]
    if event_queue_mod is None:  # original tree: keep its own dispatch, count the turns it starts
        original_name = "handle_agent_message"  # the original tree's name: this file also runs there, unrenamed
        original = getattr(irt.InteractionAgentRuntime, original_name)

        async def counted(self, payload):
            await count_turn(original(self, payload))

        patches.append(mock.patch.object(irt.InteractionAgentRuntime, original_name, counted))
    elif legacy:
        patches.append(mock.patch.object(bm.ExecutionBatchManager, "_dispatch_to_interaction_agent", legacy_dispatch))
    else:

        async def runner(events):
            await count_turn(irt.InteractionAgentRuntime().handle_events(events))

        event_queue_mod.set_event_queue(
            event_queue_mod.EventQueue(runner=runner)
        )  # default settle: 1.5 s cap, 0.3 s quiet gap
        patches.append(mock.patch.object(irt, "render_jev_working_set", mock.AsyncMock(return_value=None)))

    def new_manager():
        # `kind` only exists on the new tree (it tags event queue events); the original takes no arguments.
        return bm.ExecutionBatchManager(kind="trigger") if event_queue_mod is not None else bm.ExecutionBatchManager()

    names = [f"agent-{i}" for i in range(agents)]
    with contextlib.ExitStack() as stack:
        for p in patches:
            stack.enter_context(p)
        if shared:
            manager = new_manager()
            jobs = [manager.execute_agent(n, "go") for n in names]
        else:  # each result is its own batch, the way every trigger run and every later agent finishes
            jobs = [new_manager().execute_agent(n, "go") for n in names]
        user_task = asyncio.get_running_loop().create_task(send_user_message()) if (user_at and new_path) else None
        await asyncio.gather(*jobs)
        # Let everything drain: settle window (new path) plus the slowest possible chain of turns.
        await asyncio.sleep((1.5 if new_path else 0) + llm_latency * 3)
        if tasks:
            await asyncio.gather(*tasks)
        if user_task is not None:
            await user_task
        for _ in range(
            int((llm_latency * 2 * agents + 5) / 0.05)
        ):  # the event queue consumer may still be mid-turn: up to one turn per result
            if state["active"] == 0 and (
                event_queue_mod is None or legacy or not event_queue_mod.get_event_queue().pending()
            ):
                break
            await asyncio.sleep(0.05)
        if new_path:
            await event_queue_mod.get_event_queue().close()
            event_queue_mod.set_event_queue(None)

    return {
        "path": "event_queue"
        if new_path
        else ("legacy-dispatch-on-new-tree" if legacy and event_queue_mod else "original-code"),
        "agents": agents,
        "gap": gap,
        "shared_batch": shared,
        "interaction_turns": state["turns"],
        "llm_calls": state["llm_calls"],
        "user_messages": len(reply_at),
        "peak_concurrent_turns": state["peak"],
        "first_result_s": min(result_at),
        "last_result_s": max(result_at),
        "first_reply_s": min(reply_at) if reply_at else None,
        "last_reply_s": max(reply_at) if reply_at else None,
        "first_turn_start_s": min(turn_start) if turn_start else None,
        "arrivals": arrivals,
        "llm_latency": llm_latency,
        "user_wait_s": round(user["picked_up"] - user["sent"], 3) if user["picked_up"] else None,
    }


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--agents", type=int, default=10)
    ap.add_argument("--gap", type=float, default=0.1, help="seconds between consecutive agents finishing")
    ap.add_argument(
        "--shared-batch",
        action="store_true",
        help="one batch manager for all agents (agents spawned by one interaction agent turn)",
    )
    ap.add_argument("--legacy-dispatch", action="store_true")
    ap.add_argument("--llm-latency", type=float, default=LLM_LATENCY)
    ap.add_argument("--arrivals", choices=["gap", "lognormal"], default="gap")
    ap.add_argument("--seed", type=int, default=0)
    ap.add_argument("--median", type=float, default=6.0, help="lognormal arrivals: median agent run time, seconds")
    ap.add_argument("--sigma", type=float, default=0.6, help="lognormal arrivals: spread")
    ap.add_argument("--user-at", type=float, default=0.0, help="new tree only: a user message this many seconds in")
    a = ap.parse_args()
    # Keep stdout clean: the app's logger prints to it.
    import logging

    logging.disable(logging.CRITICAL)
    # A data directory the caller did not choose is private to this run and removed at the end (B3-08).
    own_dir = None if os.environ.get("OPENPOKE_DATA_DIR") else tempfile.mkdtemp(prefix="burst-")
    if own_dir:
        os.environ["OPENPOKE_DATA_DIR"] = own_dir
    try:
        with contextlib.redirect_stdout(sys.stderr):
            out = asyncio.run(
                run(
                    a.agents,
                    a.gap,
                    a.shared_batch,
                    a.legacy_dispatch,
                    a.llm_latency,
                    a.arrivals,
                    a.seed,
                    a.median,
                    a.sigma,
                    a.user_at,
                )
            )
    finally:
        if own_dir:
            shutil.rmtree(own_dir, ignore_errors=True)
    print(json.dumps(out))


if __name__ == "__main__":
    main()
