"""Offline burst and idle-heartbeat benchmark ($0, deterministic, no LLM).

Burst: N execution agents finish within a short window. Measures talker turns started by
the inbox with grouping off (settle 0: every event is its own turn, the old behaviour)
and on (settle window). Each turn is one or more talker LLM calls, so turns are the
lower bound on talker calls.
Idle heartbeat: one idle hour of 5-minute ticks; counts gate-2 (Jev/LLM) calls. Target: 0.

    python -m benchmarks.burst_bench
"""

from __future__ import annotations

import asyncio
from typing import Dict

from server.services.conversation.heartbeat import Heartbeat, Signals
from server.services.conversation.inbox import InboundEvent, Inbox


async def burst(n: int = 10, settle: float = 0.0, gap: float = 0.01, turn_time: float = 0.005) -> Dict[str, int]:
    seen = []

    async def runner(events):
        seen.append(len(events))
        await asyncio.sleep(turn_time)

    inbox = Inbox(runner=runner, settle_seconds=settle)
    for i in range(n):
        await inbox.submit(InboundEvent(kind="agent", text=f"agent {i} done"))
        await asyncio.sleep(gap)
    await asyncio.sleep(settle + 0.1)
    await inbox.close()
    return {"events": n, "turns": inbox.turns_started, "events_delivered": sum(seen)}


async def idle_hour(ticks: int = 12) -> Dict[str, int]:
    gate2_calls = 0

    async def gate2(_state):
        nonlocal gate2_calls
        gate2_calls += 1
        return 0.9

    hb = Heartbeat(inbox=Inbox(runner=_noop, settle_seconds=0), interval=0,
                   signals=lambda _i: Signals(user_quiet=True), gate2=gate2)
    for _ in range(ticks):
        await hb.tick()
    return {"ticks": ticks, "llm_calls": gate2_calls}


async def _noop(_events) -> None:
    return None


async def main() -> Dict[str, Dict[str, int]]:
    return {
        "burst_off": await burst(settle=0.0),
        "burst_on": await burst(settle=0.2),
        "idle_hour": await idle_hour(),
    }


def table(r: Dict[str, Dict[str, int]]) -> str:
    return "\n".join([
        "| Scenario | Events | Talker turns | LLM calls from heartbeat |",
        "|---|---|---|---|",
        f"| 10-agent burst, no grouping (old) | {r['burst_off']['events']} | {r['burst_off']['turns']} | - |",
        f"| 10-agent burst, inbox grouping (new) | {r['burst_on']['events']} | {r['burst_on']['turns']} | - |",
        f"| Idle hour (12 ticks) | 0 | 0 | {r['idle_hour']['llm_calls']} |",
    ])


if __name__ == "__main__":
    print(table(asyncio.run(main())))
