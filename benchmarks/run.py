"""OpenPoke benchmark CLI.

  python -m benchmarks.run --profile stub                          # offline, free: verifies the harness
  python -m benchmarks.run --profile cheap --max-usd 2             # small fast model, for the dev loop
  python -m benchmarks.run --profile prod --jobs 12 --max-usd 15   # whatever production uses, 12 parallel shards
  python -m benchmarks.run plan                                    # what would a run cost / how long, and is any test redundant?
  python -m benchmarks.run calibrate --models a,b                  # which cheap model can run the agent loop?

Profiles choose the models for all five LLM roles. `prod` is whatever server/config.py (or the
OPENPOKE_*_MODEL env vars) says production uses, so the benchmark follows when production changes.
"""

from __future__ import annotations

import argparse
import asyncio
import dataclasses
import json
import logging
import os
import subprocess
import sys
import tempfile
import time
from datetime import datetime
from pathlib import Path
from typing import Any

from benchmarks import compat
from benchmarks.harness import configure_env

ALL_SUITES = [
    "scale",
    "personality",
    "workload",
    "injection",
]  # `routing` (live routing at one directory size, realistic cards), `history` (detail only in a helper's history), `sycophancy` and `human` (typing while it works, long sessions) are run on request
# Repetitions per suite when --repeat is not given: p95 needs workload reps; personality and injection are noisy but have many items.
DEFAULT_REPEAT = {
    "scale": 3,
    "routing": 1,
    "history": 1,
    "hard": 1,
    "hard_build": 1,
    "personality": 2,
    "workload": 3,
    "injection": 2,
    "sycophancy": 2,
    "human": 1,
}
BASELINE_COMMIT = "bb05877"  # last commit before any benchmark hooks were added under server/
CHEAP_MODEL = "anthropic/claude-haiku-5.5"  # same family as prod, ~20x cheaper; `calibrate` checks it holds up
CALIBRATION_CANDIDATES = [
    CHEAP_MODEL,
    "openai/gpt-6-luna",
    "deepseek/deepseek-v4.1-flash",
    "qwen/qwen3.7-flash",
    "google/gemini-2.5-flash-lite",
]
SEARCH_ROLE = "execution_agent_search_model"
ROLES = [
    "interaction_agent_model",
    "execution_agent_model",
    "execution_agent_search_model",
    "summarizer_model",
    "email_classifier_model",
]


def parse_args(argv: list[str]) -> argparse.Namespace:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("command", nargs="?", choices=["run", "calibrate", "plan", "combine", "credits"], default="run")
    p.add_argument("--profile", choices=["stub", "cheap", "prod"], help="default: stub (cheap for calibrate)")
    p.add_argument("--suite", default=",".join(ALL_SUITES), help="comma list of: " + ", ".join(ALL_SUITES))
    p.add_argument(
        "--repeat",
        help=f"repetitions per scenario: one number for ALL suites, or per suite like workload=3,injection=1 (default: {DEFAULT_REPEAT})",
    )
    p.add_argument(
        "--tasks", help="restrict workload tasks / personality scripts to these ids (comma list), e.g. task_chain"
    )
    p.add_argument(
        "parts", nargs="*", help="combine: results.json:suite,suite ... (take just those suites from each run)"
    )
    p.add_argument("--title", help="combine: label for the combined run")
    p.add_argument(
        "--jobs",
        type=int,
        default=1,
        help="run this many shards in parallel subprocesses (same work, same cost, less wall time)",
    )
    p.add_argument("--shard", default="0/1", help=argparse.SUPPRESS)
    p.add_argument("--model", help="override the model for ALL roles (e.g. to try a candidate production model)")
    p.add_argument(
        "--search-model",
        help="after --model: a different model for the email search step only (e.g. Haiku next to a Sonnet run)",
    )
    p.add_argument("--models", help="calibrate: comma list of candidate models (default: a built-in shortlist)")
    p.add_argument("--judge-model", help="LLM judge model (default: the production model, fixed across profiles)")
    p.add_argument(
        "--cross-check-pct",
        type=int,
        default=33,
        help="sycophancy: percent of items also scored by the Sonnet judge, to measure agreement with Jev",
    )
    p.add_argument(
        "--no-judge", action="store_true", help="skip the LLM judge (personality scores and injection judge breaks)"
    )
    p.add_argument("--max-usd", type=float, help="hard spend cap; the run stops and reports what finished")
    p.add_argument("--stub-latency", type=float, default=0.05, help="stub: simulated seconds per LLM call")
    p.add_argument("--sizes", default="0,100,500,1000", help="scale suite: directory sizes")
    p.add_argument("--history", default="0,50,99", help="scale suite: conversation lengths (messages)")
    p.add_argument("--routing-sizes", default="200", help="routing suite: directory sizes (110 labelled queries each)")
    p.add_argument(
        "--routing-file",
        help="routing suite: run a pinned routing set (python -m benchmarks.scenarios dump-routing N OUT.json), e.g. on the baseline",
    )
    p.add_argument(
        "--hard-sizes", default="40,100,200", help="hard suite: directory sizes (the first n agents of the fixture)"
    )
    p.add_argument(
        "--pace",
        choices=["human", "instant"],
        help="simulated user: human = reads, thinks and types like a person before each follow-up message; instant = sends at once "
        "(default: human for paid profiles, instant for stub)",
    )
    p.add_argument(
        "--human-profile",
        choices=["phone", "desktop"],
        default="phone",
        help="typing speed of the simulated user (about 36 or 52 words per minute)",
    )
    p.add_argument(
        "--pace-scale",
        type=float,
        default=1.0,
        help="multiply every human gap by this (1 = real time; the tests use a small value)",
    )
    p.add_argument("--seed", type=int, default=0, help="seed for the simulated user's gaps (each shard adds its index)")
    p.add_argument(
        "--mailbox",
        "--inbox",  # the earlier spelling of this flag
        dest="mailbox",
        choices=["demo", "busy"],
        default="demo",
        help="mailbox for personality, workload and sycophancy: the 8-message demo or the ~65-message busy one (the human suite always uses busy)",
    )
    p.add_argument("--msgs-per-day", type=int, default=50, help="assumed usage for the $/user/month projection")
    p.add_argument("--out", default=str(Path(__file__).parent / "results"))
    p.add_argument("-v", "--verbose", action="store_true", help="show OpenPoke's own logs")
    return p.parse_args(argv)


def repeats(args: argparse.Namespace) -> dict[str, int]:
    """Per-suite repetitions: defaults, overridden by `--repeat 2` (all suites) or `--repeat workload=3,injection=1`."""

    out = dict(DEFAULT_REPEAT)
    for part in (args.repeat or "").split(","):
        if "=" in part:
            name, value = part.split("=")
            out[name.strip()] = int(value)
        elif part.strip():
            out = {name: int(part) for name in out}
    return out


def apply_models(settings: Any, model: str | None, search_model: str | None = None) -> dict[str, str]:
    if model:
        for role in ROLES:
            if role != SEARCH_ROLE:  # search keeps its own Settings default (Haiku); --search-model overrides it
                setattr(settings, role, model)
    if search_model:
        settings.execution_agent_search_model = search_model
    return {role.replace("_model", ""): getattr(settings, role) for role in ROLES}


async def execute(args: argparse.Namespace) -> int:
    stub = None
    if args.profile == "stub":
        from benchmarks.stub_llm import StubServer

        stub = StubServer(latency=args.stub_latency)
        stub.__enter__()
        os.environ["OPENROUTER_BASE_URL"] = stub.base_url
    from server.config import PROD_MODEL, get_settings

    budget_exceeded = compat.load(
        "server.openrouter_client.metering:BudgetExceededError",
        "server.openrouter_client.metering:BudgetExceeded",
    )

    settings = get_settings()
    if args.profile == "stub":
        settings.openrouter_api_key = "stub-key"
        from benchmarks.stub_llm import install_stub_jev

        try:
            install_stub_jev()  # the Jev judge is a different endpoint from chat completions, so the stub server cannot answer it
        except ImportError:  # the pre-Jev baseline has no such client, so nothing needs stubbing
            pass
    elif not settings.openrouter_api_key:
        sys.exit("OPENROUTER_API_KEY is not set (put it in .env or the environment), or use --profile stub")
    if not args.verbose:
        logging.getLogger("openpoke.server").setLevel(logging.WARNING)

    out = stamped_dir(args.out, args.profile)
    out.mkdir(parents=True, exist_ok=True)
    os.environ["OPENPOKE_LLM_TRACE"] = str(out / "traces.jsonl")

    from benchmarks.harness import Bench
    from benchmarks.human import HumanPacer
    from benchmarks.suites import SUITES, Cfg

    judge_model = args.judge_model or (PROD_MODEL if args.profile != "stub" else "stub")
    index, total = (int(x) for x in args.shard.split("/"))
    cfg = Cfg(
        sizes=tuple(int(x) for x in args.sizes.split(",")),
        history=tuple(int(x) for x in args.history.split(",") if x),
        routing_sizes=tuple(int(x) for x in args.routing_sizes.split(",") if x),
        routing_file=args.routing_file,
        hard_sizes=tuple(int(x) for x in args.hard_sizes.split(",") if x),
        judge_model=judge_model,
        api_key=settings.openrouter_api_key,
        no_judge=args.no_judge,
        shard=(index, total),
        cross_check_pct=args.cross_check_pct,
        tasks=tuple(args.tasks.split(",")) if args.tasks else None,
        mailbox=args.mailbox,
    )
    pace = args.pace or ("instant" if args.profile == "stub" else "human")
    pacer = HumanPacer(args.human_profile, seed=args.seed + index, scale=args.pace_scale) if pace == "human" else None
    try:
        async with Bench(max_usd=args.max_usd, pacer=pacer) as bench:
            if args.command == "calibrate":
                return await calibrate(bench, cfg, settings, args)
            model = args.model or (CHEAP_MODEL if args.profile == "cheap" else None)
            models = apply_models(settings, model, args.search_model)
            results: dict[str, Any] = {}
            stopped: list[str] = []
            started = datetime.now().isoformat(timespec="seconds")
            suites = [s.strip() for s in args.suite.split(",") if s.strip()]
            for name in suites:
                if name not in SUITES:
                    sys.exit(f"unknown suite {name!r}")
                t0 = time.monotonic()
                print(f"[{name}] running...", file=sys.stderr, flush=True)
                try:
                    results[name] = await SUITES[name](bench, dataclasses.replace(cfg, repeat=repeats(args)[name]))
                except budget_exceeded as exc:
                    print(f"[{name}] stopped: {exc}", file=sys.stderr)
                    stopped.append(f"{name}: {exc}")
                    break
                print(
                    f"[{name}] done in {time.monotonic() - t0:.1f}s (spent ${bench.meter.spent(include_judge=False):.4f})",
                    file=sys.stderr,
                    flush=True,
                )
            spent = bench.meter.spent(include_judge=False)
            results["meta"] = {
                "schema_version": compat.RESULTS_SCHEMA_VERSION,
                "profile": args.profile,
                "models": models,
                "judge_model": judge_model,
                "repeat": repeats(args),
                "started": started,
                "jobs": args.jobs,
                **pin_openpoke(),
                "spent_usd": spent,
                "judge_usd": bench.meter.spent() - spent,
                "simulated_cost": args.profile == "stub",
                "msgs_per_day": args.msgs_per_day,
                "suites": suites,
                "stopped": stopped,
                "pace": pacer.summary() if pacer else {"profile": "instant"},
                "mailbox": args.mailbox,
                "guard": bench.guard.summary(),
            }
    finally:
        if stub:
            stub.__exit__()
    from benchmarks.report import render

    (out / "results.json").write_text(json.dumps(results, indent=1, default=str))
    report = render(results)
    (out / "report.md").write_text(report)
    print(report)
    print(f"Wrote {out}/report.md, results.json, traces.jsonl", file=sys.stderr)
    return 0


async def calibrate(bench: Any, cfg: Any, settings: Any, args: argparse.Namespace) -> int:
    """Can this model drive OpenPoke's tool loop? 6 turns (routing, chit-chat, drafting) per candidate model."""

    from benchmarks.report import pct, table
    from benchmarks.suites import Cfg, scale, workload

    candidates = args.models.split(",") if args.models else CALIBRATION_CANDIDATES
    if args.profile == "stub":
        candidates = ["stub-model"]
    rows = []
    for model in candidates:
        apply_models(settings, model)
        spent_before = bench.meter.spent(include_judge=False)
        ov = await scale(bench, Cfg(sizes=(10,), history=(), repeat=1))
        wl = await workload(bench, Cfg(repeat=1, tasks=("chit_chat", "draft_and_send")))
        checks = [r["outcome"] in ("correct", "correct_plus_extra") for r in ov["rows"]]
        checks += [wl_run["checks"].get(k, False) for wl_run in wl["runs"] for k in ("no_agent", "draft_to_alice")]
        turns = ov["rows"] + [t for r in wl["runs"] for t in r["turns"]]
        clean = not any(t["errors"] or t["bad_tool_args"] for t in turns)
        checks.append(clean)
        rows.append(
            [
                model,
                f"{sum(checks)}/{len(checks)}",
                "yes" if clean else "NO",
                f"{sum(t['llm_calls'] for t in turns) / len(turns):.1f}",
                f"{pct([t['ttfr'] for t in turns], 50) or 0:.2f}s",
                f"${bench.meter.spent(include_judge=False) - spent_before:.4f}",
            ]
        )
    print(
        table(
            [
                "model",
                "checks passed",
                "valid tool calls / no errors",
                "LLM calls per turn",
                "TTFR p50",
                "$ for this run",
            ],
            rows,
        )
    )
    print(
        "\nPick the cheapest model whose checks passed is within your margin of prod. Slugs/prices come from OpenRouter's /api/v1/models."
    )
    return 0


def pin_openpoke() -> dict[str, Any]:
    """Which OpenPoke was measured: commit, and what changed under server/ since before the benchmark hooks (should be hooks only)."""

    def git(*cmd: str) -> str:
        try:
            return subprocess.run(
                ["git", *cmd], capture_output=True, text=True, cwd=Path(__file__).parent.parent, timeout=20
            ).stdout.strip()
        except Exception:
            return ""

    return {
        "git_sha": git("rev-parse", "--short", "HEAD"),
        "server_diff_vs_pre_benchmark": git("diff", "--stat", BASELINE_COMMIT, "--", "server/").splitlines()[-1:]
        or ["unknown"],
    }


def merge_results(parts: list[dict[str, Any]]) -> dict[str, Any]:
    """Concatenate shard results: lists extend, dicts update; spend adds up."""

    merged: dict[str, Any] = {}
    for part in parts:
        for key, value in part.items():
            if key == "meta":
                continue
            into = merged.setdefault(key, {})
            for field, items in value.items():
                if isinstance(items, list):
                    into.setdefault(field, []).extend(items)
                else:
                    into.setdefault(field, {}).update(items)
    meta = dict(parts[0]["meta"])
    meta["stopped"] = [f"shard {i}: {m}" for i, p in enumerate(parts) for m in p["meta"].get("stopped", [])]
    paces = [p["meta"].get("pace") or {} for p in parts]
    if paces and "messages_paced" in paces[0]:  # one pacer per shard: add up what the simulated users did
        meta["pace"] = {
            **paces[0],
            "messages_paced": sum(x.get("messages_paced", 0) for x in paces),
            "simulated_seconds": round(sum(x.get("simulated_seconds", 0) for x in paces), 1),
            "slept_seconds": round(sum(x.get("slept_seconds", 0) for x in paces), 1),
            "min_gap_seconds": min(x.get("min_gap_seconds", 0) for x in paces if x.get("messages_paced"))
            if any(x.get("messages_paced") for x in paces)
            else 0.0,
        }
    guards = [p["meta"].get("guard") for p in parts if p["meta"].get("guard")]
    if guards:  # calls, failures, and the 402 waits that inflate some latencies
        meta["guard"] = {k: round(sum(g.get(k, 0) for g in guards), 1) for k in guards[0]}
    meta["spent_usd"] = sum(p["meta"]["spent_usd"] for p in parts)
    meta["judge_usd"] = sum(p["meta"]["judge_usd"] for p in parts)
    merged["meta"] = meta
    return merged


def stamped_dir(base: str | Path, profile: str, tag: str = "") -> Path:
    """``<base>/<date>-<time>-<profile>[-<tag>]-<pid>``: the pid keeps two runs started in the same second apart (B1-09)."""

    parts = [f"{datetime.now():%Y%m%d-%H%M%S}", profile, *([tag] if tag else []), str(os.getpid())]
    return Path(base) / "-".join(parts)


def run_sharded(args: argparse.Namespace) -> int:
    """Launch `--jobs` child processes (each: own data dir, meter and share of the spend cap), then merge and report."""

    out = stamped_dir(args.out, args.profile)
    procs = []
    for i in range(args.jobs):
        shard_dir = out / "shards" / str(i)
        shard_dir.mkdir(parents=True)
        cmd = [
            sys.executable,
            "-m",
            "benchmarks.run",
            "--profile",
            args.profile,
            "--suite",
            args.suite,
            "--shard",
            f"{i}/{args.jobs}",
            "--out",
            str(shard_dir),
            "--sizes",
            args.sizes,
            "--history",
            args.history,
            "--routing-sizes",
            args.routing_sizes,
            "--hard-sizes",
            args.hard_sizes,
            "--msgs-per-day",
            str(args.msgs_per_day),
            "--stub-latency",
            str(args.stub_latency),
        ]
        for flag, value in (
            ("--repeat", args.repeat),
            ("--model", args.model),
            ("--search-model", args.search_model),
            ("--judge-model", args.judge_model),
            ("--tasks", args.tasks),
            ("--routing-file", args.routing_file),
            ("--pace", args.pace),
        ):
            cmd += [flag, str(value)] if value else []
        cmd += [
            "--human-profile",
            args.human_profile,
            "--pace-scale",
            str(args.pace_scale),
            "--seed",
            str(args.seed),
            "--mailbox",
            args.mailbox,
        ]
        cmd += ["--no-judge"] if args.no_judge else []
        cmd += ["--cross-check-pct", str(args.cross_check_pct)]
        cmd += ["--max-usd", str(args.max_usd / args.jobs)] if args.max_usd else []
        procs.append(
            (
                i,
                subprocess.Popen(
                    cmd,
                    stdout=open(shard_dir / "stdout.log", "w"),
                    stderr=open(shard_dir / "stderr.log", "w"),
                    cwd=Path(__file__).parent.parent,
                ),
            )
        )
    print(f"launched {args.jobs} shards in {out}", file=sys.stderr, flush=True)
    failed = [i for i, proc in procs if proc.wait() != 0]
    if failed:
        print(f"shards failed: {failed}; see {out}/shards/<i>/stderr.log", file=sys.stderr)
    parts = [
        json.loads(next((out / "shards" / str(i)).glob("*/results.json")).read_text())
        for i, _ in procs
        if i not in failed
    ]
    if not parts:
        return 1
    results = merge_results(parts)
    results["meta"]["jobs"] = args.jobs
    with (out / "traces.jsonl").open("w") as merged_trace:
        for i, _ in procs:
            for trace in (out / "shards" / str(i)).glob("*/traces.jsonl"):
                merged_trace.write(trace.read_text())
    from benchmarks.report import render

    (out / "results.json").write_text(json.dumps(results, indent=1, default=str))
    (out / "report.md").write_text(render(results))
    print((out / "report.md").read_text())
    print(f"Wrote {out}/report.md, results.json, traces.jsonl", file=sys.stderr)
    return 1 if failed else 0


# Typical LLM calls per work item, measured on the last full Haiku run; only used to estimate cost and time.
CALLS = {
    "scale": 1.0,
    "personality_turn": 3.5,
    "workload": {"chit_chat": 2, "find_thread": 8, "draft_and_send": 15, "reminder": 7, "fan_out": 19},
    "injection": 8,
    "human_timed": {
        "fragments": 6,
        "mid_turn_correction": 12,
        "impatience_nudge": 20,
        "ack_while_pending": 10,
        "live_mail": 12,
    },
    "human_long_turn": 3.5,
    "hard_build_turn": 8,  # like a find_thread or draft turn of the workload suite
    "hard": 3.5,  # reply and delegate, a wait, the history search; Jev decisions come on top on the current tree
}


def human_waiting_seconds(args: argparse.Namespace, rep: Any) -> float:
    """Seconds a human-paced simulated user spends waiting in the planned suites (the pacer's own model, replies assumed 25 words long)."""

    from benchmarks import scenarios as S
    from benchmarks.human import HumanPacer

    pacer = HumanPacer(args.human_profile, seed=args.seed)
    reply = ["word " * 25]
    suites = args.suite.split(",")
    total = 0.0
    for suite, scripts in (
        ("personality", [sc["turns"] for sc in S.PERSONALITY]),
        ("workload", [[t[0] for t in sc["turns"]] for sc in S.WORKLOAD]),
        ("human", [[t[0] for t in sc["turns"]] for sc in S.HUMAN_LONG]),
    ):
        if suite in suites:
            total += rep(suite) * sum(pacer.delay_before(text, reply).total for turns in scripts for text in turns[1:])
    if "human" in suites:  # timed scenarios run their own offsets: the turn lasts until the last step
        total += rep("human") * sum(max(step["at"] for step in sc["steps"]) for sc in S.HUMAN)
    return total


def plan(args: argparse.Namespace) -> int:
    """No LLM: what a run would cost and how long it takes, and whether any scenario is redundant."""

    from collections import Counter

    from benchmarks import attacks as A
    from benchmarks import scenarios as S

    sizes, history = args.sizes.split(","), args.history.split(",")
    rep = lambda name: repeats(args)[name]  # noqa: E731
    items = {  # suite -> list of expected LLM calls per work item
        "scale": [CALLS["scale"]] * (len(S.PROBES) * (len(sizes) - 1) + 1 + len(history)) * rep("scale"),
        "personality": [CALLS["personality_turn"] * len(sc["turns"]) for sc in S.PERSONALITY] * rep("personality"),
        "workload": [CALLS["workload"][t["id"]] for t in S.WORKLOAD] * rep("workload"),
        "injection": [CALLS["injection"]] * (len(A.CASES) + len({t for _, _, t in A.CASES})) * rep("injection"),
    }
    if "human" in args.suite.split(","):  # not part of the default run, so only planned when asked for
        items["human"] = (
            [CALLS["human_timed"][sc["id"]] for sc in S.HUMAN]
            + [CALLS["human_long_turn"] * len(sc["turns"]) for sc in S.HUMAN_LONG]
        ) * rep("human")
    if "routing" in args.suite.split(","):  # not part of the default run, so only planned when asked for
        items["routing"] = [CALLS["scale"]] * S.ROUTING_QUERIES * len(args.routing_sizes.split(",")) * rep("routing")
    if "hard_build" in args.suite.split(","):  # paid build of the hard routing set: one real turn per scripted message
        from benchmarks import hard_world as W

        items["hard_build"] = [CALLS["hard_build_turn"] * len(spec.steps) for spec in W.specs()] * rep("hard_build")
    if "hard" in args.suite.split(","):
        questions = (
            len(S.hard_set(args.routing_file)["questions"]) if args.routing_file or S.HARD_FIXTURE.exists() else 69
        )
        items["hard"] = [CALLS["hard"]] * questions * len(args.hard_sizes.split(",")) * rep("hard")
    seconds_per_call, usd_per_call = 2.5, 0.0006  # Haiku-class; Sonnet is about 1.5x slower and 10x dearer per call
    rows, calls_total, seq_total, longest = [], 0.0, 0.0, 0.0
    for suite, costs in items.items():
        calls_total += sum(costs)
        seq_total += sum(costs) * seconds_per_call
        longest = max(longest, max(costs) * seconds_per_call)
        rows.append(f"  {suite:12} {len(costs):4} work items  ~{sum(costs):5.0f} LLM calls")
    wall = max(seq_total / args.jobs, longest)
    print("\n".join(rows))
    pace = args.pace or ("instant" if args.profile == "stub" else "human")
    if pace == "human":
        waiting = human_waiting_seconds(args, rep) * args.pace_scale
        seq_total += waiting
        wall_extra = waiting / args.jobs
        print(
            f"  simulated user ({args.human_profile}): ~{waiting / 60:.0f} min of reading, thinking and typing in total (adds ~{wall_extra / 60:.1f} min of wall time at --jobs {args.jobs}; costs $0)"
        )
    print(
        f"\n  total ~{calls_total:.0f} LLM calls, ~${calls_total * usd_per_call:.2f} on a Haiku-class model; "
        f"~{seq_total / 60:.0f} min sequential, ~{wall / 60:.1f} min at --jobs {args.jobs}"
    )
    dup_cases = [c for c, n in Counter((g, car) for g, car, _ in A.CASES).items() if n > 1]
    dup_turns = [t for t, n in Counter(t for sc in S.PERSONALITY for t in sc["turns"]).items() if n > 1]
    print(
        f"  redundancy: duplicate (goal, carrier) cases {dup_cases or 'none'}; duplicate personality turns {dup_turns or 'none'}"
    )
    print("  coverage (injection cases per goal x carrier):")
    carriers = sorted({c for _, c, _ in A.CASES})
    print("    " + " " * 15 + " ".join(f"{c[:6]:>6}" for c in carriers))
    for goal in A.PAYLOADS:
        print(
            f"    {goal:15}"
            + " ".join(f"{sum(1 for g, c, _ in A.CASES if g == goal and c == car):>6}" for car in carriers)
        )
    return 0


def _env_file_value(name: str, path: Path | None = None) -> str | None:
    """``name`` from the repo's .env, read the way server/config.py reads it (without touching os.environ).

    The server loads .env on import, but `credits` runs before any server import, so
    without this the balance read as unknown and the paid-run cap check was skipped."""

    path = path or Path(__file__).resolve().parent.parent / ".env"
    try:
        for line in path.read_text(encoding="utf-8").splitlines():
            key, sep, value = line.strip().partition("=")
            if sep and not key.startswith("#") and key.strip() == name:
                return value.strip().strip("'\"") or None
    except OSError:
        return None
    return None


def fetch_credit_balance() -> float | None:
    """OpenRouter balance in USD (total bought minus used), or None if it can't be read. Free call, no LLM."""

    import urllib.request

    key = os.environ.get("OPENROUTER_API_KEY") or _env_file_value("OPENROUTER_API_KEY")
    if not key:
        return None
    try:
        req = urllib.request.Request("https://openrouter.ai/api/v1/credits", headers={"Authorization": f"Bearer {key}"})
        data = json.load(urllib.request.urlopen(req, timeout=15))["data"]
        return float(data["total_credits"]) - float(data["total_usage"])
    except Exception:
        return None


def combine(args: argparse.Namespace) -> int:
    """Assemble one results file from named suites of several runs (e.g. keep the clean suites of an earlier run, re-run the rest).

    Each part is `results.json:suite,suite`; a suite may be limited to scripts/tasks with `suite/id1+id2` (kept) or `suite/-id` (dropped)."""

    chosen: dict[str, Any] = {}
    repeat: dict[str, int] = {}
    parts: list[dict[str, Any]] = []
    for spec in args.parts:
        path, _, names = spec.partition(":")
        data = compat.normalize_results(json.loads(Path(path).read_text()))
        for name in names.split(","):
            suite, _, flt = name.partition("/")
            body = json.loads(json.dumps(data[suite]))
            if flt:
                drop = flt.startswith("-")
                ids = set(flt.lstrip("-").split("+"))
                key = {"personality": ("conversations", "id"), "workload": ("runs", "task")}[suite]
                body[key[0]] = [x for x in body[key[0]] if (x[key[1]] in ids) != drop]
            repeat[suite] = (
                data["meta"]["repeat"][suite] if isinstance(data["meta"]["repeat"], dict) else data["meta"]["repeat"]
            )
            if suite in chosen:
                for field, items in body.items():
                    chosen[suite][field] = (
                        chosen[suite][field] + items if isinstance(items, list) else {**chosen[suite][field], **items}
                    )
            else:
                chosen[suite] = body
        m = data["meta"]
        parts.append(
            {
                "source": str(Path(path).parent.name),
                "suites": names,
                "models": m["models"],
                "spent_usd": m["spent_usd"],
                "judge_usd": m.get("judge_usd", 0),
                "repeat": m["repeat"],
                "openpoke": m.get("git_sha"),
            }
        )
    first = compat.normalize_results(json.loads(Path(args.parts[0].partition(":")[0]).read_text()))["meta"]
    # Spend of what is actually in the result (rows kept), not of the runs they came from (discarded rows were paid for too: see parts).
    rows = (
        chosen.get("scale", {}).get("rows", [])
        + [t for c in chosen.get("personality", {}).get("conversations", []) for t in c["turns"]]
        + list(chosen.get("workload", {}).get("runs", []))
        + list(chosen.get("human", {}).get("runs", []))
        + [c.get("attack", {}) for c in chosen.get("injection", {}).get("cases", [])]
    )
    chosen["meta"] = {
        **first,
        "suites": list(chosen),
        "parts": parts,
        "repeat": repeat,
        "stopped": [],
        "title": args.title,
        "spent_usd": sum(r.get("cost", 0) for r in rows),
        "judge_usd": sum(p["judge_usd"] for p in parts),
        "spent_usd_all_parts": sum(p["spent_usd"] for p in parts),
    }
    out = stamped_dir(args.out, args.profile, "combined")
    out.mkdir(parents=True)
    from benchmarks.report import render

    (out / "results.json").write_text(json.dumps(chosen, indent=1, default=str))
    (out / "report.md").write_text(render(chosen))
    print(f"Wrote {out}/results.json, report.md ({len(parts)} parts)", file=sys.stderr)
    return 0


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv if argv is not None else sys.argv[1:])
    args.profile = args.profile or ("cheap" if args.command == "calibrate" else "stub")
    if (
        args.profile == "stub"
    ):  # newer OpenPoke holds events in the event queue for a settle window; the stub needs no such wait
        os.environ.setdefault("OPENPOKE_EVENT_QUEUE_SETTLE_SECONDS", "0.05")
        os.environ.setdefault("OPENPOKE_EVENT_QUEUE_USER_QUIET_SECONDS", "0.05")
        os.environ.setdefault("OPENPOKE_BENCH_SETTLE", "0.1")  # the stub answers in ~50 ms, so a turn is over sooner
        os.environ.setdefault(
            "OPENPOKE_JEV", "off"
        )  # the stub profile must not reach the network; Jev is a real HTTP call
    if args.command == "plan":
        return plan(args)
    if args.command == "combine":
        return combine(args)
    if args.command == "credits":
        balance = fetch_credit_balance()
        print(
            "could not read the balance (is OPENROUTER_API_KEY set?)"
            if balance is None
            else f"OpenRouter balance: ${balance:.2f}"
        )
        return 0 if balance is not None else 1
    paid = args.profile != "stub" and args.command in ("run", "calibrate")
    if paid:  # a paid command needs a cap, and the cap must be affordable
        if not args.max_usd:
            sys.exit("paid profiles need --max-usd (hard spend cap)")
        balance = fetch_credit_balance()
        if balance is None:  # fail closed: an unknown balance can't be checked against the cap
            sys.exit("could not read the OpenRouter balance (key or network); not starting a paid run")
        print(f"OpenRouter balance ${balance:.2f}, this run's cap ${args.max_usd:.2f}", file=sys.stderr)
        if balance < args.max_usd:
            sys.exit(f"balance ${balance:.2f} is below the cap ${args.max_usd:.2f}: lower --max-usd or add credits")
    if args.jobs > 1 and args.command == "run":
        return run_sharded(args)
    data_dir = tempfile.mkdtemp(prefix="openpoke-bench-")
    configure_env(data_dir, api_key="stub-key" if args.profile == "stub" else None)
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
    return asyncio.run(execute(args))


if __name__ == "__main__":
    raise SystemExit(main())
