#!/usr/bin/env python3
"""Forbidden-vocabulary check: one word, one meaning (docs/NAMING.md, section B).

Scans the tracked text files (minus the legacy list in section D) for retired terms and prints
``file:line RULE: text  ->  canonical term``.

A line may opt out with ``vocab: allow V5 <reason>`` in a comment. Existing debt is frozen in
``scripts/vocab_baseline.json`` (rule -> file -> count): a count may go down, never up, and a new file may not appear.
Rules marked ``wire`` name things the models read; they stay in the baseline until the wire-layer rename lands.

    python scripts/check_vocab.py                  # check
    python scripts/check_vocab.py --write-baseline # lower the baseline to today's counts (refuses to raise it)
"""

from __future__ import annotations

import ast
import json
import re
import subprocess
import sys
from collections import Counter
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BASELINE = ROOT / "scripts" / "vocab_baseline.json"

CODE = {".py", ".ts", ".tsx", ".sh"}
TEXT = CODE | {".md", ".json", ".toml", ".yml", ".yaml", ".txt", ".css"}

# docs/NAMING.md, section D: history, frozen baselines, mirrors of external APIs, generated snapshots.
EXCLUDED = (
    "benchmarks/reports/",
    ".claude/plans/",
    "docs/review/",
    "docs/NAMING.md",
    "scripts/check_vocab.py",
    "scripts/check_naming.py",
    "scripts/vocab_baseline.json",
    "benchmarks/compat.py",
    "server/testdata/",
    "server/migrations.py",
    "server/test_migrations.py",
    "server/test_wire_mapping.py",
    "benchmarks/test_compat.py",
    "server/wire.py",
    "benchmarks/fixtures/system_prompt_baseline.md",
    "web/package-lock.json",
    "web/node_modules/",
)
EXCLUDED_PATTERNS = (re.compile(r"/schemas/GMAIL_[A-Z_]+\.json$"),)


@dataclass(frozen=True)
class Rule:
    id: str
    pattern: re.Pattern[str]
    canonical: str
    exts: frozenset[str] | None = None  # None = every text file
    paths: tuple[str, ...] = ()  # only files under these prefixes (empty = everywhere)
    skip: tuple[str, ...] = ()  # files under these prefixes are exempt from this rule (legacy migration code)


def rule(
    rule_id: str,
    pattern: str,
    canonical: str,
    exts: set[str] | None = None,
    paths: tuple[str, ...] = (),
    skip: tuple[str, ...] = (),
) -> Rule:
    return Rule(rule_id, re.compile(pattern), canonical, frozenset(exts) if exts else None, paths, skip)


RULES = [
    rule("V1", r"\bpoke_[a-z]\w*", "assistant_* (the persona name is not an identifier prefix)"),
    rule("V2", r"(?i)talker", "interaction agent"),
    rule("V3", r"(?i)\bsub-?agents?\b", "execution agent (or helper)"),
    rule("V4", r"\bevent_kind\b", "InboundEvent.kind"),
    # The event queue was called "inbox", and so was the mail side. Gmail's INBOX label, `inbox_label`, `in:inbox` and
    # the user's own "my inbox" stay.
    rule(
        "V5",
        r"(?<![:\w\"'#-])(?<!my )(?<!your )(?<!user's )(?<!user’s )(?<!Gmail )(?<!real )\w*[Ii]nbox(?!_?[Ll]abel)\w*",
        "event queue / mailbox (INBOX is Gmail's label; `my inbox` is the user's Gmail)",
        exts=CODE,
    ),
    rule("V5", r"conversation[./]inbox|\bget_inbox\b|\bOPENPOKE_INBOX_\w*|\bInbox\b", "event queue", exts=TEXT - CODE),
    rule(
        "V6",
        r"\b[Rr]oster\b|\bAgentRoster\b|\bget_agent_roster\b|\bactive_agents\b|\bseed_roster\b",
        "agent directory / working set",
        skip=("server/services/execution/directory.py", "server/services/execution/test_directory.py"),  # roster.json
    ),
    rule("V8", r"\bjournal\b", "conversation log / working memory"),
    rule("V9", r"\bnext_trigger\b", "next_fire_at"),
    rule("V10", r"importance_watcher|ImportanceWatcher|importance watcher", "important email watcher"),
    rule(
        "V11",
        r"mocked_gmail|MockedGmail|FakeComposio|fake_composio|(?<!OPENPOKE_)\bMOCK_GMAIL_\w+|\bsimulator\b|\bpersonas?\b|\bpersona_\w+",
        "mock_gmail / MockComposio / service / correspondent",
        paths=("server/services/mock", "benchmarks/mailbox.py", "benchmarks/test_mailbox.py"),
    ),
    rule("V11", r"mocked_gmail|MockedGmail|fake_composio|\bFakeComposio\b", "mock_gmail / MockComposio"),
    rule("V12", r"\bserver\.models\b|server/models\b|\bfrom \.+models import (?!jev\b)", "schemas / records"),
]

ALLOW = re.compile(r"vocab: allow ([V0-9, ]+)")


def tracked_files() -> list[str]:
    out = subprocess.run(["git", "ls-files"], cwd=ROOT, capture_output=True, text=True, check=True).stdout
    return out.splitlines()


def compat_lines(text: str) -> set[int]:
    """Lines inside ``compat.load/legacy/method(...)`` calls: they spell the pre-rename names on purpose."""
    try:
        tree = ast.parse(text)
    except SyntaxError:
        return set()
    lines: set[int] = set()
    for call in (n for n in ast.walk(tree) if isinstance(n, ast.Call)):
        func = call.func
        if isinstance(func, ast.Attribute) and isinstance(func.value, ast.Name) and func.value.id == "compat":
            lines.update(range(call.lineno, (call.end_lineno or call.lineno) + 1))
    return lines


def scan() -> tuple[Counter[tuple[str, str]], list[tuple[str, str, str]]]:
    """Counts per (rule, file) and the findings as (rule, file, ``file:line text -> canonical``)."""
    counts: Counter[tuple[str, str]] = Counter()
    findings: list[tuple[str, str, str]] = []
    for name in tracked_files():
        path = ROOT / name
        if name.startswith(EXCLUDED) or any(p.search(name) for p in EXCLUDED_PATTERNS):
            continue
        if path.suffix not in TEXT or not path.is_file():
            continue
        try:
            lines = path.read_text(encoding="utf-8").splitlines()
        except UnicodeDecodeError:
            continue
        exempt = compat_lines("\n".join(lines)) if path.suffix == ".py" else set()
        for number, line in enumerate(lines, 1):
            if number in exempt:
                continue
            allowed = ALLOW.search(line)
            allowed_ids = set(re.findall(r"V\d+", allowed.group(1))) if allowed else set()
            for r in RULES:
                if (
                    (r.exts and path.suffix not in r.exts)
                    or (r.paths and not name.startswith(r.paths))
                    or name.startswith(r.skip)
                ):
                    continue
                if r.id not in allowed_ids and r.pattern.search(line):
                    counts[(r.id, name)] += 1
                    findings.append((r.id, name, f"{name}:{number} {r.id}: {line.strip()[:110]}  ->  {r.canonical}"))
    return counts, findings


def load_baseline() -> dict[str, dict[str, int]]:
    return json.loads(BASELINE.read_text(encoding="utf-8")) if BASELINE.exists() else {}


def to_nested(counts: Counter[tuple[str, str]]) -> dict[str, dict[str, int]]:
    nested: dict[str, dict[str, int]] = {}
    for (rule_id, name), n in sorted(counts.items()):
        nested.setdefault(rule_id, {})[name] = n
    return nested


def main(argv: list[str]) -> int:
    counts, findings = scan()
    baseline = load_baseline()
    if "--write-baseline" in argv:
        # A moved file shows up as a new key, so compare per-rule totals: the baseline may shrink, never grow.
        raised = []
        for rid in sorted({rid for rid, _ in counts} | set(baseline)):
            before = sum(baseline.get(rid, {}).values())
            after = sum(n for (r, _), n in counts.items() if r == rid)
            if baseline and after > before:
                raised.append(f"{rid}: {before} -> {after}")
        if raised:
            print("refusing to raise the baseline (fix the new findings instead):\n  " + "\n  ".join(raised))
            return 1
        BASELINE.write_text(json.dumps(to_nested(counts), indent=2, sort_keys=True) + "\n", encoding="utf-8")
        print(f"baseline written: {sum(counts.values())} findings in {len({n for _, n in counts})} files")
        return 0

    over = {k for k, n in counts.items() if n > baseline.get(k[0], {}).get(k[1], 0)}
    if over:
        for rid, name, text in findings:
            if (rid, name) in over:
                print(text)
        print(
            f"\nvocabulary: new finding(s) in {len(over)} file/rule pair(s) beyond the baseline. "
            "Use the canonical term (docs/NAMING.md, section B)."
        )
        return 1
    stale = sum(1 for rid, files in baseline.items() for name, n in files.items() if counts.get((rid, name), 0) < n)
    note = f" ({stale} baseline entries can be lowered: --write-baseline)" if stale else ""
    print(f"vocabulary OK: {sum(counts.values())} baselined finding(s){note}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
