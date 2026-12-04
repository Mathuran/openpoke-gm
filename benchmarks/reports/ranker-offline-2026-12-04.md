# Offline ranker benchmark (4 Dec 2026)

`python -m benchmarks.ranker_bench` ($0, deterministic, no network: re-run with sockets disabled).
Stage 1 only (BM25 + recency). The Jev stage needs live calls and is **not measured here**;
recall@50 is its ceiling, because Jev only re-orders stage 1's top 50.

## Current numbers (revised query set)

Paraphrase set: same-author (written alongside the cards). The blind set
(`benchmarks/fixtures/blind_paraphrases.json`, from `make_blind_paraphrases.py`) has not been
generated yet: it is a paid call (about $0.003 on Haiku 5.5) that needs approval. When the file
exists, the bench uses it automatically and adds a paired same-author vs blind table.

Recall cells are the rate with its 95% Wilson interval; each N has 60 routed queries (30 of them
paraphrases) and 20 NEW queries (10 of them near misses).

| N | ranker | recall@8 | recall@50 (stage-1 ceiling) | recall@8 paraphrase | recall@50 paraphrase | NEW false-match (all / near-miss) | p50 ms | roster tokens old to new |
|---|---|---|---|---|---|---|---|---|
| 50 | bm25 | 1.00 [0.94, 1.00] | 1.00 [0.94, 1.00] | 1.00 [0.89, 1.00] | 1.00 [0.89, 1.00] | 0.50 / 1.00 | 0.3 | 243 to 253 |
| 50 | bm25+aliases | 1.00 [0.94, 1.00] | 1.00 [0.94, 1.00] | 1.00 [0.89, 1.00] | 1.00 [0.89, 1.00] | 0.50 / 1.00 | 0.3 | 243 to 253 |
| 200 | bm25 | 0.90 [0.80, 0.95] | 1.00 [0.94, 1.00] | 0.80 [0.63, 0.90] | 1.00 [0.89, 1.00] | 0.50 / 1.00 | 1.0 | 989 to 253 |
| 200 | bm25+aliases | 0.90 [0.80, 0.95] | 1.00 [0.94, 1.00] | 0.80 [0.63, 0.90] | 1.00 [0.89, 1.00] | 0.50 / 1.00 | 1.2 | 989 to 253 |
| 1000 | bm25 | 0.60 [0.47, 0.71] | 0.97 [0.89, 0.99] | 0.20 [0.10, 0.37] | 0.93 [0.79, 0.98] | 0.50 / 1.00 | 5.2 | 4948 to 253 |
| 1000 | bm25+aliases | 0.58 [0.46, 0.70] | 0.98 [0.91, 1.00] | 0.17 [0.07, 0.34] | 0.97 [0.83, 0.99] | 0.50 / 1.00 | 6.1 | 4948 to 253 |

Paired comparison, bm25 vs bm25+aliases on the same queries (exact McNemar, two-sided;
discordant = queries only one ranker got right):

| N | metric | queries | only bm25 | only bm25+aliases | p | verdict |
|---|---|---|---|---|---|---|
| 50 | all metrics | 60 / 30 / 20 | 0 | 0 | 1.000 | identical |
| 200 | recall@8 | 60 | 1 | 1 | 1.000 | not significant |
| 200 | recall@8 paraphrase | 30 | 1 | 1 | 1.000 | not significant |
| 200 | recall@50, recall@50 paraphrase, NEW false-match | | 0 | 0 | 1.000 | identical |
| 1000 | recall@8 | 60 | 2 | 1 | 1.000 | not significant |
| 1000 | recall@8 paraphrase | 30 | 2 | 1 | 1.000 | not significant |
| 1000 | recall@50 | 60 | 1 | 2 | 1.000 | not significant |
| 1000 | recall@50 paraphrase | 30 | 1 | 2 | 1.000 | not significant |
| 1000 | NEW false-match | 20 | 0 | 0 | 1.000 | identical |

## What this says

- **Aliases make no measurable difference on this set.** No bm25 vs bm25+aliases difference is
  significant at any N. That is by construction now: the same-author paraphrases share no token
  with any card or alias (a test enforces it), so aliases can only help when a user happens to say
  an alias word. Whether real users do is what the blind set will measure.
- **Stage 1 is the bottleneck at scale, not Jev's ceiling.** At N = 1000, recall@50 is 0.97 to 0.98
  but recall@8 is 0.58 to 0.60 (0.17 to 0.20 on paraphrases): the right card is almost always in
  the top 50 that Jev sees, but rarely in the top 8 the talker sees without Jev. The pipeline's
  N = 1000 routing quality therefore rests on Jev, which this bench does not measure.
- **The NEW score threshold does not detect near misses.** Every near-miss NEW request (a known
  contact with an uncovered task, or a known task word with an unknown contact) scores above
  `NEW_SCORE_THRESHOLD`, so a code-only NEW decision would wrongly reuse an agent each time.
  Unrelated NEW requests are still caught (0 of 10).
- **Intervals are wide.** 30 paraphrases give about +-15 points; 60 routed queries about +-10.
  Differences smaller than that are noise here.

## Before (old query set, for comparison)

The previous version of this report (same day) had two built-in wins: every paraphrase query
carried a nickname that was also one of that card's aliases, and every NEW query shared no word
with any card. The same code on the old query set, with recall@50 added:

| N | ranker | recall@8 | recall@50 | recall@8 paraphrase | recall@50 paraphrase | NEW false-match |
|---|---|---|---|---|---|---|
| 50 | bm25 | 0.60 | 1.00 | 0.20 | 1.00 | 0.00 |
| 50 | bm25+aliases | 1.00 | 1.00 | 1.00 | 1.00 | 0.00 |
| 200 | bm25 | 0.52 | 0.62 | 0.03 | 0.23 | 0.00 |
| 200 | bm25+aliases | 1.00 | 1.00 | 1.00 | 1.00 | 0.00 |
| 1000 | bm25 | 0.50 | 0.53 | 0.00 | 0.07 | 0.00 |
| 1000 | bm25+aliases | 1.00 | 1.00 | 1.00 | 1.00 | 0.00 |

There, the N = 1000 aliases win (30 of 30 discordant paraphrases, McNemar p = 1.9e-9) came from
the nickname, not from aliases a user would plausibly say. It should not be cited.

## Changes in the query set

- Paraphrases name the person (as a user would) but use no topic word, alias, city or nickname.
- Aliases are instruction-style synonyms only (no nickname).
- NEW: 10 unrelated requests plus 10 near misses (5 known contact + uncovered task,
  5 known task word + unknown contact).
- The roster's per-card nickname alias was dropped, so the new working set is 253 tokens (was 271).
