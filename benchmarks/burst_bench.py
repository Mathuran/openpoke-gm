"""Offline burst and idle-heartbeat benchmark ($0, deterministic, no LLM, no network).

Burst: N execution agents finish close together. Before = the original code, where every batch
result started its own interaction agent turn with `asyncio.create_task`; after = the event queue (one consumer,
adaptive settle window: closes after 0.3 s of quiet, 1.5 s at most). The same driver
(`burst_driver.py`) runs three ways:

- `original`: against a `git archive` of the baseline branch, so it is the real old code;
- `legacy`:   against this tree with the original dispatch put back (a model of the old path;
              used when the baseline branch is not in the clone, and cross-checked against `original`);
- `event_queue`: against this tree as it is.

Only the execution agents and the model are stubbed. An interaction agent turn makes two LLM calls (reply, then
stop), the fewest a reply needs, so LLM counts are a lower bound; real models add `wait` calls per turn.

Idle heartbeat: one idle hour of 5-minute ticks; counts gate-2 (Jev/LLM) calls. Target: 0.

    python -m benchmarks.burst_bench
"""

from __future__ import annotations

import asyncio
import json
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

from server.services.conversation.event_queue import EventQueue
from server.services.conversation.heartbeat import Heartbeat, Signals

ROOT = Path(__file__).resolve().parent.parent
DRIVER = Path(__file__).with_name("burst_driver.py")
BASELINE_REFS = ("reference/openpoke-baseline-2026-12-04", "origin/reference/openpoke-baseline-2026-12-04")
GAPS = (
    0.1,
    0.25,
    0.4,
)  # seconds between results: well inside the 0.3 s quiet gap, just inside it, outside it. A synthetic best case: no real agents finish this close together
AGENTS = 10
SEEDS = (0, 1, 2)  # realistic arrivals: each seed draws a different set of agent run times
REAL = [
    "--arrivals",
    "lognormal",
    "--median",
    "6",
    "--sigma",
    "0.6",
    "--llm-latency",
    "2.5",
]  # LLM-bound agents: log-normal run time (median 6 s), 2.5 s per model call
USER_AT = 8  # seconds in: a person's message arrives in the middle of the realistic burst


def baseline_ref() -> str | None:
    """The baseline branch's name in this clone, or None."""

    for ref in BASELINE_REFS:
        if (
            subprocess.run(
                ["git", "rev-parse", "--verify", "-q", f"{ref}^{{commit}}"], cwd=ROOT, capture_output=True
            ).returncode
            == 0
        ):
            return ref
    return None


def baseline_tree(into: Path) -> Path | None:
    """Extract the original `server/` from the baseline branch into `into`; None if the branch is not in this clone."""

    ref = baseline_ref()
    if ref is None:
        return None
    archive = subprocess.run(["git", "archive", ref, "server"], cwd=ROOT, capture_output=True, check=True)
    subprocess.run(["tar", "-x", "-C", str(into)], input=archive.stdout, check=True)
    shutil.copy(DRIVER, into / DRIVER.name)
    return into


async def run_driver(tree: Path, *flags: str) -> dict[str, Any]:
    """Run the driver with `tree` as the working directory (so `import server` finds that tree)."""

    script = tree / DRIVER.name if (tree / DRIVER.name).exists() else DRIVER
    proc = await asyncio.create_subprocess_exec(
        sys.executable,
        str(script),
        *flags,
        cwd=str(tree),
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    out, err = await proc.communicate()
    if proc.returncode:
        raise RuntimeError(f"burst driver failed in {tree}: {err.decode()[-1500:]}")
    return json.loads(out.decode().strip().splitlines()[-1])


async def burst_runs(workdir: Path, agents: int = AGENTS) -> dict[str, Any]:
    """Old vs new for the independent-results burst (a sweep over spacing), a lone result, and agents sharing one batch."""

    base = baseline_tree(workdir)
    plans: dict[str, Any] = {}

    def add(name: str, *flags: str, tree: Path | None = None) -> None:
        plans[name] = run_driver(tree or ROOT, *flags, "--agents", str(agents))

    for gap in GAPS:
        g = ["--gap", str(gap)]
        add(f"new gap={gap}", *g)
        add(f"legacy gap={gap}", *g, "--legacy-dispatch")
        if base:
            add(f"original gap={gap}", *g, tree=base)
    for seed in SEEDS:  # realistic arrivals: independent results (trigger runs, later agents) whose run times are LLM-bound and spread over seconds
        r = ["--seed", str(seed), *REAL]
        add(f"new real seed={seed}", *r)
        add(f"legacy real seed={seed}", *r, "--legacy-dispatch")
        if base:
            add(f"original real seed={seed}", *r, tree=base)
    add("new real+user seed=0", "--seed", "0", *REAL, "--user-at", str(USER_AT))
    shared = ["--shared-batch", "--gap", "0.1"]
    add("new shared", *shared)
    add("legacy shared", *shared, "--legacy-dispatch")
    plans["new lone"] = run_driver(ROOT, "--agents", "1")
    plans["legacy lone"] = run_driver(ROOT, "--agents", "1", "--legacy-dispatch")
    if base:
        add("original shared", *shared, tree=base)
        plans["original lone"] = run_driver(base, "--agents", "1")
    gate = asyncio.Semaphore(4)  # the runs are timed; keep CPU contention modest

    async def limited(coro):
        async with gate:
            return await coro

    done = await asyncio.gather(*(limited(c) for c in plans.values()))
    return {"agents": agents, "has_original": base is not None, "runs": dict(zip(plans, done))}


async def idle_hour(ticks: int = 12) -> dict[str, int]:
    gate2_calls = 0

    async def gate2(_state):
        nonlocal gate2_calls
        gate2_calls += 1
        return 0.9

    hb = Heartbeat(
        event_queue=EventQueue(runner=_noop, settle_seconds=0),
        interval=0,
        signals=lambda _i: Signals(user_quiet=True),
        gate2=gate2,
    )
    for _ in range(ticks):
        await hb.tick()
    return {"ticks": ticks, "llm_calls": gate2_calls}


async def _noop(_events) -> None:
    return None


async def main() -> dict[str, Any]:
    with tempfile.TemporaryDirectory(prefix="burst-baseline-") as tmp:
        burst = await burst_runs(Path(tmp))
    return {"burst": burst, "idle_hour": await idle_hour()}


def old_of(runs: dict[str, Any], suffix: str) -> dict[str, Any]:
    """The real original code's run if it was available, else the model of it."""

    return runs.get(f"original {suffix}") or runs[f"legacy {suffix}"]


def added_latency(runs: dict[str, Any], suffix: str) -> dict[str, float]:
    """What the settle window costs, same scenario: new minus old, on three clocks (seconds)."""

    old, new = old_of(runs, suffix), runs[f"new {suffix}"]
    return {
        "first_reply": round(
            new["first_reply_s"] - new["first_result_s"] - (old["first_reply_s"] - old["first_result_s"]), 2
        ),
        "last_result_to_last_reply": round(
            (new["last_reply_s"] - new["last_result_s"]) - (old["last_reply_s"] - old["last_result_s"]), 2
        ),
    }


def real_rows(runs: dict[str, Any]) -> list[str]:
    """One row per seed: the old code's turns / overlap vs the event queue's, and what the sequential turns cost in latency."""

    rows = []
    for seed in SEEDS:
        key = f"real seed={seed}"
        if f"new {key}" not in runs:
            continue
        o, n = old_of(runs, key), runs[f"new {key}"]
        late = round((n["last_reply_s"] - n["last_result_s"]) - (o["last_reply_s"] - o["last_result_s"]), 1)
        rows.append(
            f"| seed {seed}: results spread over {n['last_result_s'] - n['first_result_s']:.0f} s | {o['interaction_turns']} / {o['llm_calls']} / {o['user_messages']} (up to {o['peak_concurrent_turns']} talking at once) "
            f"| {n['interaction_turns']} / {n['llm_calls']} / {n['user_messages']} ({n['peak_concurrent_turns']} at a time) | {late:+.1f} s |"
        )
    return rows


def table(r: dict[str, Any]) -> str:
    runs, agents = r["burst"]["runs"], r["burst"]["agents"]
    source = (
        "the original code (baseline branch)"
        if r["burst"]["has_original"]
        else "a model of the original dispatch (baseline branch not in this clone)"
    )
    lines = [
        f"Old = {source}; new = the event queue with its default adaptive settle (0.3 s quiet gap, 1.5 s cap). Execution agents and the model are stubbed; an interaction agent turn is 2 LLM calls (a lower bound).",
        "",
        f"| {agents} results arriving every... | Old: turns / LLM calls / messages | New: turns / LLM calls / messages |",
        "|---|---|---|",
    ]
    for gap in GAPS:
        o, n = old_of(runs, f"gap={gap}"), runs[f"new gap={gap}"]
        lines.append(
            f"| {gap * 1000:.0f} ms (separate batches) | {o['interaction_turns']} / {o['llm_calls']} / {o['user_messages']} | {n['interaction_turns']} / {n['llm_calls']} / {n['user_messages']} |"
        )
    o, n = old_of(runs, "shared"), runs["new shared"]
    lines.append(
        f"| 100 ms, {agents} agents in one batch (same interaction agent turn) | {o['interaction_turns']} / {o['llm_calls']} / {o['user_messages']} | {n['interaction_turns']} / {n['llm_calls']} / {n['user_messages']} |"
    )
    a = added_latency(runs, "gap=0.1")
    lone = added_latency(runs, "lone")
    lines += [
        "",
        "| Latency added by the settle window | Seconds |",
        "|---|---|",
        f"| One lone result: result to reply | +{lone['last_result_to_last_reply']:.2f} |",
        f"| {agents}-agent burst at 100 ms: last result to the (single) reply | +{a['last_result_to_last_reply']:.2f} |",
        f"| {agents}-agent burst at 100 ms: first result to the first reply | +{a['first_reply']:.2f} |",
        "",
        "",
        *(
            [
                f"Realistic arrivals: {agents} independent results, each agent's run time log-normal (median 6 s, spread 0.6) and 2.5 s per model call, so the results spread over about 15 s. "
                "The 100 to 400 ms rows above are a synthetic best case.",
                "",
                "| Seed | Old: turns / LLM calls / messages | New: turns / LLM calls / messages | Last result to last reply, new minus old |",
                "|---|---|---|---|",
                *real_rows(runs),
            ]
            if any(k.startswith("new real seed") for k in runs)
            else []
        ),
        *(
            [
                f"| A user message {USER_AT} s into the burst waits | {runs['new real+user seed=0']['user_wait_s'] * 1000:.0f} ms before the interaction agent takes it (new tree only: the old code has no event queue) | | |"
            ]
            if runs.get("new real+user seed=0", {}).get("user_wait_s") is not None
            else []
        ),
        "",
        "| Scenario | Events | Interaction agent turns | LLM calls from heartbeat |",
        "|---|---|---|---|",
        f"| Idle hour ({r['idle_hour']['ticks']} ticks) | 0 | 0 | {r['idle_hour']['llm_calls']} |",
    ]
    return "\n".join(lines)


if __name__ == "__main__":
    print(table(asyncio.run(main())))
