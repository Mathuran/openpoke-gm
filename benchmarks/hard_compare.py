"""Old OpenPoke vs new on the hard routing set: the report (free, offline; reads finished ``--suite hard`` runs).

    python -m benchmarks.hard_compare old=RUN_DIR new=RUN_DIR [--save benchmarks/reports/data/hard-routing-DATE.json]
    python -m benchmarks.hard_compare --saved benchmarks/reports/data/hard-routing-DATE.json

The answer to a question is the execution agent whose log the request landed in at the end of the turn (after
``find_agents``, the similar-agent guard and the history search), not the interaction agent's first tool call.

  correct      the right agent got it (for a "new" question: a new agent did), possibly with an extra agent as well
  duplicate    a follow-up went to a newly created agent although the right one exists
  wrong agent  it went to an existing agent that is not the right one
  no agent     the assistant replied without asking any agent

Headline tables use the questions the blind check found to have exactly one answer (status ``ok``); the others are
listed apart. Intervals are 95%: Wilson for proportions, bootstrap (2,000 resamples, fixed seed) for cost and latency.
Old and new are compared per question with an exact McNemar test.
"""

from __future__ import annotations

import argparse
import json
import random
import statistics
import sys
from collections import Counter
from pathlib import Path
from typing import Any

from benchmarks.ranker_bench import mcnemar_exact, wilson
from benchmarks.scenarios import HARD_FIXTURE

GOOD = ("correct", "correct_plus_extra")
OUTCOMES = (
    ("correct", GOOD),
    ("duplicate", ("duplicate_spawn",)),
    ("wrong agent", ("wrong_reuse",)),
    ("no agent", ("no_delegation",)),
)
KEEP = (
    "n", "qid", "text", "expected", "routed", "ran", "created", "found", "resolved", "outcome", "outcome_proposed",
    "in_working_set", "working_set", "cost_all", "calls_all", "by_purpose_all", "ttfr", "ttd", "errors", "timed_out", "runaway", "replies",
)  # fmt: skip


def load_run(path: Path) -> dict[str, Any]:
    results = json.loads((Path(path) / "results.json").read_text())
    return {"rows": results["hard"]["rows"], "meta": results["meta"], "fixture": results["hard"]["fixture"]}


def cell(k: int, n: int) -> str:
    if not n:
        return "n/a"
    lo, hi = wilson(k, n)
    return f"{k}/{n} = {k / n:.0%} [{lo:.0%}, {hi:.0%}]"


def bootstrap(values: list[float], stat: Any, seed: int = 0, resamples: int = 2000) -> tuple[float, float, float]:
    """(statistic, low, high) with a 95% percentile interval."""

    if not values:
        return 0.0, 0.0, 0.0
    rng = random.Random(seed)
    draws = sorted(stat(rng.choices(values, k=len(values))) for _ in range(resamples))
    return stat(values), draws[int(0.025 * resamples)], draws[int(0.975 * resamples) - 1]


def cause(row: dict[str, Any]) -> str:
    """Where a miss came from (``created``: names the model proposed that did not exist before the question)."""

    expected, ran = row["expected"], row["ran"]
    moved = [(p, k) for p, k in row["resolved"] if p != k]
    if not ran:
        return "no agent asked (the assistant replied or asked back)"
    if expected is None:
        if any(p in row["created"] for p, _ in moved):
            return "history search moved a new request onto an existing agent"
        if row["created"]:
            return "similar-agent guard sent a new request to an existing agent"
        return "the model chose an existing agent"
    if any(p == expected for p, _ in moved):
        return "history search moved it off the right agent"
    if row["working_set"] is None:
        return "the model chose wrong (it saw every agent name)"
    shown = set(row["working_set"]["shown"]) | {name for names in row["found"] for name in names}
    if expected not in shown:
        return "ranker never showed the right agent"
    return "the model chose wrong (the right agent was shown)"


def history_search_effect(rows: list[dict[str, Any]]) -> Counter:
    """What the history search did, per turn in which it moved a request."""

    effect: Counter = Counter()
    for row in rows:
        if not any(p != k for p, k in row["resolved"]):
            continue
        was, now = row["outcome_proposed"] in GOOD, row["outcome"] in GOOD
        effect[
            "rescued (wrong -> right)"
            if now and not was
            else "broke (right -> wrong)"
            if was and not now
            else "no change"
        ] += 1
    return effect


def annotate(runs: dict[str, dict], questions: list[dict]) -> None:
    by_id = {q["id"]: q for q in questions}
    for run in runs.values():
        for row in run["rows"]:
            q = by_id[row["qid"]]
            row.update({k: q[k] for k in ("kind", "group", "depth", "ref", "status", "names_person")})


def check_runs(runs: dict[str, dict], fixture: dict[str, Any] | None) -> list[str]:
    """Reasons not to trust the comparison (empty when there are none)."""

    problems = []
    digests = {name: run["fixture"]["digest"] for name, run in runs.items()}
    if len(set(digests.values())) > 1:
        problems.append(f"INVALID: the runs used different fixtures {digests}")
    if fixture is not None and fixture["digest"] not in digests.values():
        problems.append("INVALID: the runs were not made with this fixture file")
    keys = [Counter((r["n"], r["qid"]) for r in run["rows"]) for run in runs.values()]
    if any(k != keys[0] for k in keys):
        problems.append("INCOMPLETE: the runs do not cover the same (size, question) pairs")
    models = {name: tuple(sorted(set(run["meta"]["models"].values()))) for name, run in runs.items()}
    if len(set(models.values())) > 1 or any(len(m) > 1 for m in models.values()):
        problems.append(f"INVALID: the runs did not all use one and the same model {models}")
    for name, run in runs.items():
        meta, rows = run["meta"], run["rows"]
        if meta.get("stopped"):
            problems.append(f"INCOMPLETE: {name} stopped early: {meta['stopped']}")
        if meta.get("profile") == "stub":
            problems.append(f"STUB: {name} ran on the stub model; the numbers mean nothing")
        if run["fixture"].get("card_mismatches"):
            problems.append(
                f"INVALID: {name} replayed {len(run['fixture']['card_mismatches'])} agent cards differently from the build"
            )
        errors = sum(len(r["errors"]) for r in rows)
        if errors:
            problems.append(f"INVALID: {name} has {errors} failed LLM calls")
        cut = sum(bool(r["timed_out"] or r["runaway"]) for r in rows)
        if cut:
            problems.append(f"INVALID: {name} has {cut} turns that timed out or ran away")
    return problems


def _outcome_table(runs: dict[str, dict], labels: dict[str, str], sizes: list[int], pick: Any) -> list[str]:
    lines = ["| size | run | " + " | ".join(name for name, _ in OUTCOMES) + " |", "|---|---|" + "---|" * len(OUTCOMES)]
    for n in sizes:
        for name, run in runs.items():
            rows = [r for r in run["rows"] if r["n"] == n and pick(r)]
            cells = [cell(sum(r["outcome"] in which for r in rows), len(rows)) for _, which in OUTCOMES]
            lines.append(f"| {n} | {labels[name]} | " + " | ".join(cells) + " |")
    return lines


def _paired(runs: dict[str, dict], a: str, b: str, n: int, pick: Any) -> tuple[int, int, int, float]:
    rows_a = {r["qid"]: r for r in runs[a]["rows"] if r["n"] == n and pick(r)}
    rows_b = {r["qid"]: r for r in runs[b]["rows"] if r["n"] == n and pick(r)}
    ids = sorted(set(rows_a) & set(rows_b))
    only_a, only_b, p = mcnemar_exact(
        [rows_a[i]["outcome"] in GOOD for i in ids], [rows_b[i]["outcome"] in GOOD for i in ids]
    )
    return len(ids), only_a, only_b, p


def compare(
    runs: dict[str, dict], labels: dict[str, str], questions: list[dict], fixture: dict[str, Any] | None = None
) -> str:
    annotate(runs, questions)
    names = list(runs)
    sizes = sorted({r["n"] for r in runs[names[0]]["rows"]})
    status = Counter(q["status"] for q in questions)

    def clean(r: dict[str, Any]) -> bool:
        return bool(r["status"] == "ok")

    def routed(r: dict[str, Any]) -> bool:
        return clean(r) and r["kind"] == "routed"

    def new(r: dict[str, Any]) -> bool:
        return clean(r) and r["kind"] == "new"

    problems = check_runs(runs, fixture)
    lines = [f"- **{p}**" for p in problems] + ([""] if problems else [])
    lines += [
        f"{len(questions)} questions per size ({sum(q['kind'] == 'routed' for q in questions)} follow-ups about what happened, "
        f"{sum(q['kind'] == 'new' for q in questions)} requests that need a new agent), sizes {sizes}, the same agents and questions in every run. "
        f"Blind check: {dict(status)}. Headline tables use the {status['ok']} questions with status ok.",
        "",
        "### Follow-ups: did the request reach the agent that handled the matter?",
        "",
        *_outcome_table(runs, labels, sizes, routed),
        "",
        "### New requests: was a new agent created?",
        "",
        "(correct = a new agent; wrong agent = an existing agent got it; duplicate does not apply)",
        "",
        *_outcome_table(runs, labels, sizes, new),
        "",
        "### All ok questions, old vs new per question (exact McNemar, two-sided)",
        "",
        "| size | A vs B | questions | A correct | B correct | only A right | only B right | p |",
        "|---|---|---|---|---|---|---|---|",
    ]
    verdicts = []
    for n in sizes:
        for i, a in enumerate(names):
            for b in names[i + 1 :]:
                for title, pick in (("all", clean), ("follow-ups", routed), ("new requests", new)):
                    count, only_a, only_b, p = _paired(runs, a, b, n, pick)
                    right_a = sum(r["outcome"] in GOOD for r in runs[a]["rows"] if r["n"] == n and pick(r))
                    right_b = sum(r["outcome"] in GOOD for r in runs[b]["rows"] if r["n"] == n and pick(r))
                    lines.append(
                        f"| {n} | {labels[a]} vs {labels[b]}, {title} | {count} | {cell(right_a, count)} | {cell(right_b, count)} | {only_a} | {only_b} | {p:.3f} |"
                    )
                    if title == "all":
                        verdicts.append((n, a, b, right_a, right_b, count, p))
    lines += ["", "### Cost and latency per question (all questions, 95% bootstrap intervals)", ""]
    lines += [
        "| size | run | $ per question (mean, every metered call incl. Jev) | first reply, s (median) | turn settled, s (median) | LLM calls (mean) |",
        "|---|---|---|---|---|---|",
    ]
    for n in sizes:
        for name in names:
            rows = [r for r in runs[name]["rows"] if r["n"] == n]
            cost = bootstrap([r["cost_all"] for r in rows], statistics.fmean)
            ttfr = bootstrap([r["ttfr"] for r in rows if r["ttfr"] is not None], statistics.median)
            ttd = bootstrap([r["ttd"] for r in rows], statistics.median)
            calls = statistics.fmean(r["calls_all"] for r in rows) if rows else 0.0
            lines.append(
                f"| {n} | {labels[name]} | ${cost[0]:.4f} [{cost[1]:.4f}, {cost[2]:.4f}] | {ttfr[0]:.1f} [{ttfr[1]:.1f}, {ttfr[2]:.1f}] | "
                f"{ttd[0]:.1f} [{ttd[1]:.1f}, {ttd[2]:.1f}] | {calls:.1f} |"
            )
    lines += [
        "",
        "### Follow-ups by kind of difficulty (ok questions, correct, all sizes pooled; the same question counts once per size)",
        "",
    ]
    lines += ["| split | value | " + " | ".join(labels[n] for n in names) + " |", "|---|---|" + "---|" * len(names)]
    for split in ("group", "depth", "names_person"):
        values = sorted({str(r[split]) for r in runs[names[0]]["rows"] if routed(r)})
        for value in values:
            cells = []
            for name in names:
                rows = [r for r in runs[name]["rows"] if routed(r) and str(r[split]) == value]
                cells.append(cell(sum(r["outcome"] in GOOD for r in rows), len(rows)))
            lines.append(f"| {split} | {value} | " + " | ".join(cells) + " |")
    lines += ["", "### Where the misses come from (ok questions)", ""]
    for name in names:
        lines += [f"**{labels[name]}**", "", "| size | cause | misses |", "|---|---|---|"]
        for n in sizes:
            rows = [r for r in runs[name]["rows"] if r["n"] == n and clean(r)]
            causes = Counter(cause(r) for r in rows if r["outcome"] not in GOOD)
            for why, count in causes.most_common():
                lines.append(f"| {n} | {why} | {count} |")
            if not causes:
                lines.append(f"| {n} | (no misses) | 0 |")
        effect = history_search_effect([r for r in runs[name]["rows"] if clean(r)])
        if effect:
            lines += ["", f"History search moved a request in {sum(effect.values())} turns: {dict(effect)}."]
        shown = [r for r in runs[name]["rows"] if routed(r) and r["in_working_set"] is not None]
        if shown:
            lines += [
                "",
                f"The right agent was in the first working set on {cell(sum(bool(r['in_working_set']) for r in shown), len(shown))} of the follow-up turns.",
            ]
        lines.append("")
    flagged = [q for q in questions if q["status"] != "ok"]
    if flagged:
        lines += [
            "### Questions kept out of the headline tables",
            "",
            "| question | status | expected | " + " | ".join(f"{labels[n]} (per size)" for n in names) + " |",
            "|---|---|---|" + "---|" * len(names),
        ]
        for q in flagged:
            cells = []
            for name in names:
                by_size = {r["n"]: r["outcome"] for r in runs[name]["rows"] if r["qid"] == q["id"]}
                cells.append(", ".join(by_size.get(n, "?") for n in sizes))
            lines.append(
                f"| {q['text'][:90].replace('|', '/')} | {q['status']} | {q['expected'] or 'NEW'} | "
                + " | ".join(cells)
                + " |"
            )
        lines.append("")
    lines += ["### Verdict", ""]
    for n, a, b, right_a, right_b, count, p in verdicts:
        if p >= 0.05:
            lines.append(
                f"- Size {n}: {labels[a]} {right_a}/{count}, {labels[b]} {right_b}/{count}; p = {p:.3f}: no reliable difference "
                f"({labels[b]} does not beat {labels[a]} here)."
            )
            continue
        better, worse = (labels[b], labels[a]) if right_b > right_a else (labels[a], labels[b])
        lines.append(
            f"- Size {n}: {labels[a]} {right_a}/{count}, {labels[b]} {right_b}/{count}; p = {p:.3f}: {better} beats {worse}."
        )
    return "\n".join(lines)


def save(runs: dict[str, dict], labels: dict[str, str], questions: list[dict], path: Path) -> None:
    data = {
        "version": 1,
        "questions": questions,
        "runs": {
            name: {
                "label": labels[name],
                "meta": {
                    k: run["meta"].get(k)
                    for k in ("profile", "models", "started", "git_sha", "spent_usd", "jobs", "stopped", "pace")
                },
                "fixture": run["fixture"],
                "rows": [{k: r.get(k) for k in KEEP} for r in run["rows"]],
            }
            for name, run in runs.items()
        },
    }
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=1) + "\n", encoding="utf-8")


DEFAULT_LABELS = {"old": "old (baseline)", "new": "new (main)"}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("runs", nargs="*", help="name=RUN_DIR, the baseline first (old=... new=...)")
    parser.add_argument("--saved", type=Path, help="re-render from a file written by --save")
    parser.add_argument("--fixture", type=Path, default=HARD_FIXTURE)
    parser.add_argument("--save", type=Path, help="write the compact per-question records here")
    args = parser.parse_args(argv)
    if bool(args.saved) == bool(args.runs):
        parser.error("give run directories (name=RUN_DIR ...) or --saved FILE")
    runs: dict[str, dict] = {}
    labels: dict[str, str] = {}
    fixture = None
    if args.saved:
        saved = json.loads(args.saved.read_text())
        questions = saved["questions"]
        for name, run in saved["runs"].items():
            runs[name], labels[name] = (
                {"rows": run["rows"], "meta": run["meta"], "fixture": run["fixture"]},
                run["label"],
            )
    else:
        from benchmarks.hard_suite import fixture_digest

        data = json.loads(args.fixture.read_text(encoding="utf-8"))
        questions = data["questions"]
        fixture = {"digest": fixture_digest(data)}
        for spec in args.runs:
            name, _, path = spec.partition("=")
            runs[name], labels[name] = load_run(Path(path)), DEFAULT_LABELS.get(name, name)
    print(compare(runs, labels, questions, fixture))
    if args.save:
        save(runs, labels, questions, args.save)
        print(f"\nwrote {args.save}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
