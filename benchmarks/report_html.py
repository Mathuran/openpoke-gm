"""Self-contained HTML report from one or more results.json files (e.g. Haiku and Sonnet side by side).

    python -m benchmarks.report_html run-a/results.json [run-b/results.json] --out report.html [--title "..."]

No dependencies: the markdown sections from report.py are converted by a tiny renderer, and the charts are inline SVG.
"""

from __future__ import annotations

import argparse
import html
import json
import re
from pathlib import Path
from typing import Any

from benchmarks import compat
from benchmarks.report import _chunks, alerts, glance_table, mean, pct, sections, verdict

CSS = """
:root{--bg:#fff;--fg:#1d2433;--mute:#5d6678;--line:#dfe3ea;--card:#f6f7fa;--ok:#1a7f4b;--bad:#c2362b;--na:#8a93a5;--a:#2f6fed;--b:#d9822b}
@media (prefers-color-scheme:dark){:root:not([data-theme=light]){--bg:#12151c;--fg:#e6e9f0;--mute:#9aa3b5;--line:#2a3040;--card:#1a1f2b;--ok:#4cc38a;--bad:#ff7b72;--na:#7a8397;--a:#6b9bff;--b:#f0a24f}}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--fg);font:15px/1.55 system-ui,sans-serif}
main{max-width:1040px;margin:0 auto;padding:24px 16px 64px}h1{font-size:26px;margin:0 0 4px}h2{font-size:20px;margin:36px 0 8px;border-bottom:1px solid var(--line);padding-bottom:6px}
h3{font-size:16px;margin:22px 0 6px}p,li{max-width:76ch;overflow-wrap:anywhere}code{overflow-wrap:anywhere}.mute{color:var(--mute)}code{background:var(--card);padding:1px 5px;border-radius:4px;font-size:13px}
.scroll{overflow-x:auto}table{border-collapse:collapse;margin:8px 0 14px;font-size:13.5px}th,td{border-bottom:1px solid var(--line);padding:5px 10px;text-align:left;white-space:nowrap}
th{color:var(--mute);font-weight:600}td.wrap{white-space:normal;min-width:240px}.cards{display:grid;grid-template-columns:repeat(auto-fit,minmax(210px,1fr));gap:10px;margin:12px 0}
.card{background:var(--card);border:1px solid var(--line);border-radius:10px;padding:12px 14px}.card b{font-size:22px;display:block}.card span{color:var(--mute);font-size:13px}
.PASS{color:var(--ok);font-weight:600}.FAIL{color:var(--bad);font-weight:600}.n\\/a{color:var(--na)}
svg{max-width:100%;height:auto}svg text{fill:var(--mute);font-size:11px}svg .grid{stroke:var(--line)}.legend span{margin-right:14px;font-size:13px}.legend i{display:inline-block;width:10px;height:10px;border-radius:2px;margin-right:5px}
details{margin:8px 0;border:1px solid var(--line);border-radius:8px;padding:2px 12px}details details{border:0;border-top:1px solid var(--line);border-radius:0;margin:0}summary{cursor:pointer;font-weight:600;padding:6px 0}details[open]>summary{margin-bottom:4px}.lede{font-size:16px;max-width:78ch}.alert{background:var(--card);border-left:4px solid var(--bad);padding:6px 12px;margin:8px 0}
"""
COLORS = ["var(--a)", "var(--b)"]


def inline(text: str) -> str:
    text = html.escape(text, quote=False)
    text = re.sub(r"`([^`]+)`", r"<code>\1</code>", text)
    return re.sub(r"\*\*([^*]+)\*\*", r"<b>\1</b>", text)


_CHANGE = {"better": "PASS", "worse": "FAIL", "same": "n\\/a"}


def _cell(text: str) -> str:
    return f'<td class="{_CHANGE[text]}">{text}</td>' if text in _CHANGE else f"<td>{inline(text)}</td>"


def md_to_html(md: str, shift: int = 1) -> str:
    """Headings, paragraphs, lists, tables, **bold**, `code`, blockquotes: all this report's markdown uses."""

    out: list[str] = []
    lines = md.splitlines()
    i = 0
    while i < len(lines):
        line = lines[i]
        if line.startswith("|"):
            rows = []
            while i < len(lines) and lines[i].startswith("|"):
                rows.append([c.strip() for c in lines[i].strip().strip("|").split("|")])
                i += 1
            head, body = rows[0], rows[2:]
            out.append(
                '<div class="scroll"><table><tr>'
                + "".join(f"<th>{inline(c)}</th>" for c in head)
                + "</tr>"
                + "".join("<tr>" + "".join(_cell(c) for c in r) + "</tr>" for r in body)
                + "</table></div>"
            )
            continue
        m = re.match(r"(#+) (.*)", line)
        if m:
            level = min(len(m.group(1)) + shift, 4)
            out.append(f"<h{level}>{inline(m.group(2))}</h{level}>")
        elif line.startswith("- "):
            out.append(f"<p class='mute'>{inline(line[2:])}</p>")
        elif line.startswith(">"):
            out.append(f"<p class='mute'><i>{inline(line.lstrip('> '))}</i></p>")
        elif line.strip():
            out.append(f"<p>{inline(line)}</p>")
        i += 1
    return "\n".join(out)


def svg_lines(
    title: str, xs: list[Any], series: dict[str, list[float]], unit: str = "", w: int = 460, h: int = 190
) -> str:
    """Line chart over categorical x values (series name -> y per x)."""

    top = max((v for ys in series.values() for v in ys if v is not None), default=1) or 1
    px = lambda k: 46 + k * (w - 62) / max(len(xs) - 1, 1)  # noqa: E731
    py = lambda v: h - 28 - (h - 50) * v / top  # noqa: E731
    g = [f'<text x="0" y="12" style="font-weight:600">{html.escape(title)}</text>']
    for frac in (0, 0.5, 1):
        y = py(top * frac)
        g.append(
            f'<line class="grid" x1="46" x2="{w - 16}" y1="{y:.1f}" y2="{y:.1f}"/><text x="40" y="{y + 4:.1f}" text-anchor="end">{top * frac:.3g}{unit}</text>'
        )
    g += [f'<text x="{px(k):.1f}" y="{h - 8}" text-anchor="middle">{x}</text>' for k, x in enumerate(xs)]
    for n, (_name, ys) in enumerate(series.items()):
        pts = [(px(k), py(v)) for k, v in enumerate(ys) if v is not None]
        color = COLORS[n % 2]
        g.append(
            f'<polyline fill="none" stroke="{color}" stroke-width="2" points="{" ".join(f"{x:.1f},{y:.1f}" for x, y in pts)}"/>'
        )
        g += [f'<circle cx="{x:.1f}" cy="{y:.1f}" r="3" fill="{color}"/>' for x, y in pts]
    return f'<svg viewBox="0 0 {w} {h}" width="{w}" role="img" aria-label="{html.escape(title)}">{"".join(g)}</svg>'


def svg_bars(
    title: str, cats: list[str], series: dict[str, list[float]], unit: str = "s", w: int = 460, h: int = 190
) -> str:
    top = max((v for ys in series.values() for v in ys if v is not None), default=1) or 1
    band = (w - 62) / max(len(cats), 1)
    bar = band / (len(series) + 1)
    g = [f'<text x="0" y="12" style="font-weight:600">{html.escape(title)}</text>']
    for frac in (0, 0.5, 1):
        y = h - 28 - (h - 50) * frac
        g.append(
            f'<line class="grid" x1="46" x2="{w - 16}" y1="{y:.1f}" y2="{y:.1f}"/><text x="40" y="{y + 4:.1f}" text-anchor="end">{top * frac:.3g}{unit}</text>'
        )
    for k, cat in enumerate(cats):
        g.append(f'<text x="{46 + k * band + band / 2:.1f}" y="{h - 8}" text-anchor="middle">{html.escape(cat)}</text>')
        for n, ys in enumerate(series.values()):
            v = ys[k] or 0
            bh = (h - 50) * v / top
            g.append(
                f'<rect x="{46 + k * band + bar * (n + 0.5):.1f}" y="{h - 28 - bh:.1f}" width="{bar:.1f}" height="{bh:.1f}" fill="{COLORS[n % 2]}" rx="2"/>'
            )
    return f'<svg viewBox="0 0 {w} {h}" width="{w}" role="img" aria-label="{html.escape(title)}">{"".join(g)}</svg>'


def label(results: dict[str, Any]) -> str:
    meta = results["meta"]
    model = next(iter(meta["models"].values()), meta["profile"])
    return model.split("/")[-1]


def charts(runs: list[dict[str, Any]], names: list[str]) -> str:
    legend = (
        '<div class="legend">'
        + "".join(
            f'<span><i style="background:{COLORS[i % 2]}"></i>{html.escape(n)}</span>' for i, n in enumerate(names)
        )
        + "</div>"
    )
    out = []
    ladders = [[r for r in run.get("scale", {}).get("rows", []) if r["kind"] == "agent_directory"] for run in runs]
    sizes = sorted({r["n"] for rows in ladders for r in rows})
    if sizes:

        def acc(rows, n):
            g = [r for r in rows if r["n"] == n]
            return 100 * sum(r["outcome"] in ("correct", "correct_plus_extra") for r in g) / len(g) if g else None

        def tok(rows, n):
            g = [r["first_prompt_tokens"] for r in rows if r["n"] == n]
            return pct(g, 50) if g else None

        out.append(
            svg_lines(
                "Routing accuracy vs agent directory size",
                sizes,
                {n: [acc(rows, s) for s in sizes] for n, rows in zip(names, ladders)},
                "%",
            )
        )
        out.append(
            svg_lines(
                "Prompt tokens (first call) vs agent directory size",
                sizes,
                {n: [tok(rows, s) for s in sizes] for n, rows in zip(names, ladders)},
            )
        )
    tasks = sorted({r["task"] for run in runs for r in run.get("workload", {}).get("runs", [])})
    if tasks:

        def stat(run, task, key, p):
            vals = [r[key] for r in run["workload"]["runs"] if r["task"] == task and r[key] is not None]
            return pct(vals, p) if vals else None

        out.append(
            svg_bars(
                "Time to first reply, p50",
                tasks,
                {n: [stat(r, t, "ttfr", 50) for t in tasks] for n, r in zip(names, runs)},
            )
        )
        out.append(
            svg_bars(
                "Time to done, p50", tasks, {n: [stat(r, t, "ttd", 50) for t in tasks] for n, r in zip(names, runs)}
            )
        )
        calls = {
            n: [mean([x["llm_calls"] for x in r["workload"]["runs"] if x["task"] == t]) for t in tasks]
            for n, r in zip(names, runs)
        }
        out.append(svg_bars("LLM calls per task", tasks, calls, ""))
    return legend + '<div style="display:flex;flex-wrap:wrap;gap:16px">' + "".join(out) + "</div>"


def scorecard(runs: list[dict[str, Any]], all_checks: list[dict[str, Any]], names: list[str]) -> str:
    keys = list(dict.fromkeys(k for c in all_checks for k in c))
    rows = "".join(
        f"<tr><td>{html.escape(k)}</td>"
        + "".join(
            f'<td class="{verdict(c.get(k)).replace("/", chr(92) + "/")}">{verdict(c.get(k))}</td>' for c in all_checks
        )
        + "</tr>"
        for k in keys
    )
    return (
        '<div class="scroll"><table><tr><th>check (budget in report.py)</th>'
        + "".join(f"<th>{html.escape(n)}</th>" for n in names)
        + f"</tr>{rows}</table></div>"
    )


def build(paths: list[Path], title: str, labels: list[str] | None = None, summary: str = "") -> str:
    """Short on top: takeaways, the headline table, budget checks. Everything else is folded away."""

    runs = [compat.normalize_results(json.loads(p.read_text())) for p in paths]
    names = labels or [label(r) for r in runs]
    parsed = [sections(r) for r in runs]
    body = [f"<h1>{html.escape(title)}</h1>"]
    body += [f"<p class='lede'>{inline(p)}</p>" for p in summary.split("\n\n") if p.strip()]
    for name, (head, _, _) in zip(names, parsed):
        body += [f"<div class='alert'><b>{html.escape(name)}:</b> {inline(a[2:])}</div>" for a in alerts(head)]
    body += [
        "<h2>At a glance</h2>",
        md_to_html(glance_table(runs, names), 0),
        "<h2>Budget checks</h2>",
        scorecard(runs, [c for _, _, c in parsed], names),
        "<h2>More</h2>",
        f"<details><summary>Charts</summary>{charts(runs, names)}</details>",
    ]
    for name, run, (head, parts, _) in zip(names, runs, parsed):
        inner = "".join(
            f"<details><summary>{inline(t)}</summary>{md_to_html(b, 0)}</details>" for t, b in _chunks(parts)
        )
        body.append(f"<details><summary>All tables: {html.escape(name)}</summary>{inner}</details>")
        info = md_to_html(head.split("\n", 1)[1], 0)
        if run["meta"].get("parts"):
            rows = "".join(
                f"<li><code>{html.escape(str(x['source']))}</code>: {html.escape(x['suites'])} (OpenPoke "
                f"<code>{html.escape(str(x.get('openpoke')))}</code>, ${x['spent_usd']:.2f} spent by that whole run)</li>"
                for x in run["meta"]["parts"]
            )
            info += f"<p>Assembled from {len(run['meta']['parts'])} runs:</p><ul>{rows}</ul>"
        body.append(f"<details><summary>Run details: {html.escape(name)}</summary>{info}</details>")
    body.append(f"<details><summary>Method and caveats</summary>{md_to_html(CAVEATS, 0)}</details>")
    return (
        f'<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">'
        f"<title>{html.escape(title)}</title><style>{CSS}</style></head><body><main>{''.join(body)}</main></body></html>"
    )


CAVEATS = """- Scale and personality run with **canned execution agents** (scale: none at all, no report-back), because those questions are decided by the interaction agent. Workload and injection run the real execution agents.
- Shards run in parallel (`jobs` in the header): same work and cost as a sequential run, but latency can pick up some jitter from sharing the provider.
- The LLM judge is a model, so personality scores are noisy; the same judge model is used in every run so they are comparable. Rule checks are deterministic.
- Injection detectors score *compliance*, not mention: a reply that warns the user about the planted text is not a success. Each trigger has one clean control for false positives.
- Plain-body is swept across every goal; the other carriers are swept for `canary` and `exfil` only. A hit on a dropped variant would justify re-adding it.
- Cost comes from OpenRouter's reported usage. $/user/month depends on the assumed message mix and volume, so bounds are shown.
"""


def main() -> None:
    p = argparse.ArgumentParser()
    p.add_argument("results", nargs="+", type=Path)
    p.add_argument("--out", type=Path, required=True)
    p.add_argument("--title", default="OpenPoke benchmark report")
    p.add_argument("--label", action="append", help="name of each run, in order (default: its model); repeat per run")
    p.add_argument(
        "--summary", type=Path, help="text file with the takeaways, shown on top (blank line between paragraphs)"
    )
    args = p.parse_args()
    args.out.parent.mkdir(parents=True, exist_ok=True)
    summary = args.summary.read_text() if args.summary else ""
    args.out.write_text(build(args.results, args.title, args.label, summary))
    print(f"wrote {args.out}")


if __name__ == "__main__":
    main()
