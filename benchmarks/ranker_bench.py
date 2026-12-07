"""Offline routing benchmark for the agent directory ranker ($0, deterministic, no LLM).

Compares rankers on synthetic agent directories (N = 50/200/1000):
  bm25              name + description + summary + entities
  bm25+aliases      the same plus the aliases the execution agent wrote
  bm25+aliases+Jev  the real two-stage ``rank_agents`` (needs live Jev calls: ``--jev``, a few cents)

Metrics: recall@8 and stage-1 recall@50 overall and on the paraphrase subset, NEW
false-match rate, ranking latency, and directory prompt tokens (old names-only list vs new
working set). Jev only re-orders stage 1's top 50, so recall@50 is the ceiling for the
whole two-stage pipeline: whatever BM25 drops there, Jev can never recover.

Paraphrases: when ``fixtures/blind_paraphrases.json`` exists (written by
``make_blind_paraphrases.py``: another model, from each task's intent only, never the card
text) it is used and compared paired with the same-author set; otherwise the same-author set
is used. The report says which.

    python -m benchmarks.ranker_bench                    # prints a markdown report
    python -m benchmarks.ranker_bench --same-author      # ignore the blind fixture
    python -m benchmarks.ranker_bench --jev --max-usd 0.5   # also run the Jev stage live (paid, cents); saves its raw results
    python -m benchmarks.ranker_bench --jev-results benchmarks/reports/data/ranker-jev-2026-12-04.json   # re-render, $0
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import json
import math
import random
import statistics
import sys
import time
from collections import Counter
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx

from benchmarks.report import wilson
from server.openrouter_client.metering import METER
from server.services.execution import ranker
from server.services.execution.directory import AgentRecord
from server.services.execution.ranker import STAGE1_K, stage1
from server.services.models import jev

NOW = datetime(2026, 12, 4, tzinfo=UTC)
K = 8
SIZES = (50, 200, 1000)
BLIND_FIXTURE = Path(__file__).resolve().parent / "fixtures" / "blind_paraphrases.json"
# A top score below this means "nothing matches", so the ranker would hand the interaction agent a NEW.
NEW_SCORE_THRESHOLD = 2.5

# (topic word, same-author paraphrase, aliases the agent would write from the user's instructions)
# The paraphrase shares no token with the card *or* its aliases (test_paraphrases_share_no_card_tokens),
# so aliases cannot score on it by construction; they only help when a user happens to say an alias
# word, which is what the blind (other-model) paraphrase set measures.
TOPICS: list[tuple[str, str, list[str]]] = [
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
INTENTS: dict[str, str] = {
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
PEOPLE = [
    "Alice",
    "Bruno",
    "Chen",
    "Dara",
    "Elif",
    "Farid",
    "Gita",
    "Hugo",
    "Iris",
    "Jonas",
    "Kira",
    "Liam",
    "Mina",
    "Noor",
    "Omar",
    "Priya",
    "Quinn",
    "Rosa",
    "Sven",
    "Tara",
]
CITIES = ["Tokyo", "Lisbon", "Austin", "Nairobi", "Oslo", "Lima", "Seoul", "Perth"]
# Near-miss NEW requests: a known contact with a task no card covers, or a known task word
# with a contact nobody has. They share card words, so a score threshold can mistake them.
OTHER_TASKS = ["dentist appointment", "car repair", "birthday gift", "gym membership", "moving van"]
STRANGERS = [("Zoe", "Cairo"), ("Yusuf", "Quito"), ("Wren", "Dublin"), ("Viktor", "Hanoi"), ("Uma", "Accra")]


def task_key(t: int, p: int, c: int) -> str:
    """Stable id of one synthetic task, used as the blind-paraphrase fixture key."""
    return f"{TOPICS[t][0]}|{PEOPLE[p]}|{CITIES[c]}"


def build_directory(
    n: int, seed: int = 11, paraphrases: dict[str, str] | None = None
) -> tuple[list[AgentRecord], list[dict]]:
    """n cards plus 80 labelled queries: 30 exact, 30 paraphrase, 20 NEW (10 unrelated, 10 near-miss).

    ``paraphrases`` (task key to text, see load_paraphrases) replaces the same-author paraphrase
    text; which queries are paraphrases does not change, so both sets are paired.
    """
    rng = random.Random(seed)
    combos = [(t, p, c) for t in range(len(TOPICS)) for p in range(len(PEOPLE)) for c in range(len(CITIES))]
    rng.shuffle(combos)
    records: list[AgentRecord] = []
    meta: list[tuple[int, int, int]] = []
    for t, p, c in combos[:n]:
        word, _, aliases = TOPICS[t]
        age = rng.randint(0, 90)
        records.append(
            AgentRecord(
                name=f"{word.title()} {PEOPLE[p]} {CITIES[c]}",
                description=f"handle the {word} for {PEOPLE[p]} in {CITIES[c]}",
                summary=f"Finished the {word} task for {PEOPLE[p]} ({CITIES[c]}).",
                entities=[f"{PEOPLE[p].lower()}@{CITIES[c].lower()}.test"],
                aliases=list(aliases),
                created_at=NOW - timedelta(days=age + 1),
                last_used_at=NOW - timedelta(days=age),
            )
        )
        meta.append((t, p, c))
    queries: list[dict] = []
    pick = random.Random(seed + 1)
    for idx in pick.sample(range(len(records)), min(30, len(records))):
        t, p, c = meta[idx]
        queries.append(
            {
                "text": f"any update on the {TOPICS[t][0]} with {PEOPLE[p]} in {CITIES[c]}?",
                "expected": records[idx].name,
                "kind": "exact",
            }
        )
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
    for k in range(10):  # nothing in the directory covers these
        queries.append(
            {
                "text": f"book a tattoo appointment with studio {k} and plan the {k + 2}th garden party",
                "expected": None,
                "kind": "new",
                "near_miss": False,
            }
        )
    for k, idx in enumerate(pick.sample(range(len(records)), min(5, len(records)))):
        _, p, c = meta[idx]  # a known contact, but a task no card covers
        queries.append(
            {
                "text": f"can you sort out a {OTHER_TASKS[k]} with {PEOPLE[p]} in {CITIES[c]}?",
                "expected": None,
                "kind": "new",
                "near_miss": True,
            }
        )
    for k, (who, where) in enumerate(STRANGERS):  # a known task word, but a contact nobody has
        queries.append(
            {
                "text": f"we need the {TOPICS[k * 2][0]} done for {who} in {where}",
                "expected": None,
                "kind": "new",
                "near_miss": True,
            }
        )
    return records, queries


def paraphrase_targets(sizes=SIZES) -> list[dict[str, str]]:
    """Every task the paraphrase subset asks about, across all directory sizes, as intent only.

    This is the generator's whole input: topic intent, person and city. No card text.
    """
    keys = set()
    for n in sizes:
        keys.update(q["key"] for q in build_directory(n)[1] if q["kind"] == "paraphrase")
    out = []
    for key in sorted(keys):
        topic, person, city = key.split("|")
        out.append({"key": key, "intent": INTENTS[topic], "person": person, "city": city})
    return out


def load_paraphrases(path: Path = BLIND_FIXTURE) -> dict | None:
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
    paraphrases: dict[str, str] = {}
    for item in data["items"]:
        key, text = item.get("key"), item.get("text")
        if not isinstance(key, str) or key.count("|") != 2 or not isinstance(text, str) or not text.strip():
            raise ValueError(f"{path}: bad item {item!r}")
        paraphrases[key] = text.strip()
    return {"author_model": str(data.get("author_model", "unknown")), "paraphrases": paraphrases, "path": str(path)}


def strip_aliases(records: list[AgentRecord]) -> list[AgentRecord]:
    return [AgentRecord(**{**r.__dict__, "aliases": []}) for r in records]


def evaluate(records: list[AgentRecord], queries: list[dict]) -> dict:
    """Metrics plus the per-query hit lists (``hits``), so rankers can be compared paired."""
    hits: dict[str, list[bool]] = {f"{m}{s}": [] for m in ("@8", "@50") for s in ("", " paraphrase")}
    new_false: list[bool] = []
    near_miss_false: list[bool] = []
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
    out: dict = {f"recall{key}": sum(v) / len(v) if v else 0.0 for key, v in hits.items()}
    out["NEW false-match"] = sum(new_false) / len(new_false)
    out["NEW false-match near-miss"] = sum(near_miss_false) / len(near_miss_false) if near_miss_false else 0.0
    out["p50 ms"] = statistics.median(times)
    out["hits"] = hits
    out["new_false"] = new_false
    return out


def _tokens(text: str) -> int:
    return round(len(text) / 4)  # rough chars-per-token; same estimate on both sides


def prompt_tokens(records: list[AgentRecord]) -> tuple[int, int]:
    """(old names-only list, new working set of K lines + footer)."""
    old = _tokens("\n".join(r.name for r in records))
    shown = "\n".join(f"- {r.name}: {r.one_line()} (last active 3d ago)" for r in records[:K])
    new = _tokens(shown + f"\n{max(0, len(records) - K)} other agents not shown; use find_agents")
    return old, new


def paraphrase_set_label(blind: dict | None) -> str:
    if blind is None:
        return (
            "same-author (written alongside the cards; no blind fixture at "
            f"`benchmarks/fixtures/{BLIND_FIXTURE.name}`, so this may overstate or understate real wording)"
        )
    return (
        f"blind, {len(blind['paraphrases'])} paraphrases written by `{blind['author_model']}` from each task's "
        f"intent only, never the card text (`{Path(blind['path']).name}`)"
    )


def run(blind: dict | None = None) -> dict[int, dict]:
    """Per N: both rankers' metrics. With ``blind`` (see load_paraphrases) the paraphrase subset uses
    the blind texts, and the same-author results on the same tasks are kept for a paired comparison."""
    out: dict[int, dict] = {}
    for n in SIZES:
        records, queries = build_directory(n, paraphrases=blind["paraphrases"] if blind else None)
        old, new = prompt_tokens(records)
        plain = strip_aliases(records)
        out[n] = {
            "bm25": evaluate(plain, queries),
            "bm25+aliases": evaluate(records, queries),
            "tokens": (old, new),
            "paraphrase_set": paraphrase_set_label(blind),
            "blind_texts": blind["paraphrases"] if blind else None,
        }
        if blind:
            _, same = build_directory(n)
            out[n]["same_author"] = {
                "bm25": evaluate(plain, same)["hits"],
                "bm25+aliases": evaluate(records, same)["hits"],
            }
    return out


RANKERS = ("bm25", "bm25+aliases")
ALPHA = 0.05


def mcnemar_exact(a: list[bool], b: list[bool]) -> tuple[int, int, float]:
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
    tail = sum(math.comb(n, i) for i in range(min(a_only, b_only) + 1)) / 2**n
    return a_only, b_only, min(1.0, 2 * tail)


def _cell(hits: list[bool]) -> str:
    lo, hi = wilson(sum(hits), len(hits))
    return f"{sum(hits) / len(hits):.2f} [{lo:.2f}, {hi:.2f}]" if hits else "n/a"


def comparisons(results: dict[int, dict]) -> list[dict]:
    """Paired bm25 vs bm25+aliases on the same queries, per N and metric."""
    rows = []
    for n, res in results.items():
        a, b = res[RANKERS[0]], res[RANKERS[1]]
        series = [(f"recall{key}", a["hits"][key], b["hits"][key]) for key in a["hits"]]
        series.append(("NEW false-match", a["new_false"], b["new_false"]))
        for metric, xa, xb in series:
            a_only, b_only, p = mcnemar_exact(xa, xb)
            rows.append(
                {
                    "N": n,
                    "metric": metric,
                    "n": len(xa),
                    "a_only": a_only,
                    "b_only": b_only,
                    "p": p,
                    "significant": p < ALPHA,
                }
            )
    return rows


def _verdict(a_only: int, b_only: int, p: float) -> str:
    if a_only + b_only == 0:
        return "identical"
    return "significant" if p < ALPHA else f"not significant (p >= {ALPHA})"


def markdown(results: dict[int, dict]) -> str:
    label = next(iter(results.values())).get("paraphrase_set", paraphrase_set_label(None))
    lines = [
        f"Paraphrase set: {label}.",
        "",
        "Recall cells are the rate with its 95% Wilson interval; each N has 60 routed queries "
        "(30 of them paraphrases) and 20 NEW queries (10 of them near misses).",
        "",
        "| N | ranker | recall@8 | recall@50 (stage-1 ceiling) | recall@8 paraphrase | recall@50 paraphrase "
        "| NEW false-match (all / near-miss) | p50 ms | directory tokens old to new |",
        "|---|---|---|---|---|---|---|---|---|",
    ]
    for n, res in results.items():
        old, new = res["tokens"]
        for name in RANKERS:
            m = res[name]
            h = m["hits"]
            lines.append(
                f"| {n} | {name} | {_cell(h['@8'])} | {_cell(h['@50'])} | {_cell(h['@8 paraphrase'])} | "
                f"{_cell(h['@50 paraphrase'])} | {m['NEW false-match']:.2f} / {m['NEW false-match near-miss']:.2f} | "
                f"{m['p50 ms']:.1f} | {old} to {new} |"
            )
    lines += [
        "",
        f"Paired comparison, {RANKERS[0]} vs {RANKERS[1]} on the same queries (exact McNemar, two-sided; "
        f"discordant = queries only one ranker got right):",
        "",
        "| N | metric | queries | only bm25 | only bm25+aliases | p | verdict |",
        "|---|---|---|---|---|---|---|",
    ]
    for row in comparisons(results):
        lines.append(
            f"| {row['N']} | {row['metric']} | {row['n']} | {row['a_only']} | {row['b_only']} | "
            f"{row['p']:.3f} | {_verdict(row['a_only'], row['b_only'], row['p'])} |"
        )
    if any("same_author" in res for res in results.values()):
        lines += [
            "",
            "Same-author vs blind paraphrases on the same tasks (exact McNemar; a positive gap means the "
            "same-author set inflated recall):",
            "",
            "| N | ranker | metric | same-author | blind | only same-author | only blind | p | verdict |",
            "|---|---|---|---|---|---|---|---|---|",
        ]
        for n, res in results.items():
            for name in RANKERS:
                for key in ("@8 paraphrase", "@50 paraphrase"):
                    same, blind = res["same_author"][name][key], res[name]["hits"][key]
                    a_only, b_only, p = mcnemar_exact(same, blind)
                    lines.append(
                        f"| {n} | {name} | recall{key} | {_cell(same)} | {_cell(blind)} | {a_only} | {b_only} | "
                        f"{p:.3f} | {_verdict(a_only, b_only, p)} |"
                    )
    return "\n".join(lines)


# --- Jev stage (live, paid: a few cents) ----------------------------------------------------------

JEV_RANKER = "bm25+aliases+Jev"
JEV_NO_SKIP = "bm25+aliases+Jev, no R8 skip"
JEV_RESULTS = Path(__file__).resolve().parent / "reports" / "data" / "ranker-jev-2026-12-04.json"


class SpendCapReachedError(RuntimeError):
    pass


class JevMeter:
    """Records every HTTP call ``server.services.models.jev`` makes: latency, outcome and the cost OpenRouter reports.

    Wraps ``httpx.AsyncClient.post`` so the real ``jev`` code (timeout, parsing, fallback) is what gets measured.
    ``timeout`` covers both httpx's own timeout and ``rank_agents`` cancelling the call at ``jev.TIMEOUT_SECONDS``.

    While attached, the process-wide LLM meter is off: this class counts the calls and enforces its own cap, and the
    shared meter (which ``jev`` now reports to) would also write each call to the app's trace files in the data dir.
    """

    def __init__(self) -> None:
        self.calls: list[dict] = []

    @property
    def spent(self) -> float:
        return sum(c["cost"] for c in self.calls)

    @contextlib.contextmanager
    def attach(self) -> Iterator[JevMeter]:
        original = httpx.AsyncClient.post
        meter = self
        shared_was_enabled = METER.enabled
        METER.enabled = False

        async def post(client, *args, **kwargs):
            t0 = time.perf_counter()
            outcome, cost = "error", 0.0
            try:
                resp = await original(client, *args, **kwargs)
                if resp.status_code >= 400:
                    outcome = f"http_{resp.status_code}"
                else:
                    outcome = "ok"
                    try:
                        cost = float((resp.json().get("usage") or {}).get("cost") or 0.0)
                    except Exception:
                        pass
                return resp
            except (asyncio.CancelledError, httpx.TimeoutException):
                outcome = "timeout"
                raise
            finally:
                meter.calls.append({"ms": (time.perf_counter() - t0) * 1000, "outcome": outcome, "cost": cost})

        httpx.AsyncClient.post = post
        try:
            yield self
        finally:
            httpx.AsyncClient.post = original
            METER.enabled = shared_was_enabled


def percentile(values: list[float], p: float) -> float:
    """Nearest-rank percentile; 0.0 for no values."""
    if not values:
        return 0.0
    ordered = sorted(values)
    return ordered[min(len(ordered) - 1, max(0, math.ceil(p / 100 * len(ordered)) - 1))]


async def _rank_once(records: list[AgentRecord], q: dict, meter: JevMeter) -> dict:
    """One query through the real ``rank_agents``; what happened, as a JSON-able dict."""
    before = len(meter.calls)
    t0 = time.perf_counter()
    ranking = await ranker.rank_agents(records, q["text"], NOW, k=K, use_jev=True)
    ms = (time.perf_counter() - t0) * 1000
    names = [r.name for r, _ in ranking]
    asked = bool(ranking) and not ranking.skipped_jev
    rec = {
        "text": q["text"],
        "kind": q["kind"],
        "near_miss": bool(q.get("near_miss")),
        "ms": ms,
        "skipped": ranking.skipped_jev,
        "used_jev": ranking.used_jev,
        "fallback": asked and not ranking.used_jev,
        "jev_calls": len(meter.calls) - before,
        "likely": list(ranking.likely),
        "likely_new": ranking.likely_new,
        "p_new": ranking.p_new,
    }
    if q["kind"] == "new":
        top_score = ranking[0][1] if ranking else 0.0
        if ranking.used_jev:  # the pipeline's pick is an agent unless NEW has at least as much probability
            rec["new_false"] = top_score > (ranking.p_new or 0.0)
        elif ranking.skipped_jev:  # BM25 was decisive: the leader is the pick, Jev never gets to say NEW
            rec["new_false"] = True
        else:  # Jev failed: back to the stage-1 score threshold, like the bm25 rows
            rec["new_false"] = top_score >= NEW_SCORE_THRESHOLD
        rec["hint_false"] = bool(
            ranking.likely
        )  # the interaction agent is told "likely match: X" for a request that is new
    else:
        rec["hit8"] = q["expected"] in names[:K]
        rec["top1"] = bool(names) and names[0] == q["expected"]
        rec["hint"] = bool(ranking.likely)
        rec["hint_right"] = q["expected"] in ranking.likely
    return rec


async def evaluate_jev(
    records: list[AgentRecord],
    queries: list[dict],
    meter: JevMeter,
    max_usd: float,
    cache: dict[str, dict] | None = None,
) -> dict:
    """Run the real two-stage ranker on every query, sequentially (clean latency). ``cache`` (keyed by text and
    expected agent, since two paraphrases can share a text) lets two query sets that share most queries reuse
    calls. Stops with SpendCapReachedError once the cap is spent."""
    cache = {} if cache is None else cache
    start_stats = dict(ranker.stats)
    start_calls = len(meter.calls)
    out = []
    for q in queries:
        key = f"{q['text']}\x00{q['expected']}"
        if key not in cache:
            if meter.spent >= max_usd:
                raise SpendCapReachedError(f"Jev spend reached the ${max_usd:.2f} cap after {len(meter.calls)} calls")
            cache[key] = await _rank_once(records, q, meter)
        out.append({**cache[key], "kind": q["kind"], "near_miss": bool(q.get("near_miss"))})
    delta = {k: ranker.stats[k] - start_stats[k] for k in ranker.stats}
    return {"queries": out, "stats": delta, "calls": meter.calls[start_calls:]}


def jev_hits(res: dict) -> dict[str, list[bool]]:
    """Per-query outcomes of an ``evaluate_jev`` result, in the same shape the bm25 rows use (True = right)."""
    q = res["queries"]
    routed = [x for x in q if x["kind"] != "new"]
    new = [x for x in q if x["kind"] == "new"]
    return {
        "@8": [x["hit8"] for x in routed],
        "@8 paraphrase": [x["hit8"] for x in routed if x["kind"] == "paraphrase"],
        "top1": [x["top1"] for x in routed],
        "NEW correct": [not x["new_false"] for x in new],
        "NEW correct near-miss": [not x["new_false"] for x in new if x["near_miss"]],
        "NEW correct unrelated": [not x["new_false"] for x in new if not x["near_miss"]],
    }


def stage1_hits(records: list[AgentRecord], queries: list[dict]) -> dict[str, list[bool]]:
    """The bm25+aliases counterpart of ``jev_hits`` (stage 1 only, score threshold for NEW)."""
    hit8, top1, hit8_para = [], [], []
    new_all, new_near, new_unrel = [], [], []
    for q in queries:
        ranked = stage1(records, q["text"], NOW, k=STAGE1_K)
        names = [r.name for r, _ in ranked]
        if q["kind"] == "new":
            correct = not (bool(ranked) and ranked[0][1] >= NEW_SCORE_THRESHOLD)
            new_all.append(correct)
            (new_near if q.get("near_miss") else new_unrel).append(correct)
            continue
        hit = q["expected"] in names[:K]
        hit8.append(hit)
        top1.append(bool(names) and names[0] == q["expected"])
        if q["kind"] == "paraphrase":
            hit8_para.append(hit)
    return {
        "@8": hit8,
        "@8 paraphrase": hit8_para,
        "top1": top1,
        "NEW correct": new_all,
        "NEW correct near-miss": new_near,
        "NEW correct unrelated": new_unrel,
    }


def ambiguous_count(records: list[AgentRecord], queries: list[dict]) -> int:
    """Routed queries whose target cannot be told from other cards: several cards share its topic and person and
    the text names no city. Top-1 cannot reach 1.0 on these, and recall@8 means "among the look-alikes"."""
    pairs = Counter(tuple(r.name.split(" ")[:2]) for r in records)
    n = 0
    for q in queries:
        if q["kind"] == "new":
            continue
        topic, person, city = q["expected"].split(" ")
        n += pairs[(topic, person)] > 1 and city.lower() not in q["text"].lower()
    return n


def run_jev(blind: dict | None, max_usd: float) -> dict:
    """Live: both Jev variants (with and without the R8 skip) on every directory size and, if ``blind`` is
    given, also on the same-author paraphrases. Returns raw, JSON-able results plus the real spend."""
    if not jev.available():
        raise SystemExit(
            "Jev is unavailable (no OPENROUTER_API_KEY, or OPENPOKE_JEV=off): refusing to report numbers "
            "that would silently be stage 1 only"
        )
    meter = JevMeter()
    started = datetime.now(UTC).isoformat(timespec="seconds")
    sizes: dict[str, dict] = {}
    original_min = ranker.JEV_SKIP_MIN_SCORE
    with meter.attach():
        for n in SIZES:
            records, queries = build_directory(n, paraphrases=blind["paraphrases"] if blind else None)
            same_para = [q for q in build_directory(n)[1] if q["kind"] == "paraphrase"] if blind else []
            entry: dict = {}
            for name, min_score in (("jev", original_min), ("jev_no_skip", float("inf"))):
                ranker.JEV_SKIP_MIN_SCORE = min_score  # inf: bm25_decisive is never true, so Jev answers every query
                try:
                    cache: dict[str, dict] = {}
                    entry[name] = asyncio.run(evaluate_jev(records, queries, meter, max_usd, cache))
                    if same_para:
                        entry[name]["same_author_paraphrases"] = asyncio.run(
                            evaluate_jev(records, same_para, meter, max_usd, cache)
                        )["queries"]
                finally:
                    ranker.JEV_SKIP_MIN_SCORE = original_min
            sizes[str(n)] = entry
    calls = meter.calls
    return {
        "version": 1,
        "meta": {
            "started": started,
            "jev_model": jev.MODEL,
            "timeout_seconds": jev.TIMEOUT_SECONDS,
            "max_usd": max_usd,
            "spent_usd": meter.spent,
            "http_calls": len(calls),
            "paraphrase_set": paraphrase_set_label(blind),
            "blind_author": blind["author_model"] if blind else None,
            "skip_ratio": ranker.JEV_SKIP_RATIO,
            "skip_min_score": ranker.JEV_SKIP_MIN_SCORE,
            "likely_margin": ranker.LIKELY_MARGIN,
        },
        "sizes": sizes,
    }


def _rate(k: int, n: int) -> str:
    lo, hi = wilson(k, n)
    return f"{k / n:.2f} [{lo:.2f}, {hi:.2f}]" if n else "n/a"


def jev_markdown(results: dict[int, dict], data: dict) -> str:
    """Tables for the Jev row(s), from ``run_jev`` output and the offline results (same queries, paired)."""
    meta = data["meta"]
    lines = [
        f"## Jev stage (`{meta['jev_model']}`, live, {meta['started']})",
        "",
        f"Real `rank_agents`, sequential, {meta['timeout_seconds']} s timeout, k=8. Two variants: **{JEV_RANKER}** "
        f"(the shipped pipeline: R8 skips Jev when BM25's leader is >= {meta['skip_ratio']}x the runner-up and scores >= "
        f"{meta['skip_min_score']}) and **{JEV_NO_SKIP}** (Jev answers every query; the ablation). "
        f"Real spend ${meta['spent_usd']:.4f} over {meta['http_calls']} HTTP calls (cap ${meta['max_usd']:.2f}). "
        f"Paraphrase set: {meta['paraphrase_set']}.",
        "",
        "NEW false-match = the pipeline's pick is an existing agent. With Jev that means the top agent's probability "
        "beats NEW's; when R8 skipped Jev it always counts as a false match (the leader is the pick); if Jev failed it "
        "falls back to the same score threshold as the bm25 rows. `top-1` is the right agent ranked first.",
        "",
    ]
    amb = []
    for n_key in data["sizes"]:
        n = int(n_key)
        records, queries = build_directory(n, paraphrases=_blind_texts(results, n))
        amb.append(
            f"N={n}: {ambiguous_count(records, queries)} of 60"
            + (
                f" ({ambiguous_count(records, build_directory(n)[1])} with the same-author paraphrases)"
                if _blind_texts(results, n)
                else ""
            )
        )
    lines[-1:] = [
        "Ambiguous routed queries (several cards share the target's topic and person and the text names no city, so the "
        'right agent cannot be told from its look-alikes; top-1 cannot reach 1.00, and recall@8 there means "among the '
        'look-alikes"): ' + "; ".join(amb) + ".",
        "",
    ]
    head = (
        "| N | ranker | recall@8 | recall@8 paraphrase | top-1 | NEW false-match unrelated | NEW false-match near-miss "
        "| Jev call p50 / p95 ms |"
    )
    lines += [head, "|---|---|---|---|---|---|---|---|"]
    paired, reliab, hints = [], [], []
    for n_key, entry in data["sizes"].items():
        n = int(n_key)
        records, queries = build_directory(n, paraphrases=_blind_texts(results, n))
        base = stage1_hits(records, queries)
        rows = [("bm25+aliases", base, None)] + [
            (label, jev_hits(entry[key]), entry[key])
            for label, key in ((JEV_RANKER, "jev"), (JEV_NO_SKIP, "jev_no_skip"))
        ]
        for label, h, raw in rows:
            lat = ""
            if raw is not None:
                ok = [c["ms"] for c in raw["calls"] if c["outcome"] == "ok"]
                lat = f"{percentile(ok, 50):.0f} / {percentile(ok, 95):.0f}"
            size = {key: len(values) for key, values in h.items()}
            lines.append(
                f"| {n} | {label} | {_rate(sum(h['@8']), size['@8'])} | {_rate(sum(h['@8 paraphrase']), size['@8 paraphrase'])} | "
                f"{_rate(sum(h['top1']), size['top1'])} | "
                f"{_rate(size['NEW correct unrelated'] - sum(h['NEW correct unrelated']), size['NEW correct unrelated'])} | "
                f"{_rate(size['NEW correct near-miss'] - sum(h['NEW correct near-miss']), size['NEW correct near-miss'])} | {lat} |"
            )
        for label, key in ((JEV_RANKER, "jev"), (JEV_NO_SKIP, "jev_no_skip")):
            jh = jev_hits(entry[key])
            for metric, hkey in (
                ("recall@8", "@8"),
                ("recall@8 paraphrase", "@8 paraphrase"),
                ("top-1", "top1"),
                ("NEW correct (all 20)", "NEW correct"),
                ("NEW correct near-miss", "NEW correct near-miss"),
            ):
                a_only, b_only, p = mcnemar_exact(base[hkey], jh[hkey])
                paired.append(
                    f"| {n} | {label} | {metric} | {len(jh[hkey])} | {a_only} | {b_only} | {p:.3f} | {_verdict(a_only, b_only, p)} |"
                )
            raw = entry[key]
            calls = raw["calls"]
            fails = [c for c in calls if c["outcome"] != "ok"]
            timeouts = [c for c in calls if c["outcome"] == "timeout"]
            q = raw["queries"]
            asked = [x for x in q if not x["skipped"]]
            new_q = [x for x in q if x["kind"] == "new"]
            st = raw["stats"]
            skip_den = st["jev_asked"] + st["jev_skipped_decisive"]
            skip_rate = (
                f"{st['jev_skipped_decisive']} of {skip_den} ({st['jev_skipped_decisive'] / max(skip_den, 1):.0%})"
            )
            reliab.append(
                f"| {n} | {label} | {len(calls)} | {len(fails)} ({len(timeouts)} timeouts) | "
                f"{sum(x['fallback'] for x in asked)} of {len(asked)} | {skip_rate} | "
                f"{sum(x['skipped'] for x in new_q)} of {len(new_q)} | {sum(c['cost'] for c in calls):.4f} |"
            )
            routed = [x for x in q if x["kind"] != "new"]
            shown = [x for x in routed if x["hint"]]
            hints.append(
                f"| {n} | {label} | {len(shown)} of {len(routed)} | {sum(x['hint_right'] for x in shown)} of {len(shown)} | "
                f"{sum(x['likely_new'] for x in routed)} of {len(routed)} | "
                f"{sum(x['hint_false'] for x in new_q)} of {len(new_q)} | {sum(x['likely_new'] for x in new_q)} of {len(new_q)} |"
            )
    lines += [
        "",
        "Paired comparison against bm25+aliases on the same queries (exact McNemar, two-sided; for NEW, "
        '"right" = not matched to an existing agent):',
        "",
        "| N | Jev variant | metric | queries | only bm25+aliases right | only Jev right | p | verdict |",
        "|---|---|---|---|---|---|---|---|",
    ]
    lines += paired
    lines += [
        "",
        "Reliability and the R8 skip (`ranker.stats` deltas):",
        "",
        "| N | ranker | Jev HTTP calls | failed calls | rank calls that fell back to stage 1 | R8 skipped Jev | of the 20 NEW queries, skipped | Jev $ |",
        "|---|---|---|---|---|---|---|---|",
    ]
    lines += reliab
    lines += [
        "",
        "What the interaction agent is told (the `likely_match` hints):",
        "",
        "| N | ranker | routed queries with a hint | hint contains the right agent | routed queries wrongly told `likely_new_agent` (would spawn a duplicate) "
        "| NEW queries given a wrong `likely_match` | NEW queries given `likely_new_agent` |",
        "|---|---|---|---|---|---|---|",
    ]
    lines += hints
    same = [(int(n), e) for n, e in data["sizes"].items() if "same_author_paraphrases" in e["jev"]]
    if same:
        lines += [
            "",
            "Paraphrase recall@8 on both paraphrase sets (30 tasks each, same tasks). Same-author paraphrases share no word with "
            "any card (the hard set); blind ones were written by another model from the task's intent plus the person and city, "
            "so they often repeat the topic word, person and city. McNemar pairs Jev against bm25+aliases on the same set:",
            "",
            "| N | paraphrase set | bm25+aliases | Jev variant | with Jev | only bm25+aliases right | only Jev right | p | verdict |",
            "|---|---|---|---|---|---|---|---|---|",
        ]
        for n, e in same:
            for set_name in ("same-author", "blind"):
                if set_name == "same-author":
                    base_hits = results[n]["same_author"]["bm25+aliases"]["@8 paraphrase"]
                else:
                    base_hits = results[n]["bm25+aliases"]["hits"]["@8 paraphrase"]
                for label, key in ((JEV_RANKER, "jev"), (JEV_NO_SKIP, "jev_no_skip")):
                    jh = (
                        [x["hit8"] for x in e[key]["same_author_paraphrases"]]
                        if set_name == "same-author"
                        else jev_hits(e[key])["@8 paraphrase"]
                    )
                    a_only, b_only, p = mcnemar_exact(base_hits, jh)
                    lines.append(
                        f"| {n} | {set_name} | {_rate(sum(base_hits), len(base_hits))} | {label} | {_rate(sum(jh), len(jh))} | "
                        f"{a_only} | {b_only} | {p:.3g} | {_verdict(a_only, b_only, p)} |"
                    )
    return "\n".join(lines)


def _blind_texts(results: dict[int, dict], n: int) -> dict[str, str] | None:
    """The blind paraphrases the offline run used (None when same-author), for rebuilding the same queries."""
    return results[n].get("blind_texts")


def check_jev_matches(results: dict[int, dict], data: dict) -> None:
    """Saved Jev results must be for the query set that is being rendered, or the pairing is meaningless."""
    for n_key, entry in data["sizes"].items():
        n = int(n_key)
        _, queries = build_directory(n, paraphrases=_blind_texts(results, n))
        saved = [q["text"] for q in entry["jev"]["queries"]]
        if saved != [q["text"] for q in queries]:
            raise SystemExit(
                f"saved Jev results for N={n} were run on a different query set than the current one "
                f"(fixture or generator changed); re-run with --jev"
            )


def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument(
        "--paraphrases", type=Path, default=BLIND_FIXTURE, help="blind-paraphrase fixture to use if present"
    )
    ap.add_argument("--same-author", action="store_true", help="ignore the blind fixture")
    ap.add_argument(
        "--jev",
        action="store_true",
        help="also run the Jev stage live (PAID, cents; needs --max-usd); writes --jev-out",
    )
    ap.add_argument("--max-usd", type=float, help="hard cap on Jev spend for --jev")
    ap.add_argument(
        "--jev-out", type=Path, default=JEV_RESULTS, help="where --jev saves its raw results (default %(default)s)"
    )
    ap.add_argument("--jev-results", type=Path, help="render saved Jev results (from an earlier --jev run), no network")
    args = ap.parse_args(argv)
    if args.jev and args.jev_results:
        ap.error("--jev runs live and --jev-results re-renders; pick one")
    if args.jev and args.max_usd is None:
        ap.error("--jev is a paid run: pass --max-usd (a full run costs about $0.1)")
    blind = None if args.same_author else load_paraphrases(args.paraphrases)
    results = run(blind)
    data = None
    if args.jev:
        data = run_jev(blind, args.max_usd)
        args.jev_out.parent.mkdir(parents=True, exist_ok=True)
        args.jev_out.write_text(json.dumps(data, indent=1) + "\n", encoding="utf-8")
        print(f"wrote {args.jev_out} (spent ${data['meta']['spent_usd']:.4f})", file=sys.stderr)
    elif args.jev_results:
        data = json.loads(args.jev_results.read_text(encoding="utf-8"))
    print(markdown(results))
    if data is not None:
        check_jev_matches(results, data)
        print("\n" + jev_markdown(results, data))


if __name__ == "__main__":
    main()
