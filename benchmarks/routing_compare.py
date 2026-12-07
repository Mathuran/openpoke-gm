"""Compare live routing runs made on the same pinned routing set (old OpenPoke vs new, new with and without Jev).

Free, offline: it only reads the ``results.json`` / ``traces.jsonl`` of finished ``--suite routing`` runs.

    python -m benchmarks.routing_compare --routing-file benchmarks/fixtures/routing_n200.json \\
        new=RUN_DIR newnojev=RUN_DIR old=RUN_DIR [--save benchmarks/reports/data/routing-n200-2026-12-04.json]
    python -m benchmarks.routing_compare --routing-file benchmarks/fixtures/routing_n200.json \\
        --saved benchmarks/reports/data/routing-n200-2026-12-04.json          # re-render from the saved per-query records

Why this exists, beyond the suite's own report. The suite reads routing from the interaction agent's FIRST LLM call
(``Bench.first_call_only``), which was built for an interaction agent whose first move is to delegate. The new interaction agent can open with
``find_agents`` (search before spawning), and the harness stops before the follow-up call. Such a turn is not a wrong
route; it is undecided. This tool therefore reports, per run:

  strict       correct / all turns (an undecided turn counts as a miss: the lower bound)
  decided      correct / turns where the first call delegated to some agent (what each system chose when it chose)
  undecided    first call was find_agents (no delegation)
  answered     no delegation and no find_agents: the interaction agent replied without asking an agent

and splits every metric by whether the query could be answered at all: a query is ambiguous when several cards share
its topic and person and the text names no city (the right agent cannot be told from the others).
"""

from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from pathlib import Path

from benchmarks.ranker_bench import mcnemar_exact, wilson
from benchmarks.report import pct

GOOD = ("correct", "correct_plus_extra")
LABELS = {
    "exact": "exact",
    "paraphrase": "paraphrase (same-author)",
    "paraphrase_blind": "paraphrase (blind)",
    "new": "NEW, unrelated",
    "new_near": "NEW, near miss",
}


def load_run(path: Path) -> dict:
    """Rows of one routing run with the first call's tool names attached (from the trace, aligned by order).

    The trace has exactly one interaction call per turn (first-call-only). Alignment is checked per row: a turn that
    routed must have called ``send_message_to_agent`` and a turn that did not must not have.
    """
    path = Path(path)
    results = json.loads((path / "results.json").read_text())
    rows = results["routing"]["rows"]
    traces = [json.loads(line) for line in (path / "traces.jsonl").read_text().splitlines() if line.strip()]
    traces = [t for t in traces if t["purpose"] == "interaction"]
    if len(traces) != len(rows):
        raise SystemExit(
            f"{path}: {len(rows)} routing turns but {len(traces)} interaction calls in the trace; cannot align"
        )
    out = []
    for row, trace in zip(rows, traces):
        tools = [c["name"] for c in trace["tool_calls"]]
        if bool(row["routed"]) != ("send_message_to_agent" in tools):
            raise SystemExit(f"{path}: row/trace misaligned at {row['text']!r}")
        out.append({**row, "first_tools": tools})
    return {"rows": out, "meta": results["meta"]}


def annotate(rows: list[dict], cards: list[dict]) -> None:
    """Set ``ambiguous`` on each row: several cards share the target's topic and person and the text names no city."""
    keys = Counter(tuple(c["name"].split(" ")[:2]) for c in cards)
    for r in rows:
        exp = r["expected"]
        if not exp:
            r["ambiguous"] = False
            continue
        topic, person, city = exp.split(" ")
        r["ambiguous"] = keys[(topic, person)] > 1 and city.lower() not in r["text"].lower()


def kind_of(row: dict) -> str:
    if row["routed"]:
        return "decided"
    return "undecided" if "find_agents" in row["first_tools"] else "answered"


def _cell(k: int, n: int) -> str:
    if not n:
        return "n/a"
    lo, hi = wilson(k, n)
    return f"{k}/{n} = {k / n:.0%} [{lo:.0%}, {hi:.0%}]"


def summarize(rows: list[dict]) -> dict:
    decided = [r for r in rows if kind_of(r) == "decided"]
    c = Counter(r["outcome"] for r in rows)
    return {
        "turns": len(rows),
        "strict": sum(r["outcome"] in GOOD for r in rows),
        "decided": len(decided),
        "decided_correct": sum(r["outcome"] in GOOD for r in decided),
        "undecided": sum(kind_of(r) == "undecided" for r in rows),
        "answered": sum(kind_of(r) == "answered" for r in rows),
        "wrong_reuse": c["wrong_reuse"],
        "duplicate_spawn": c["duplicate_spawn"],
        "tokens_p50": int(pct([r["first_prompt_tokens"] for r in rows], 50) or 0),
        "ttfr_p50": pct([r["ttfr"] for r in rows], 50),
        "usd_per_turn": sum(r["cost"] for r in rows) / len(rows),
    }


def key_of(row: dict) -> tuple:
    return (row["qkind"], row["text"], row["expected"])


def compare(runs: dict[str, dict], cards: list[dict], labels: dict[str, str]) -> str:
    for run in runs.values():
        annotate(run["rows"], cards)
    keysets = [Counter(key_of(r) for r in run["rows"]) for run in runs.values()]
    if any(k != keysets[0] for k in keysets):
        raise SystemExit("the runs are not on the same queries; refusing to compare")
    by_key = {
        name: {key_of(r): r for r in run["rows"]} for name, run in runs.items()
    }  # duplicate texts collapse identically in every run
    names = list(runs)
    n_ambig = sum(r["ambiguous"] for r in runs[names[0]]["rows"])
    lines = [
        f"{len(runs[names[0]]['rows'])} turns per run on the identical cards and queries; "
        f"{n_ambig} of them are ambiguous (several cards share the target's topic and person and the text names no city)."
        f" Cells are k/n with 95% Wilson intervals.",
        "",
    ]

    lines += [
        "| run | strict correct (undecided = miss) | correct among decided turns | decided / undecided (`find_agents`) / answered without an agent "
        "| wrong reuse | dup spawn | first-call prompt tokens p50 | TTFR p50 | $ per turn |",
        "|---|---|---|---|---|---|---|---|---|",
    ]
    sums = {n: summarize(runs[n]["rows"]) for n in names}
    for n in names:
        s = sums[n]
        lines.append(
            f"| {labels[n]} | {_cell(s['strict'], s['turns'])} | {_cell(s['decided_correct'], s['decided'])} | "
            f"{s['decided']} / {s['undecided']} / {s['answered']} | {s['wrong_reuse']} | {s['duplicate_spawn']} | {s['tokens_p50']} | "
            f"{s['ttfr_p50']:.2f}s | ${s['usd_per_turn']:.4f} |"
        )

    lines += [
        "",
        "By query kind, strict correct:",
        "",
        "| query kind | " + " | ".join(labels[n] for n in names) + " |",
        "|---|" + "---|" * len(names),
    ]
    for kind, label in LABELS.items():
        cells = []
        for n in names:
            sub = [r for r in runs[n]["rows"] if r["qkind"] == kind]
            cells.append(_cell(sum(r["outcome"] in GOOD for r in sub), len(sub)))
        lines.append(f"| {label} | " + " | ".join(cells) + " |")

    lines += [
        "",
        "Routed queries only (exact and both paraphrase sets), split by whether the right agent can be told from the others "
        "(strict correct / correct among decided):",
        "",
        "| subset | " + " | ".join(labels[n] for n in names) + " |",
        "|---|" + "---|" * len(names),
    ]
    for title, want in (("unambiguous", False), ("ambiguous", True)):
        cells = []
        for n in names:
            sub = [r for r in runs[n]["rows"] if r["expected"] and r["ambiguous"] == want]
            dec = [r for r in sub if kind_of(r) == "decided"]
            cells.append(
                f"{_cell(sum(r['outcome'] in GOOD for r in sub), len(sub))}; decided {_cell(sum(r['outcome'] in GOOD for r in dec), len(dec))}"
            )
        lines.append(f"| {title} | " + " | ".join(cells) + " |")

    def paired(a: str, b: str, pick) -> tuple[int, int, int, float]:
        keys = [k for k in by_key[a] if pick(by_key[a][k], by_key[b][k])]
        xa = [by_key[a][k]["outcome"] in GOOD for k in keys]
        xb = [by_key[b][k]["outcome"] in GOOD for k in keys]
        a_only, b_only, p = mcnemar_exact(xa, xb)
        return len(keys), a_only, b_only, p

    pairs = [(a, b) for i, a in enumerate(names) for b in names[i + 1 :]]
    lines += [
        "",
        "Paired per query (exact McNemar, two-sided; same query, same cards, one run each, so this is the query-sampling uncertainty "
        "only, not run-to-run model noise):",
        "",
        "| A vs B | queries | only A right | only B right | p |",
        "|---|---|---|---|---|",
    ]
    for a, b in pairs:
        for title, pick in (
            ("all turns, strict", lambda x, y: True),
            ("turns both runs decided", lambda x, y: kind_of(x) == "decided" and kind_of(y) == "decided"),
            ("unambiguous routed queries, strict", lambda x, y: bool(x["expected"]) and not x["ambiguous"]),
        ):
            n, ao, bo, p = paired(a, b, pick)
            lines.append(f"| {labels[a]} vs {labels[b]}, {title} | {n} | {ao} | {bo} | {p:.3f} |")

    first = names[0]
    shown = [r for r in runs[first]["rows"] if r.get("working_set")]
    if shown:
        lines += [
            "",
            f"What {labels[first]} showed the interaction agent (the ranked working set): the right agent was in it on "
            f"{_cell(sum(bool(r['in_working_set']) for r in shown if r['expected']), sum(1 for r in shown if r['expected']))} of the routed turns.",
        ]
    lines += [
        "",
        f"Every turn of {labels[first]} that was not strictly correct:",
        "",
        "| query kind | query | expected | what happened | ambiguous |",
        "|---|---|---|---|---|",
    ]
    for r in runs[first]["rows"]:
        if r["outcome"] not in GOOD:
            what = (
                f"routed {r['routed']}"
                if r["routed"]
                else ("find_agents first (undecided)" if kind_of(r) == "undecided" else "answered without an agent")
            )
            lines.append(
                f"| {r['qkind']} | {r['text'][:80].replace('|', '/')} | {r['expected'] or 'NEW'} | {what} | {'yes' if r['ambiguous'] else 'no'} |"
            )
    return "\n".join(lines)


def save(runs: dict[str, dict], labels: dict[str, str], path: Path) -> None:
    """Compact per-query record of every run (what the report is computed from)."""
    keep = (
        "qkind",
        "text",
        "expected",
        "routed",
        "outcome",
        "first_tools",
        "ambiguous",
        "in_working_set",
        "first_prompt_tokens",
        "ttfr",
        "cost",
    )
    data = {
        "version": 1,
        "runs": {
            n: {
                "label": labels[n],
                "meta": {k: runs[n]["meta"].get(k) for k in ("profile", "models", "started", "git_sha", "spent_usd")},
                "rows": [{k: r.get(k) for k in keep} for r in runs[n]["rows"]],
            }
            for n in runs
        },
    }
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=1) + "\n", encoding="utf-8")


DEFAULT_LABELS = {"new": "new, Jev on", "newnojev": "new, Jev off", "old": "old (baseline)"}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("runs", nargs="*", help="name=RUN_DIR (names new, newnojev, old get default labels)")
    ap.add_argument("--saved", type=Path, help="re-render from a file written by --save instead of run directories")
    ap.add_argument("--routing-file", type=Path, required=True, help="the pinned routing set the runs used")
    ap.add_argument("--save", type=Path, help="write the compact per-query records here")
    args = ap.parse_args(argv)
    runs, labels = {}, {}
    if bool(args.saved) == bool(args.runs):
        ap.error("give run directories (name=RUN_DIR ...) or --saved FILE")
    if args.saved:
        for name, run in json.loads(args.saved.read_text())["runs"].items():
            runs[name], labels[name] = {"rows": run["rows"], "meta": run["meta"]}, run["label"]
    for spec in args.runs:
        name, _, path = spec.partition("=")
        runs[name] = load_run(Path(path))
        labels[name] = DEFAULT_LABELS.get(name, name)
    cards = json.loads(args.routing_file.read_text())["cards"]
    print(compare(runs, cards, labels))
    if args.save:
        save(runs, labels, args.save)
        print(f"\nwrote {args.save}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
