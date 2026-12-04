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
from datetime import datetime
from typing import Optional, Sequence

from ..models import jev
from .directory import AgentRecord

STAGE1_K = 50
LIKELY_MATCH_P = 0.8
NEW = "NEW"
_BM25_K1 = 1.5
_BM25_B = 0.75
_RECENCY_WEIGHT = 0.3
_RECENCY_HALF_LIFE_DAYS = 14.0

_TOKEN_RE = re.compile(r"[a-z0-9@._+-]+")
_STOP = frozenset(
    "a an the to of and or for in on at with by from is are be it this that my me i you "
    "please can could would should about re fw fwd".split()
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
            out.extend(p for p in re.split(r"[._+-]", local) + [domain] if p)
    return out


class Ranking(list):
    """List of (record, score) with the Jev probability of NEW, if asked."""

    p_new: Optional[float] = None
    used_jev: bool = False


def _recency(rec: AgentRecord, now: datetime) -> float:
    age_days = max(0.0, (now - rec.last_used_at).total_seconds() / 86400)
    return math.exp(-math.log(2) * age_days / _RECENCY_HALF_LIFE_DAYS)


def bm25_scores(records: Sequence[AgentRecord], query: str) -> list[float]:
    docs = [tokenize(r.card_text()) for r in records]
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
    """Top-k agents for ``query``. Scores are Jev probabilities when stage 2 ran."""
    first = stage1(records, query, now)
    if not first or not use_jev or not jev.available():
        out = Ranking(first[:k])
        return out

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
    return out


def _name_overlap(a: str, b: str) -> float:
    ta, tb = set(tokenize(a)), set(tokenize(b))
    if not ta or not tb:
        return 0.0
    return len(ta & tb) / len(ta | tb)


def _lexical_candidate(
    records: Sequence[AgentRecord], name: str, instructions: str
) -> tuple[Optional[AgentRecord], float]:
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


def find_similar_code(records: Sequence[AgentRecord], name: str, instructions: str) -> Optional[AgentRecord]:
    """Code-only guard (sync): names must overlap strongly."""
    best, overlap = _lexical_candidate(records, name, instructions)
    return best if best is not None and overlap >= 0.6 else None


async def find_similar(
    records: Sequence[AgentRecord],
    name: str,
    instructions: str,
    use_jev: bool = True,
) -> Optional[AgentRecord]:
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
