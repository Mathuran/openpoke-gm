"""Offline routing benchmark for the agent directory ranker ($0, deterministic, no LLM).

Compares three stage-1 rankers on synthetic rosters (N = 50/200/1000):
  bm25          name + description + summary + entities
  bm25+aliases  the same plus the aliases the execution agent wrote
(The Jev stage needs live calls; it is measured by the paid suites, not here.)

Metrics: recall@8 and stage-1 recall@50 overall and on the paraphrase subset, NEW
false-match rate, ranking latency, and roster prompt tokens (old names-only list vs new
working set). Jev only re-orders stage 1's top 50, so recall@50 is the ceiling for the
whole two-stage pipeline: whatever BM25 drops there, Jev can never recover.

    python -m benchmarks.ranker_bench            # prints a markdown table
"""

from __future__ import annotations

import random
import statistics
import time
from datetime import datetime, timedelta, timezone
from typing import Dict, List, Optional, Tuple

from server.services.execution.directory import AgentRecord
from server.services.execution.ranker import STAGE1_K, stage1

NOW = datetime(2026, 12, 4, tzinfo=timezone.utc)
K = 8
SIZES = (50, 200, 1000)
# A top score below this means "nothing matches", so the ranker would hand the talker a NEW.
NEW_SCORE_THRESHOLD = 2.5

# (topic words, a paraphrase sharing no words with the card, aliases the agent would write)
TOPICS: List[Tuple[str, str, List[str]]] = [
    ("invoice", "bill that is overdue", ["bill", "payment", "receipt"]),
    ("budget", "spending plan for the quarter", ["spending", "finance", "forecast"]),
    ("flight", "plane tickets", ["airline", "plane", "ticket"]),
    ("restaurant", "place to eat dinner", ["dinner", "eatery", "reservation"]),
    ("contract", "legal agreement to sign", ["agreement", "legal", "signature"]),
    ("hiring", "recruiting a new teammate", ["recruiting", "candidate", "interview"]),
    ("offsite", "team retreat trip", ["retreat", "getaway", "team trip"]),
    ("onboarding", "first week for the new starter", ["new hire", "starter", "welcome"]),
    ("lease", "apartment rental paperwork", ["rental", "landlord", "apartment"]),
    ("webinar", "online presentation event", ["presentation", "livestream", "talk"]),
]
PEOPLE = ["Alice", "Bruno", "Chen", "Dara", "Elif", "Farid", "Gita", "Hugo", "Iris", "Jonas",
          "Kira", "Liam", "Mina", "Noor", "Omar", "Priya", "Quinn", "Rosa", "Sven", "Tara"]
_SYL = ["ba", "ko", "zu", "mi", "ra", "te", "lo", "vu", "xi", "sa"]
CITIES = ["Tokyo", "Lisbon", "Austin", "Nairobi", "Oslo", "Lima", "Seoul", "Perth"]


def build_roster(n: int, seed: int = 11) -> Tuple[List[AgentRecord], List[Dict]]:
    """n cards plus labelled queries (about 80): exact, paraphrase, NEW."""
    rng = random.Random(seed)
    combos = [(t, p, c) for t in range(len(TOPICS)) for p in range(len(PEOPLE)) for c in range(len(CITIES))]
    rng.shuffle(combos)
    records: List[AgentRecord] = []
    meta: List[Tuple[int, int, int, str]] = []
    for i, (t, p, c) in enumerate(combos[:n]):
        word, _, aliases = TOPICS[t]
        age = rng.randint(0, 90)
        nick = f"{rng.choice(_SYL)}{rng.choice(_SYL)}{rng.choice(_SYL)}{i}"  # how the user thinks of it; not in the card
        records.append(AgentRecord(
            name=f"{word.title()} {PEOPLE[p]} {CITIES[c]}",
            description=f"handle the {word} for {PEOPLE[p]} in {CITIES[c]}",
            summary=f"Finished the {word} task for {PEOPLE[p]} ({CITIES[c]}).",
            entities=[f"{PEOPLE[p].lower()}@{CITIES[c].lower()}.test"],
            aliases=list(aliases) + [nick],
            created_at=NOW - timedelta(days=age + 1),
            last_used_at=NOW - timedelta(days=age),
        ))
        meta.append((t, p, c, nick))
    queries: List[Dict] = []
    pick = random.Random(seed + 1)
    for idx in pick.sample(range(len(records)), min(30, len(records))):
        t, p, c, _ = meta[idx]
        queries.append({"text": f"any update on the {TOPICS[t][0]} with {PEOPLE[p]} in {CITIES[c]}?",
                        "expected": records[idx].name, "kind": "exact"})
    for idx in pick.sample(range(len(records)), min(30, len(records))):
        t, p, c, nick = meta[idx]
        queries.append({"text": f"what happened with the {TOPICS[t][1]}, the {nick} one?",  # no word of the card
                        "expected": records[idx].name, "kind": "paraphrase"})
    for k in range(20):  # nothing in the roster covers these
        queries.append({"text": f"book a tattoo appointment with studio {k} and plan the {k + 2}th garden party",
                        "expected": None, "kind": "new"})
    return records, queries


def strip_aliases(records: List[AgentRecord]) -> List[AgentRecord]:
    return [AgentRecord(**{**r.__dict__, "aliases": []}) for r in records]


def evaluate(records: List[AgentRecord], queries: List[Dict]) -> Dict:
    """Metrics plus the per-query hit lists (``hits``), so rankers can be compared paired."""
    hits: Dict[str, List[bool]] = {f"{m}{s}": [] for m in ("@8", "@50") for s in ("", " paraphrase")}
    new_false = []
    times = []
    for q in queries:
        t0 = time.perf_counter()
        ranked = stage1(records, q["text"], NOW, k=STAGE1_K)  # the top 8 is a prefix of the same sort
        times.append((time.perf_counter() - t0) * 1000)
        if q["kind"] == "new":
            new_false.append(bool(ranked) and ranked[0][1] >= NEW_SCORE_THRESHOLD)
            continue
        names = [r.name for r, _ in ranked]
        for m, depth in (("@8", K), ("@50", STAGE1_K)):
            hit = q["expected"] in names[:depth]
            hits[m].append(hit)
            if q["kind"] == "paraphrase":
                hits[f"{m} paraphrase"].append(hit)
    out: Dict = {f"recall{key}": sum(v) / len(v) for key, v in hits.items()}
    out["NEW false-match"] = sum(new_false) / len(new_false)
    out["p50 ms"] = statistics.median(times)
    out["hits"] = hits
    return out


def _tokens(text: str) -> int:
    return round(len(text) / 4)  # rough chars-per-token; same estimate on both sides


def prompt_tokens(records: List[AgentRecord]) -> Tuple[int, int]:
    """(old names-only roster, new working set of K lines + footer)."""
    old = _tokens("\n".join(r.name for r in records))
    shown = "\n".join(f"- {r.name}: {r.one_line()} (last active 3d ago)" for r in records[:K])
    new = _tokens(shown + f"\n{max(0, len(records) - K)} other agents not shown; use find_agents")
    return old, new


def run() -> Dict[int, Dict]:
    out: Dict[int, Dict] = {}
    for n in SIZES:
        records, queries = build_roster(n)
        old, new = prompt_tokens(records)
        out[n] = {
            "bm25": evaluate(strip_aliases(records), queries),
            "bm25+aliases": evaluate(records, queries),
            "tokens": (old, new),
        }
    return out


def markdown(results: Dict[int, Dict]) -> str:
    lines = ["| N | ranker | recall@8 | recall@50 (stage-1 ceiling) | recall@8 paraphrase | recall@50 paraphrase "
             "| NEW false-match | p50 ms | roster tokens old to new |",
             "|---|---|---|---|---|---|---|---|---|"]
    for n, res in results.items():
        old, new = res["tokens"]
        for name in ("bm25", "bm25+aliases"):
            m = res[name]
            lines.append(f"| {n} | {name} | {m['recall@8']:.2f} | {m['recall@50']:.2f} | {m['recall@8 paraphrase']:.2f} | "
                         f"{m['recall@50 paraphrase']:.2f} | {m['NEW false-match']:.2f} | {m['p50 ms']:.1f} | {old} to {new} |")
    return "\n".join(lines)


if __name__ == "__main__":
    print(markdown(run()))
