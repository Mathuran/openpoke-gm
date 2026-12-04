"""Offline routing benchmark for the agent directory ranker ($0, deterministic, no LLM).

Compares two stage-1 rankers on synthetic rosters (N = 50/200/1000):
  bm25          name + description + summary + entities
  bm25+aliases  the same plus the aliases the execution agent wrote
(The Jev stage needs live calls; it is measured by the paid suites, not here.)

Metrics: recall@8 and stage-1 recall@50 overall and on the paraphrase subset, NEW
false-match rate, ranking latency, and roster prompt tokens (old names-only list vs new
working set). Jev only re-orders stage 1's top 50, so recall@50 is the ceiling for the
whole two-stage pipeline: whatever BM25 drops there, Jev can never recover.

Paraphrases: when ``fixtures/blind_paraphrases.json`` exists (written by
``make_blind_paraphrases.py``: another model, from each task's intent only, never the card
text) it is used and compared paired with the same-author set; otherwise the same-author set
is used. The report says which.

    python -m benchmarks.ranker_bench                    # prints a markdown report
    python -m benchmarks.ranker_bench --same-author      # ignore the blind fixture
"""

from __future__ import annotations

import argparse
import json
import math
import random
import statistics
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Dict, List, Optional, Tuple

from server.services.execution.directory import AgentRecord
from server.services.execution.ranker import STAGE1_K, stage1

NOW = datetime(2026, 12, 4, tzinfo=timezone.utc)
K = 8
SIZES = (50, 200, 1000)
BLIND_FIXTURE = Path(__file__).resolve().parent / "fixtures" / "blind_paraphrases.json"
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


def paraphrase_targets(sizes=SIZES) -> List[Dict[str, str]]:
    """Every task the paraphrase subset asks about, across all roster sizes, as intent only.

    This is the generator's whole input: topic intent, person and city. No card text.
    """
    keys = set()
    for n in sizes:
        keys.update(q["key"] for q in build_roster(n)[1] if q["kind"] == "paraphrase")
    out = []
    for key in sorted(keys):
        topic, person, city = key.split("|")
        out.append({"key": key, "intent": INTENTS[topic], "person": person, "city": city})
    return out


def load_paraphrases(path: Path = BLIND_FIXTURE) -> Optional[Dict]:
    """The blind-paraphrase fixture as {"author_model", "paraphrases": {key: text}}, or None if absent.

    Format (written by make_blind_paraphrases.py):
      {"version": 1, "author_model": str, "generated_at": str, "prompt_template": str,
       "items": [{"key": "topic|Person|City", "intent": str, "person": str, "city": str, "text": str}, ...]}
    """
    path = Path(path)
    if not path.exists():
        return None
    data = json.loads(path.read_text(encoding="utf-8"))
    if data.get("version") != 1 or not isinstance(data.get("items"), list):
        raise ValueError(f"{path}: expected version 1 with an 'items' list")
    paraphrases: Dict[str, str] = {}
    for item in data["items"]:
        key, text = item.get("key"), item.get("text")
        if not isinstance(key, str) or key.count("|") != 2 or not isinstance(text, str) or not text.strip():
            raise ValueError(f"{path}: bad item {item!r}")
        paraphrases[key] = text.strip()
    return {"author_model": str(data.get("author_model", "unknown")), "paraphrases": paraphrases, "path": str(path)}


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


def paraphrase_set_label(blind: Optional[Dict]) -> str:
    if blind is None:
        return ("same-author (written alongside the cards; no blind fixture at "
                f"`benchmarks/fixtures/{BLIND_FIXTURE.name}`, so this may overstate or understate real wording)")
    return (f"blind, {len(blind['paraphrases'])} paraphrases written by `{blind['author_model']}` from each task's "
            f"intent only, never the card text (`{Path(blind['path']).name}`)")


def run(blind: Optional[Dict] = None) -> Dict[int, Dict]:
    """Per N: both rankers' metrics. With ``blind`` (see load_paraphrases) the paraphrase subset uses
    the blind texts, and the same-author results on the same tasks are kept for a paired comparison."""
    out: Dict[int, Dict] = {}
    for n in SIZES:
        records, queries = build_roster(n, paraphrases=blind["paraphrases"] if blind else None)
        old, new = prompt_tokens(records)
        plain = strip_aliases(records)
        out[n] = {
            "bm25": evaluate(plain, queries),
            "bm25+aliases": evaluate(records, queries),
            "tokens": (old, new),
            "paraphrase_set": paraphrase_set_label(blind),
        }
        if blind:
            _, same = build_roster(n)
            out[n]["same_author"] = {"bm25": evaluate(plain, same)["hits"], "bm25+aliases": evaluate(records, same)["hits"]}
    return out


RANKERS = ("bm25", "bm25+aliases")
ALPHA = 0.05


def wilson(k: int, n: int, z: float = 1.959964) -> Tuple[float, float]:
    """95% Wilson score interval for k successes out of n (stays inside [0, 1], sane at 0 and n)."""
    if n == 0:
        return 0.0, 1.0
    p = k / n
    denom = 1 + z * z / n
    centre = (p + z * z / (2 * n)) / denom
    half = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / denom
    return max(0.0, centre - half), min(1.0, centre + half)


def mcnemar_exact(a: List[bool], b: List[bool]) -> Tuple[int, int, float]:
    """Exact two-sided McNemar test on paired outcomes of the same queries.

    Returns (a-only hits, b-only hits, p). Only discordant pairs carry information; under H0
    each is equally likely to go either way, so the a-only count is Binomial(b01 + b10, 1/2).
    """
    if len(a) != len(b):
        raise ValueError("paired outcomes must have the same length")
    a_only = sum(1 for x, y in zip(a, b) if x and not y)
    b_only = sum(1 for x, y in zip(a, b) if y and not x)
    n = a_only + b_only
    if n == 0:
        return 0, 0, 1.0
    tail = sum(math.comb(n, i) for i in range(min(a_only, b_only) + 1)) / 2 ** n
    return a_only, b_only, min(1.0, 2 * tail)


def _cell(hits: List[bool]) -> str:
    lo, hi = wilson(sum(hits), len(hits))
    return f"{sum(hits) / len(hits):.2f} [{lo:.2f}, {hi:.2f}]" if hits else "n/a"


def comparisons(results: Dict[int, Dict]) -> List[Dict]:
    """Paired bm25 vs bm25+aliases on the same queries, per N and metric."""
    rows = []
    for n, res in results.items():
        a, b = res[RANKERS[0]], res[RANKERS[1]]
        series = [(f"recall{key}", a["hits"][key], b["hits"][key]) for key in a["hits"]]
        series.append(("NEW false-match", a["new_false"], b["new_false"]))
        for metric, xa, xb in series:
            a_only, b_only, p = mcnemar_exact(xa, xb)
            rows.append({"N": n, "metric": metric, "n": len(xa), "a_only": a_only, "b_only": b_only, "p": p,
                         "significant": p < ALPHA})
    return rows


def _verdict(a_only: int, b_only: int, p: float) -> str:
    if a_only + b_only == 0:
        return "identical"
    return "significant" if p < ALPHA else f"not significant (p >= {ALPHA})"


def markdown(results: Dict[int, Dict]) -> str:
    label = next(iter(results.values())).get("paraphrase_set", paraphrase_set_label(None))
    lines = [f"Paraphrase set: {label}.", "",
             "Recall cells are the rate with its 95% Wilson interval; each N has 60 routed queries "
             "(30 of them paraphrases) and 20 NEW queries (10 of them near misses).", "",
             "| N | ranker | recall@8 | recall@50 (stage-1 ceiling) | recall@8 paraphrase | recall@50 paraphrase "
             "| NEW false-match (all / near-miss) | p50 ms | roster tokens old to new |",
             "|---|---|---|---|---|---|---|---|---|"]
    for n, res in results.items():
        old, new = res["tokens"]
        for name in RANKERS:
            m = res[name]
            h = m["hits"]
            lines.append(f"| {n} | {name} | {_cell(h['@8'])} | {_cell(h['@50'])} | {_cell(h['@8 paraphrase'])} | "
                         f"{_cell(h['@50 paraphrase'])} | {m['NEW false-match']:.2f} / {m['NEW false-match near-miss']:.2f} | "
                         f"{m['p50 ms']:.1f} | {old} to {new} |")
    lines += ["", f"Paired comparison, {RANKERS[0]} vs {RANKERS[1]} on the same queries (exact McNemar, two-sided; "
              f"discordant = queries only one ranker got right):", "",
              "| N | metric | queries | only bm25 | only bm25+aliases | p | verdict |", "|---|---|---|---|---|---|---|"]
    for row in comparisons(results):
        lines.append(f"| {row['N']} | {row['metric']} | {row['n']} | {row['a_only']} | {row['b_only']} | "
                     f"{row['p']:.3f} | {_verdict(row['a_only'], row['b_only'], row['p'])} |")
    if any("same_author" in res for res in results.values()):
        lines += ["", "Same-author vs blind paraphrases on the same tasks (exact McNemar; a positive gap means the "
                  "same-author set inflated recall):", "",
                  "| N | ranker | metric | same-author | blind | only same-author | only blind | p | verdict |",
                  "|---|---|---|---|---|---|---|---|---|"]
        for n, res in results.items():
            for name in RANKERS:
                for key in ("@8 paraphrase", "@50 paraphrase"):
                    same, blind = res["same_author"][name][key], res[name]["hits"][key]
                    a_only, b_only, p = mcnemar_exact(same, blind)
                    lines.append(f"| {n} | {name} | recall{key} | {_cell(same)} | {_cell(blind)} | {a_only} | {b_only} | "
                                 f"{p:.3f} | {_verdict(a_only, b_only, p)} |")
    return "\n".join(lines)


def main(argv: Optional[List[str]] = None) -> None:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--paraphrases", type=Path, default=BLIND_FIXTURE, help="blind-paraphrase fixture to use if present")
    ap.add_argument("--same-author", action="store_true", help="ignore the blind fixture")
    args = ap.parse_args(argv)
    blind = None if args.same_author else load_paraphrases(args.paraphrases)
    print(markdown(run(blind)))


if __name__ == "__main__":
    main()
