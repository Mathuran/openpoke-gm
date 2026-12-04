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

# (topic word, same-author paraphrase, aliases the agent would write from the user's instructions)
# The paraphrase shares no token with the card *or* its aliases (test_paraphrases_share_no_card_tokens),
# so aliases cannot score on it by construction; they only help when a user happens to say an alias
# word, which is what the blind (other-model) paraphrase set measures.
TOPICS: List[Tuple[str, str, List[str]]] = [
    ("invoice", "money they still owe us", ["bill", "payment", "receipt"]),
    ("budget", "cost plan for next quarter", ["spending", "finance", "forecast"]),
    ("flight", "seats to fly out", ["airline", "plane", "ticket"]),
    ("restaurant", "somewhere to eat tonight", ["dinner", "eatery", "reservation"]),
    ("contract", "paperwork the lawyers sent", ["agreement", "legal", "signature"]),
    ("hiring", "search for someone else to bring on", ["recruiting", "candidate", "interview"]),
    ("offsite", "few days away with colleagues", ["retreat", "getaway", "team trip"]),
    ("onboarding", "person joining us monday", ["new hire", "starter", "welcome"]),
    ("lease", "flat we are moving into", ["rental", "landlord", "apartment"]),
    ("webinar", "online session for customers", ["presentation", "livestream", "talk"]),
]
# The task's intent in words that avoid the card's topic word and aliases; this is all the
# blind-paraphrase generator sees (make_blind_paraphrases.py), never the card text.
INTENTS: Dict[str, str] = {
    "invoice": "getting a client to pay what they owe for work already done",
    "budget": "planning how much money the group can use over the next three months",
    "flight": "getting seats to fly somewhere",
    "restaurant": "finding somewhere to eat out in the evening",
    "contract": "getting a formal deal reviewed and put in writing",
    "hiring": "finding and bringing on a new person for the group",
    "offsite": "organising a few days away with colleagues",
    "onboarding": "getting a newly joined colleague set up in their first days",
    "lease": "sorting out the paperwork for a flat to live in",
    "webinar": "running an online session for an audience",
}
PEOPLE = ["Alice", "Bruno", "Chen", "Dara", "Elif", "Farid", "Gita", "Hugo", "Iris", "Jonas",
          "Kira", "Liam", "Mina", "Noor", "Omar", "Priya", "Quinn", "Rosa", "Sven", "Tara"]
CITIES = ["Tokyo", "Lisbon", "Austin", "Nairobi", "Oslo", "Lima", "Seoul", "Perth"]
# Near-miss NEW requests: a known contact with a task no card covers, or a known task word
# with a contact nobody has. They share card words, so a score threshold can mistake them.
OTHER_TASKS = ["dentist appointment", "car repair", "birthday gift", "gym membership", "moving van"]
STRANGERS = [("Zoe", "Cairo"), ("Yusuf", "Quito"), ("Wren", "Dublin"), ("Viktor", "Hanoi"), ("Uma", "Accra")]


def task_key(t: int, p: int, c: int) -> str:
    """Stable id of one synthetic task, used as the blind-paraphrase fixture key."""
    return f"{TOPICS[t][0]}|{PEOPLE[p]}|{CITIES[c]}"


def build_roster(n: int, seed: int = 11, paraphrases: Optional[Dict[str, str]] = None
                 ) -> Tuple[List[AgentRecord], List[Dict]]:
    """n cards plus 80 labelled queries: 30 exact, 30 paraphrase, 20 NEW (10 unrelated, 10 near-miss).

    ``paraphrases`` (task key to text, see load_paraphrases) replaces the same-author paraphrase
    text; which queries are paraphrases does not change, so both sets are paired.
    """
    rng = random.Random(seed)
    combos = [(t, p, c) for t in range(len(TOPICS)) for p in range(len(PEOPLE)) for c in range(len(CITIES))]
    rng.shuffle(combos)
    records: List[AgentRecord] = []
    meta: List[Tuple[int, int, int]] = []
    for t, p, c in combos[:n]:
        word, _, aliases = TOPICS[t]
        age = rng.randint(0, 90)
        records.append(AgentRecord(
            name=f"{word.title()} {PEOPLE[p]} {CITIES[c]}",
            description=f"handle the {word} for {PEOPLE[p]} in {CITIES[c]}",
            summary=f"Finished the {word} task for {PEOPLE[p]} ({CITIES[c]}).",
            entities=[f"{PEOPLE[p].lower()}@{CITIES[c].lower()}.test"],
            aliases=list(aliases),
            created_at=NOW - timedelta(days=age + 1),
            last_used_at=NOW - timedelta(days=age),
        ))
        meta.append((t, p, c))
    queries: List[Dict] = []
    pick = random.Random(seed + 1)
    for idx in pick.sample(range(len(records)), min(30, len(records))):
        t, p, c = meta[idx]
        queries.append({"text": f"any update on the {TOPICS[t][0]} with {PEOPLE[p]} in {CITIES[c]}?",
                        "expected": records[idx].name, "kind": "exact"})
    for idx in pick.sample(range(len(records)), min(30, len(records))):
        t, p, c = meta[idx]
        key = task_key(t, p, c)
        if paraphrases is not None:
            if key not in paraphrases:
                raise ValueError(f"paraphrase fixture has no entry for {key!r}; re-run make_blind_paraphrases")
            text = paraphrases[key]
        else:  # names the person, as a user would, but no topic word, alias or city
            text = f"what happened with the {TOPICS[t][1]} for {PEOPLE[p]}?"
        queries.append({"text": text, "expected": records[idx].name, "kind": "paraphrase", "key": key})
    for k in range(10):  # nothing in the roster covers these
        queries.append({"text": f"book a tattoo appointment with studio {k} and plan the {k + 2}th garden party",
                        "expected": None, "kind": "new", "near_miss": False})
    for k, idx in enumerate(pick.sample(range(len(records)), min(5, len(records)))):
        _, p, c = meta[idx]  # a known contact, but a task no card covers
        queries.append({"text": f"can you sort out a {OTHER_TASKS[k]} with {PEOPLE[p]} in {CITIES[c]}?",
                        "expected": None, "kind": "new", "near_miss": True})
    for k, (who, where) in enumerate(STRANGERS):  # a known task word, but a contact nobody has
        queries.append({"text": f"we need the {TOPICS[k * 2][0]} done for {who} in {where}",
                        "expected": None, "kind": "new", "near_miss": True})
    return records, queries


def strip_aliases(records: List[AgentRecord]) -> List[AgentRecord]:
    return [AgentRecord(**{**r.__dict__, "aliases": []}) for r in records]


def evaluate(records: List[AgentRecord], queries: List[Dict]) -> Dict:
    """Metrics plus the per-query hit lists (``hits``), so rankers can be compared paired."""
    hits: Dict[str, List[bool]] = {f"{m}{s}": [] for m in ("@8", "@50") for s in ("", " paraphrase")}
    new_false: List[bool] = []
    near_miss_false: List[bool] = []
    times = []
    for q in queries:
        t0 = time.perf_counter()
        ranked = stage1(records, q["text"], NOW, k=STAGE1_K)  # the top 8 is a prefix of the same sort
        times.append((time.perf_counter() - t0) * 1000)
        if q["kind"] == "new":
            matched = bool(ranked) and ranked[0][1] >= NEW_SCORE_THRESHOLD
            new_false.append(matched)
            if q.get("near_miss"):
                near_miss_false.append(matched)
            continue
        names = [r.name for r, _ in ranked]
        for m, depth in (("@8", K), ("@50", STAGE1_K)):
            hit = q["expected"] in names[:depth]
            hits[m].append(hit)
            if q["kind"] == "paraphrase":
                hits[f"{m} paraphrase"].append(hit)
    out: Dict = {f"recall{key}": sum(v) / len(v) if v else 0.0 for key, v in hits.items()}
    out["NEW false-match"] = sum(new_false) / len(new_false)
    out["NEW false-match near-miss"] = sum(near_miss_false) / len(near_miss_false) if near_miss_false else 0.0
    out["p50 ms"] = statistics.median(times)
    out["hits"] = hits
    out["new_false"] = new_false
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
             "| NEW false-match (all / near-miss) | p50 ms | roster tokens old to new |",
             "|---|---|---|---|---|---|---|---|---|"]
    for n, res in results.items():
        old, new = res["tokens"]
        for name in ("bm25", "bm25+aliases"):
            m = res[name]
            lines.append(f"| {n} | {name} | {m['recall@8']:.2f} | {m['recall@50']:.2f} | {m['recall@8 paraphrase']:.2f} | "
                         f"{m['recall@50 paraphrase']:.2f} | {m['NEW false-match']:.2f} / {m['NEW false-match near-miss']:.2f} | "
                         f"{m['p50 ms']:.1f} | {old} to {new} |")
    return "\n".join(lines)


if __name__ == "__main__":
    print(markdown(run()))
