"""BM25 search over one execution agent's own log."""

from __future__ import annotations

import math
from collections import Counter
from collections.abc import Sequence

from .ranker import tokenize

Entry = tuple[str, str, str]  # (tag, timestamp, payload)


def search_entries(entries: Sequence[Entry], query: str, k: int = 5) -> list[tuple[int, Entry, float]]:
    """Top-k (index, entry, score) by BM25 over payloads; zero-score entries dropped."""
    docs = [tokenize(payload) for _, _, payload in entries]
    n = len(docs)
    q = set(tokenize(query))
    if not n or not q:
        return []
    avgdl = sum(len(d) for d in docs) / n or 1.0
    df: Counter[str] = Counter()
    for d in docs:
        df.update(set(d))
    out: list[tuple[int, Entry, float]] = []
    for i, d in enumerate(docs):
        tf = Counter(d)
        dl = len(d) or 1
        s = 0.0
        for t in q:
            f = tf.get(t)
            if f:
                idf = math.log(1 + (n - df[t] + 0.5) / (df[t] + 0.5))
                s += idf * f * 2.5 / (f + 1.5 * (0.25 + 0.75 * dl / avgdl))
        if s > 0:
            out.append((i, entries[i], s))
    out.sort(key=lambda x: (-x[2], -x[0]))
    return out[:k]
