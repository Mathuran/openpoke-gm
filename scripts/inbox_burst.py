"""Burst script: 10 execution agents finish close together. Count talker turns and LLM calls.

before: the pre-inbox dispatch (every batch/trigger result starts its own talker turn
        via create_task, turns overlap).
after:  the conversation inbox (one consumer, settle window, grouped turn).

Execution agents and the talker LLM are stubbed so the run is deterministic and free;
the real ExecutionBatchManager, Inbox and InteractionAgentRuntime.handle_events code
paths run. Each of the 10 agents is fired the way a trigger fires (its own batch
manager), finishing 0-900 ms apart.

    .venv/bin/python scripts/inbox_burst.py [--agents 10] [--settle 1.5]
"""

from __future__ import annotations

import argparse
import contextlib
import asyncio
import json
import sys
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from server.agents.execution_agent import batch_manager as bm  # noqa: E402
from server.agents.execution_agent.runtime import ExecutionResult  # noqa: E402
from server.agents.interaction_agent import runtime as irt  # noqa: E402
from server.services.conversation import inbox as inbox_mod  # noqa: E402

LLM_LATENCY = 0.3


class Counter:
    def __init__(self) -> None:
        self.turns = 0
        self.llm_calls = 0
        self.active = 0
        self.peak_concurrent_turns = 0


def fake_exec_runtime(delays):
    class _Runtime:
        def __init__(self, agent_name: str) -> None:
            self.agent_name = agent_name

        async def execute(self, instructions: str) -> ExecutionResult:
            await asyncio.sleep(delays[self.agent_name])
            return ExecutionResult(agent_name=self.agent_name, success=True, response="done")

    return _Runtime


class _Log:
    def __getattr__(self, name):
        return lambda *a, **k: ""


def make_talker(counter: Counter):
    rt = irt.InteractionAgentRuntime.__new__(irt.InteractionAgentRuntime)
    rt.model, rt.api_key, rt.tool_schemas = "stub", "stub", []
    rt.settings = mock.Mock(summarization_enabled=False)
    rt.conversation_log = _Log()

    async def llm(system_prompt, messages):
        counter.llm_calls += 1
        await asyncio.sleep(LLM_LATENCY)
        return {"choices": [{"message": {"content": "ok"}}]}

    rt._make_llm_call = llm
    return rt


async def run(mode: str, agents: int, settle: float) -> Counter:
    counter = Counter()
    delays = {f"agent-{i}": 0.1 + 0.9 * i / max(agents - 1, 1) for i in range(agents)}

    async def turn(events_or_payload):
        counter.turns += 1
        counter.active += 1
        counter.peak_concurrent_turns = max(counter.peak_concurrent_turns, counter.active)
        try:
            rt = make_talker(counter)
            if mode == "before":
                await rt.handle_agent_message(events_or_payload)
            else:
                await rt.handle_events(events_or_payload)
        finally:
            counter.active -= 1

    tasks = []

    async def old_dispatch(self, payload):  # pre-inbox behaviour
        tasks.append(asyncio.get_running_loop().create_task(turn(payload)))

    patches = [
        mock.patch.object(bm, "ExecutionAgentRuntime", fake_exec_runtime(delays)),
        mock.patch.object(irt, "build_system_prompt", lambda: "sys"),
        mock.patch.object(
            irt,
            "prepare_message_with_history",
            lambda t, h, message_type="user": [
                {"role": "user", "content": f"<new_user_message>\n{t}\n</new_user_message>"}
            ],
        ),
    ]
    if mode == "before":
        patches.append(mock.patch.object(bm.ExecutionBatchManager, "_dispatch_to_interaction_agent", old_dispatch))
    else:
        inbox_mod.set_inbox(inbox_mod.Inbox(runner=turn, settle_seconds=settle))

    with contextlib.ExitStack() as stack:
        for p in patches:
            stack.enter_context(p)
        await asyncio.gather(
            *(bm.ExecutionBatchManager(event_kind="trigger").execute_agent(n, "go") for n in delays)
        )
        await asyncio.sleep(settle + LLM_LATENCY * 3)
        if tasks:
            await asyncio.gather(*tasks)
    if mode == "after":
        await inbox_mod.get_inbox().close()
        inbox_mod.set_inbox(None)
    return counter


async def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--agents", type=int, default=10)
    ap.add_argument("--settle", type=float, default=1.5)
    args = ap.parse_args()
    out = {}
    for mode in ("before", "after"):
        c = await run(mode, args.agents, args.settle)
        out[mode] = {
            "talker_turns": c.turns,
            "talker_llm_calls": c.llm_calls,
            "peak_concurrent_turns": c.peak_concurrent_turns,
        }
    print(json.dumps({"agents": args.agents, "settle_seconds": args.settle, **out}, indent=2))


if __name__ == "__main__":
    asyncio.run(main())
