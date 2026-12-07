"""Two-stage agent ranking.

Stage 1 (code, free): BM25 over every card field plus a recency bonus; keeps the
top 50. Stage 2 (Jev, optional): one ``choice`` over those candidates plus
``NEW``; re-orders by probability. Any Jev failure keeps stage 1's order.
"""

from __future__ import annotations

import asyncio
import math
import re
from collections import Counter
from collections.abc import Sequence
from datetime import datetime
from functools import lru_cache

from ..models import jev
from .directory import AgentRecord

STAGE1_K = 50
NEW = "NEW"

# "Likely match" is decided by the gap between Jev's top probabilities, not a
# fixed bar. With ~51 options Jev spreads mass across near-duplicate cards (two
# agents about the same person, say 0.41 / 0.37), so p >= 0.8 almost never fires
# exactly when the interaction agent most needs the hint.
#   LIKELY_MARGIN 0.15: options within 0.15 of the leader are ones Jev can't
#     really tell apart (near-duplicates split mass roughly evenly), so all of
#     them are marked and the interaction agent decides from the text; a lead of 0.15+ (e.g.
#     0.45 vs 0.28) is a real preference, so only the leader is marked.
#   LIKELY_FLOOR 0.2: ten times uniform over 51 options; below it every option is
#     noise and nothing is marked.
#   LIKELY_MAX 3: four or more options inside the margin is no signal at all.
#   LIKELY_NEW_FLOOR 0.4: a wrong "make a new agent" hint creates the duplicate
#     agents this design exists to prevent, so NEW must also be a plurality-ish
#     answer, not just lead a flat field.
LIKELY_MARGIN = 0.15
LIKELY_FLOOR = 0.2
LIKELY_MAX = 3
LIKELY_NEW_FLOOR = 0.4
# Skip Jev when BM25 already decided (stage1 scores, which include <= 0.3 recency).
#   JEV_SKIP_RATIO 2.0: BM25 adds up per matched query term, so a leader at twice
#     the runner-up matched about twice the evidence (typically the person, address
#     or subject the runner-up lacks); closer than that is the near-duplicate case
#     Jev exists for.
#   JEV_SKIP_MIN_SCORE 4.0: in a ~50-agent directory one distinctive term is worth
#     about 3.5 (idf = ln(1 + 49.5/1.5)), so 4.0 means more than a one-word
#     coincidence. A weaker leader may be a new task, and only Jev can say NEW.
JEV_SKIP_RATIO = 2.0
JEV_SKIP_MIN_SCORE = 4.0

# Counters for the benchmark: how often ranking ran, asked Jev, or skipped it.
stats: dict[str, int] = {"rank_calls": 0, "jev_asked": 0, "jev_skipped_decisive": 0}

_BM25_K1 = 1.5
_BM25_B = 0.75
_RECENCY_WEIGHT = 0.3
_RECENCY_HALF_LIFE_DAYS = 14.0

_TOKEN_RE = re.compile(r"[a-z0-9@._+-]+")
_STOP = frozenset(
    [
        "a",
        "an",
        "the",
        "to",
        "of",
        "and",
        "or",
        "for",
        "in",
        "on",
        "at",
        "with",
        "by",
        "from",
        "is",
        "are",
        "be",
        "it",
        "this",
        "that",
        "my",
        "me",
        "i",
        "you",
        "please",
        "can",
        "could",
        "would",
        "should",
        "about",
        "re",
        "fw",
        "fwd",
    ]
)


def tokenize(text: str) -> list[str]:
    out: list[str] = []
    for tok in _TOKEN_RE.findall((text or "").lower()):
        tok = tok.strip("._-")
        if not tok or tok in _STOP:
            continue
        out.append(tok)
        if "@" in tok:  # also index the parts of an address
            local, _, domain = tok.partition("@")
            out.extend(p for p in [*re.split(r"[._+-]", local), domain] if p)
    return out


class Ranking(list):
    """List of (record, score) with the Jev probability of NEW, if asked.

    ``likely`` / ``likely_new`` are the gap-based hints (see ``likely_matches``)
    when Jev ran, or the BM25 leader when Jev was skipped as unnecessary.
    """

    p_new: float | None = None
    used_jev: bool = False
    likely: list[str] = []
    likely_new: bool = False
    skipped_jev: bool = False


def bm25_decisive(first: Sequence[tuple[AgentRecord, float]]) -> bool:
    """Stage 1's leader is strong and well clear of the runner-up."""
    if not first:
        return False
    top = first[0][1]
    second = first[1][1] if len(first) > 1 else 0.0
    return top >= JEV_SKIP_MIN_SCORE and top >= JEV_SKIP_RATIO * second


def likely_matches(probs: dict[str, float]) -> tuple[list[str], bool]:
    """(agent names to mark likely, whether NEW is the likely answer).

    The leader and everything within ``LIKELY_MARGIN`` of it (and above
    ``LIKELY_FLOOR``) form the likely cluster; more than ``LIKELY_MAX`` close
    options, or a weak leader, marks nothing. NEW is reported only when it leads
    alone by the margin; when NEW is in a close cluster its agent rivals are
    marked instead, so the interaction agent checks them before creating a new agent.
    """
    ordered = sorted(probs.items(), key=lambda kv: kv[1], reverse=True)
    if not ordered or ordered[0][1] < LIKELY_FLOOR:
        return [], False
    p1 = ordered[0][1]
    cluster = [name for name, p in ordered if p >= LIKELY_FLOOR and p1 - p < LIKELY_MARGIN]
    if len(cluster) > LIKELY_MAX:
        return [], False
    if cluster == [NEW]:
        return [], p1 >= LIKELY_NEW_FLOOR
    return [n for n in cluster if n != NEW], False


def _recency(rec: AgentRecord, now: datetime) -> float:
    age_days = max(0.0, (now - rec.last_used_at).total_seconds() / 86400)
    return math.exp(-math.log(2) * age_days / _RECENCY_HALF_LIFE_DAYS)


@lru_cache(maxsize=4096)
def _doc_tokens(card_text: str) -> tuple[str, ...]:
    """Tokens of one card. Keyed by the card text itself, so a changed card is
    simply a new key: the cache never serves stale tokens and needs no explicit
    invalidation. (Document frequencies and avgdl are cheap and recomputed per query.)"""
    return tuple(tokenize(card_text))


def bm25_scores(records: Sequence[AgentRecord], query: str) -> list[float]:
    docs = [_doc_tokens(r.card_text()) for r in records]
    n = len(docs)
    if n == 0:
        return []
    avgdl = sum(len(d) for d in docs) / n or 1.0
    df: Counter[str] = Counter()
    for d in docs:
        df.update(set(d))
    q_terms = set(tokenize(query))
    scores: list[float] = []
    for d in docs:
        tf = Counter(d)
        dl = len(d) or 1
        s = 0.0
        for t in q_terms:
            f = tf.get(t)
            if not f:
                continue
            idf = math.log(1 + (n - df[t] + 0.5) / (df[t] + 0.5))
            s += idf * f * (_BM25_K1 + 1) / (f + _BM25_K1 * (1 - _BM25_B + _BM25_B * dl / avgdl))
        scores.append(s)
    return scores


def stage1(records: Sequence[AgentRecord], query: str, now: datetime, k: int = STAGE1_K) -> Ranking:
    scores = bm25_scores(records, query)
    scored = [(r, s + _RECENCY_WEIGHT * _recency(r, now)) for r, s in zip(records, scores)]
    scored.sort(key=lambda x: x[1], reverse=True)
    return Ranking(scored[:k])


async def rank_agents(
    records: Sequence[AgentRecord],
    query: str,
    now: datetime,
    k: int = 8,
    use_jev: bool = True,
) -> Ranking:
    """Top-k agents for ``query``. Scores are Jev probabilities when stage 2 ran.

    Jev is skipped when stage 1 is decisive (``bm25_decisive``); the leader is
    then the likely match and ``skipped_jev`` is set.
    """
    stats["rank_calls"] += 1
    first = stage1(records, query, now)
    if not first or not use_jev or not jev.available():
        return Ranking(first[:k])
    if bm25_decisive(first):
        stats["jev_skipped_decisive"] += 1
        out = Ranking(first[:k])
        out.skipped_jev = True
        out.likely = [first[0][0].name]
        return out
    stats["jev_asked"] += 1

    options = {rec.name: rec.one_line() or rec.name for rec, _ in first}
    options[NEW] = "None of these agents; this needs a new agent"
    try:
        probs = await asyncio.wait_for(
            jev.choose(
                state=query,
                instructions="Which existing agent should handle this request? Pick NEW if none is clearly the same task.",
                options=options,
            ),
            timeout=jev.TIMEOUT_SECONDS,
        )
    except Exception:
        probs = None
    if not probs:
        return Ranking(first[:k])

    order = {rec.name: i for i, (rec, _) in enumerate(first)}
    rescored = [(rec, float(probs.get(rec.name, 0.0))) for rec, _ in first]
    rescored.sort(key=lambda x: (-x[1], order[x[0].name]))
    out = Ranking(rescored[:k])
    out.p_new = float(probs.get(NEW, 0.0))
    out.used_jev = True
    full = {rec.name: p for rec, p in rescored}
    full[NEW] = out.p_new
    out.likely, out.likely_new = likely_matches(full)
    return out


def _name_overlap(a: str, b: str) -> float:
    ta, tb = set(tokenize(a)), set(tokenize(b))
    if not ta or not tb:
        return 0.0
    return len(ta & tb) / len(ta | tb)


def _lexical_candidate(
    records: Sequence[AgentRecord], name: str, instructions: str
) -> tuple[AgentRecord | None, float]:
    candidates = [r for r in records if r.name != name]
    if not candidates:
        return None, 0.0
    scores = bm25_scores(candidates, f"{name} {name} {instructions}")
    best_i = max(range(len(candidates)), key=lambda i: scores[i])
    best = candidates[best_i]
    overlap = _name_overlap(name, best.name)
    if scores[best_i] <= 0 and overlap == 0:
        return None, 0.0
    return best, overlap


def find_similar_code(records: Sequence[AgentRecord], name: str, instructions: str) -> AgentRecord | None:
    """Code-only guard (sync): names must overlap strongly."""
    best, overlap = _lexical_candidate(records, name, instructions)
    return best if best is not None and overlap >= 0.6 else None


async def find_similar(
    records: Sequence[AgentRecord],
    name: str,
    instructions: str,
    use_jev: bool = True,
) -> AgentRecord | None:
    """An existing agent that looks like the same task as a proposed new one.

    BM25 picks the closest card; Jev yes/no confirms. Without Jev, falls back to
    ``find_similar_code``.
    """
    best, overlap = _lexical_candidate(records, name, instructions)
    if best is None:
        return None
    if use_jev and jev.available():
        try:
            p = await asyncio.wait_for(
                jev.yes_no(
                    state=f"Proposed new agent: {name}\nInstructions: {instructions}\n\n"
                    f"Existing agent: {best.name}\nCard: {best.one_line() or best.description}",
                    instructions="Is the proposed agent the same ongoing task as the existing agent?",
                    yes_when="Same task, person or thread; the existing agent should handle it",
                    no_when="A different task that deserves its own agent",
                ),
                timeout=jev.TIMEOUT_SECONDS,
            )
        except Exception:
            p = None
        if p is not None:
            return best if p >= 0.5 else None
    return best if overlap >= 0.6 else None
