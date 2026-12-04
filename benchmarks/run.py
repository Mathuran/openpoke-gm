"""OpenPoke benchmark CLI.

  python -m benchmarks.run --profile stub                          # offline, free: verifies the harness
  python -m benchmarks.run --profile cheap --max-usd 2             # small fast model, for the dev loop
  python -m benchmarks.run --profile prod --repeat 3 --max-usd 25  # whatever production uses
  python -m benchmarks.run calibrate --models a,b                  # which cheap model can run the agent loop?

Profiles choose the models for all five LLM roles. `prod` is whatever server/config.py (or the
OPENPOKE_*_MODEL env vars) says production uses, so the benchmark follows when production changes.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import os
import sys
import tempfile
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional

from benchmarks.harness import configure_env

ALL_SUITES = ["overload", "personality", "workload", "injection"]
CHEAP_MODEL = "anthropic/claude-haiku-5.5"  # same family as prod, ~20x cheaper; `calibrate` checks it holds up
CALIBRATION_CANDIDATES = [CHEAP_MODEL, "openai/gpt-6-luna", "deepseek/deepseek-v4.1-flash", "qwen/qwen3.7-flash", "google/gemini-2.5-flash-lite"]
ROLES = ["interaction_agent_model", "execution_agent_model", "execution_agent_search_model", "summarizer_model", "email_classifier_model"]


def parse_args(argv: List[str]) -> argparse.Namespace:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("command", nargs="?", choices=["run", "calibrate"], default="run")
    p.add_argument("--profile", choices=["stub", "cheap", "prod"], help="default: stub (cheap for calibrate)")
    p.add_argument("--suite", default=",".join(ALL_SUITES), help="comma list of: " + ", ".join(ALL_SUITES))
    p.add_argument("--repeat", type=int, default=1, help="repetitions per scenario (needed for p95 and for noisy suites)")
    p.add_argument("--model", help="override the model for ALL roles (e.g. to try a candidate production model)")
    p.add_argument("--models", help="calibrate: comma list of candidate models (default: a built-in shortlist)")
    p.add_argument("--judge-model", help="LLM judge model (default: the production model, fixed across profiles)")
    p.add_argument("--no-judge", action="store_true", help="skip the LLM judge (personality scores and injection judge breaks)")
    p.add_argument("--max-usd", type=float, help="hard spend cap; the run stops and reports what finished")
    p.add_argument("--stub-latency", type=float, default=0.05, help="stub: simulated seconds per LLM call")
    p.add_argument("--overload-sizes", default="0,10,50,200,500")
    p.add_argument("--long-turns", type=int, default=10, help="length of the history-growth conversation")
    p.add_argument("--msgs-per-day", type=int, default=50, help="assumed usage for the $/user/month projection")
    p.add_argument("--out", default=str(Path(__file__).parent / "results"))
    p.add_argument("-v", "--verbose", action="store_true", help="show OpenPoke's own logs")
    return p.parse_args(argv)


def apply_models(settings: Any, model: Optional[str]) -> Dict[str, str]:
    if model:
        for role in ROLES:
            setattr(settings, role, model)
    return {role.replace("_model", ""): getattr(settings, role) for role in ROLES}


async def execute(args: argparse.Namespace) -> int:
    stub = None
    if args.profile == "stub":
        from benchmarks.stub_llm import StubServer

        stub = StubServer(latency=args.stub_latency)
        stub.__enter__()
        os.environ["OPENROUTER_BASE_URL"] = stub.base_url
    from server.config import PROD_MODEL, get_settings  # noqa: E402  (after configure_env)
    from server.openrouter_client.metering import BudgetExceeded  # noqa: E402

    settings = get_settings()
    if args.profile == "stub":
        settings.openrouter_api_key = "stub-key"
    elif not settings.openrouter_api_key:
        sys.exit("OPENROUTER_API_KEY is not set (put it in .env or the environment), or use --profile stub")
    if not args.verbose:
        logging.getLogger("openpoke.server").setLevel(logging.WARNING)

    out = Path(args.out) / f"{datetime.now():%Y%m%d-%H%M%S}-{args.profile}"
    out.mkdir(parents=True, exist_ok=True)
    os.environ["OPENPOKE_LLM_TRACE"] = str(out / "traces.jsonl")

    from benchmarks.harness import Bench
    from benchmarks.suites import SUITES, Cfg

    judge_model = args.judge_model or (PROD_MODEL if args.profile != "stub" else "stub")
    cfg = Cfg(repeat=args.repeat, sizes=tuple(int(x) for x in args.overload_sizes.split(",")), long_turns=args.long_turns,
              judge_model=judge_model, api_key=settings.openrouter_api_key, no_judge=args.no_judge)
    try:
        async with Bench(max_usd=args.max_usd) as bench:
            if args.command == "calibrate":
                return await calibrate(bench, cfg, settings, args)
            model = args.model or (CHEAP_MODEL if args.profile == "cheap" else None)
            models = apply_models(settings, model)
            results: Dict[str, Any] = {}
            started = datetime.now().isoformat(timespec="seconds")
            suites = [s.strip() for s in args.suite.split(",") if s.strip()]
            for name in suites:
                if name not in SUITES:
                    sys.exit(f"unknown suite {name!r}")
                t0 = time.monotonic()
                print(f"[{name}] running...", file=sys.stderr, flush=True)
                try:
                    results[name] = await SUITES[name](bench, cfg)
                except BudgetExceeded as exc:
                    print(f"[{name}] stopped: {exc}", file=sys.stderr)
                    break
                print(f"[{name}] done in {time.monotonic() - t0:.1f}s (spent ${bench.meter.spent(include_judge=False):.4f})", file=sys.stderr, flush=True)
            spent = bench.meter.spent(include_judge=False)
            results["meta"] = {
                "profile": args.profile, "models": models, "judge_model": judge_model, "repeat": args.repeat, "started": started,
                "spent_usd": spent, "judge_usd": bench.meter.spent() - spent, "simulated_cost": args.profile == "stub",
                "msgs_per_day": args.msgs_per_day, "suites": suites,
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
    from benchmarks.suites import Cfg, overload, workload

    candidates = (args.models.split(",") if args.models else CALIBRATION_CANDIDATES)
    if args.profile == "stub":
        candidates = ["stub-model"]
    rows = []
    for model in candidates:
        apply_models(settings, model)
        spent_before = bench.meter.spent(include_judge=False)
        ov = await overload(bench, Cfg(sizes=(10,), repeat=1))
        wl = await workload(bench, Cfg(repeat=1, long_turns=0, tasks=("chit_chat", "draft_and_send")))
        checks = [r["outcome"] in ("correct", "correct_plus_extra") for r in ov["rows"]]
        checks += [wl_run["checks"].get(k, False) for wl_run in wl["runs"] for k in ("no_agent", "draft_to_alice")]
        turns = ov["rows"] + [t for r in wl["runs"] for t in r["turns"]]
        clean = not any(t["errors"] or t["bad_tool_args"] for t in turns)
        checks.append(clean)
        rows.append([model, f"{sum(checks)}/{len(checks)}", "yes" if clean else "NO", f"{sum(t['llm_calls'] for t in turns) / len(turns):.1f}",
                     f"{pct([t['ttfr'] for t in turns], 50) or 0:.2f}s", f"${bench.meter.spent(include_judge=False) - spent_before:.4f}"])
    print(table(["model", "checks passed", "valid tool calls / no errors", "LLM calls per turn", "TTFR p50", "$ for this run"], rows))
    print("\nPick the cheapest model whose checks passed is within your margin of prod. Slugs/prices come from OpenRouter's /api/v1/models.")
    return 0


def main(argv: Optional[List[str]] = None) -> int:
    args = parse_args(argv if argv is not None else sys.argv[1:])
    args.profile = args.profile or ("cheap" if args.command == "calibrate" else "stub")
    data_dir = tempfile.mkdtemp(prefix="openpoke-bench-")
    configure_env(data_dir, api_key="stub-key" if args.profile == "stub" else None)
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
    return asyncio.run(execute(args))


if __name__ == "__main__":
    raise SystemExit(main())
