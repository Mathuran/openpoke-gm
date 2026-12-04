# Ranker benchmark (4 Dec 2026): stage 1 offline, Jev stage live

Two commands, both in `benchmarks/ranker_bench.py`:

```
python -m benchmarks.ranker_bench                      # $0, deterministic, no network: bm25 and bm25+aliases
python -m benchmarks.ranker_bench --jev --max-usd 0.5  # live: the real two-stage rank_agents, also saves the raw results
python -m benchmarks.ranker_bench --jev-results benchmarks/reports/data/ranker-jev-2026-12-04.json   # re-render the tables below, $0
```

Spend for everything in this report: **$0.0549** (blind-paraphrase fixture $0.0031 on Haiku 5.5, 79 calls; Jev run $0.0518 as
reported by OpenRouter's `usage.cost`, 644 HTTP calls, about $0.00008 each). Jev is `typesafe/jev-1.14` through OpenRouter's
Decisions API, 1.5 s timeout, one pass per query (80 queries at each of N = 50, 200, 1000). Raw per-query results:
`benchmarks/reports/data/ranker-jev-2026-12-04.json`.

## What the Jev row says

Read these with the caveats at the bottom: synthetic, templated rosters and queries; about 80 queries per N, so intervals are
roughly +-10 points; one pass.

- **Jev is what makes the hard paraphrases findable at scale.** On the same-author paraphrases (no word shared with any card) at
  N = 1000, recall@8 goes from 0.17 [0.07, 0.34] (bm25+aliases) to 0.97 [0.83, 0.99] (24 queries only Jev got, none only BM25;
  McNemar p = 1.2e-7). At N = 200 it goes from 0.80 to 1.00 (6 to 0, p = 0.031). Stage 1's recall@50 (0.97 to 1.00) was the ceiling and
  Jev reaches it. On the blind paraphrases the picture is different (next point).
- **The blind paraphrases turned out to be easy, not hard.** Another model wrote them from the task's intent plus the person and city, so
  they usually repeat the topic word, the person and the city, and BM25 alone already scores 0.93 to 1.00 on them. With Jev: 1.00 at every N.
  The gain on this set is not significant (N = 1000: 2 queries to 0, p = 0.5). So "blind" here is not a stress test of paraphrase; the
  same-author set is the harder one, and the two together bracket real wording.
- **Near-miss NEW requests.** A score threshold on BM25 mistakes all 10 near misses for an existing agent at every N; Jev answers NEW on all
  10 (10 to 0, p = 0.002) and on all 10 unrelated ones. Caveat: the comparator is a threshold rule, not the talker reading cards. The talker
  has to decide NEW either way; the live N = 200 check in the README measures the whole system.
- **top-1** improves too (N = 200: 0.87 to 0.97, p = 0.031; N = 1000: 0.82 to 0.93, p = 0.039), but cannot reach 1.00 here: several queries
  are ambiguous by construction (see the line under the Jev heading).
- **Latency and reliability.** Jev calls took p50 345 to 414 ms and p95 about 500 ms (successful calls; one slow outlier at N = 50 pushed one
  p95 to 1018 ms). 4 of 644 calls (0.6%) hit the 1.5 s timeout, no HTTP errors; those rank calls fell back to stage 1's order and still
  counted in the numbers above, so the tables include the failures.
- **R8 (skip Jev when BM25 is decisive) almost never fires on this roster.** It skipped 15 of 80 rank calls at N = 50 (no change in any metric
  versus asking Jev every time) and **0 of 80 at N = 200 and at N = 1000**. The synthetic cards are near-twins (same topic or same person
  or same city), so BM25's leader is never twice the runner-up. On this roster R8 saves nothing where it would matter; whether a more
  distinctive real roster skips more is untested.
- **What the talker is told.** With Jev, 0 of 20 NEW queries got a wrong `likely_match` and 20 of 20 got `likely_new_agent`. The risk on
  the other side, a routed query wrongly told "a new agent is likely" (would spawn a duplicate): 0 to 1 of 60 at N = 50 and 200, 3 of 60 at N = 1000.

## Stage 1 offline, blind paraphrases (the default now that the fixture exists)

Paraphrase set: blind, 79 paraphrases written by `anthropic/claude-haiku-5.5` from each task's intent only, never the card text (`blind_paraphrases.json`).

Recall cells are the rate with its 95% Wilson interval; each N has 60 routed queries (30 of them paraphrases) and 20 NEW queries (10 of them near misses).

| N | ranker | recall@8 | recall@50 (stage-1 ceiling) | recall@8 paraphrase | recall@50 paraphrase | NEW false-match (all / near-miss) | p50 ms | roster tokens old to new |
|---|---|---|---|---|---|---|---|---|
| 50 | bm25 | 1.00 [0.94, 1.00] | 1.00 [0.94, 1.00] | 1.00 [0.89, 1.00] | 1.00 [0.89, 1.00] | 0.50 / 1.00 | 0.3 | 243 to 253 |
| 50 | bm25+aliases | 1.00 [0.94, 1.00] | 1.00 [0.94, 1.00] | 1.00 [0.89, 1.00] | 1.00 [0.89, 1.00] | 0.50 / 1.00 | 0.3 | 243 to 253 |
| 200 | bm25 | 0.98 [0.91, 1.00] | 1.00 [0.94, 1.00] | 0.97 [0.83, 0.99] | 1.00 [0.89, 1.00] | 0.50 / 1.00 | 1.6 | 989 to 253 |
| 200 | bm25+aliases | 1.00 [0.94, 1.00] | 1.00 [0.94, 1.00] | 1.00 [0.89, 1.00] | 1.00 [0.89, 1.00] | 0.50 / 1.00 | 1.9 | 989 to 253 |
| 1000 | bm25 | 0.97 [0.89, 0.99] | 1.00 [0.94, 1.00] | 0.93 [0.79, 0.98] | 1.00 [0.89, 1.00] | 0.50 / 1.00 | 6.5 | 4948 to 253 |
| 1000 | bm25+aliases | 0.97 [0.89, 0.99] | 1.00 [0.94, 1.00] | 0.93 [0.79, 0.98] | 1.00 [0.89, 1.00] | 0.50 / 1.00 | 9.1 | 4948 to 253 |

Paired comparison, bm25 vs bm25+aliases on the same queries (exact McNemar, two-sided; discordant = queries only one ranker got right):

| N | metric | queries | only bm25 | only bm25+aliases | p | verdict |
|---|---|---|---|---|---|---|
| 50 | recall@8 | 60 | 0 | 0 | 1.000 | identical |
| 50 | recall@8 paraphrase | 30 | 0 | 0 | 1.000 | identical |
| 50 | recall@50 | 60 | 0 | 0 | 1.000 | identical |
| 50 | recall@50 paraphrase | 30 | 0 | 0 | 1.000 | identical |
| 50 | NEW false-match | 20 | 0 | 0 | 1.000 | identical |
| 200 | recall@8 | 60 | 0 | 1 | 1.000 | not significant (p >= 0.05) |
| 200 | recall@8 paraphrase | 30 | 0 | 1 | 1.000 | not significant (p >= 0.05) |
| 200 | recall@50 | 60 | 0 | 0 | 1.000 | identical |
| 200 | recall@50 paraphrase | 30 | 0 | 0 | 1.000 | identical |
| 200 | NEW false-match | 20 | 0 | 0 | 1.000 | identical |
| 1000 | recall@8 | 60 | 1 | 1 | 1.000 | not significant (p >= 0.05) |
| 1000 | recall@8 paraphrase | 30 | 1 | 1 | 1.000 | not significant (p >= 0.05) |
| 1000 | recall@50 | 60 | 0 | 0 | 1.000 | identical |
| 1000 | recall@50 paraphrase | 30 | 0 | 0 | 1.000 | identical |
| 1000 | NEW false-match | 20 | 0 | 0 | 1.000 | identical |

Same-author vs blind paraphrases on the same tasks (exact McNemar; a positive gap means the same-author set inflated recall):

| N | ranker | metric | same-author | blind | only same-author | only blind | p | verdict |
|---|---|---|---|---|---|---|---|---|
| 50 | bm25 | recall@8 paraphrase | 1.00 [0.89, 1.00] | 1.00 [0.89, 1.00] | 0 | 0 | 1.000 | identical |
| 50 | bm25 | recall@50 paraphrase | 1.00 [0.89, 1.00] | 1.00 [0.89, 1.00] | 0 | 0 | 1.000 | identical |
| 50 | bm25+aliases | recall@8 paraphrase | 1.00 [0.89, 1.00] | 1.00 [0.89, 1.00] | 0 | 0 | 1.000 | identical |
| 50 | bm25+aliases | recall@50 paraphrase | 1.00 [0.89, 1.00] | 1.00 [0.89, 1.00] | 0 | 0 | 1.000 | identical |
| 200 | bm25 | recall@8 paraphrase | 0.80 [0.63, 0.90] | 0.97 [0.83, 0.99] | 0 | 5 | 0.062 | not significant (p >= 0.05) |
| 200 | bm25 | recall@50 paraphrase | 1.00 [0.89, 1.00] | 1.00 [0.89, 1.00] | 0 | 0 | 1.000 | identical |
| 200 | bm25+aliases | recall@8 paraphrase | 0.80 [0.63, 0.90] | 1.00 [0.89, 1.00] | 0 | 6 | 0.031 | significant |
| 200 | bm25+aliases | recall@50 paraphrase | 1.00 [0.89, 1.00] | 1.00 [0.89, 1.00] | 0 | 0 | 1.000 | identical |
| 1000 | bm25 | recall@8 paraphrase | 0.20 [0.10, 0.37] | 0.93 [0.79, 0.98] | 0 | 22 | 0.000 | significant |
| 1000 | bm25 | recall@50 paraphrase | 0.93 [0.79, 0.98] | 1.00 [0.89, 1.00] | 0 | 2 | 0.500 | not significant (p >= 0.05) |
| 1000 | bm25+aliases | recall@8 paraphrase | 0.17 [0.07, 0.34] | 0.93 [0.79, 0.98] | 0 | 23 | 0.000 | significant |
| 1000 | bm25+aliases | recall@50 paraphrase | 0.97 [0.83, 0.99] | 1.00 [0.89, 1.00] | 0 | 1 | 1.000 | not significant (p >= 0.05) |

## Jev stage (`typesafe/jev-1.14`, live, 2026-12-04T22:22:15+00:00)

Real `rank_agents`, sequential, 1.5 s timeout, k=8. Two variants: **bm25+aliases+Jev** (the shipped pipeline: R8 skips Jev when BM25's leader is >= 2.0x the runner-up and scores >= 4.0) and **bm25+aliases+Jev, no R8 skip** (Jev answers every query; the ablation). Real spend $0.0518 over 644 HTTP calls (cap $0.50). Paraphrase set: blind, 79 paraphrases written by `anthropic/claude-haiku-5.5` from each task's intent only, never the card text (`blind_paraphrases.json`).

NEW false-match = the pipeline's pick is an existing agent. With Jev that means the top agent's probability beats NEW's; when R8 skipped Jev it always counts as a false match (the leader is the pick); if Jev failed it falls back to the same score threshold as the bm25 rows. `top-1` is the right agent ranked first.
Ambiguous routed queries (several cards share the target's topic and person and the text names no city, so the right agent cannot be told from its look-alikes; top-1 cannot reach 1.00, and recall@8 there means "among the look-alikes"): N=50: 1 of 60 (4 with the same-author paraphrases); N=200: 2 of 60 (21 with the same-author paraphrases); N=1000: 3 of 60 (30 with the same-author paraphrases).

| N | ranker | recall@8 | recall@8 paraphrase | top-1 | NEW false-match unrelated | NEW false-match near-miss | Jev call p50 / p95 ms |
|---|---|---|---|---|---|---|---|
| 50 | bm25+aliases | 1.00 [0.94, 1.00] | 1.00 [0.89, 1.00] | 0.92 [0.82, 0.96] | 0.00 [0.00, 0.28] | 1.00 [0.72, 1.00] |  |
| 50 | bm25+aliases+Jev | 1.00 [0.94, 1.00] | 1.00 [0.89, 1.00] | 0.98 [0.91, 1.00] | 0.00 [0.00, 0.28] | 0.00 [0.00, 0.28] | 414 / 514 |
| 50 | bm25+aliases+Jev, no R8 skip | 1.00 [0.94, 1.00] | 1.00 [0.89, 1.00] | 0.98 [0.91, 1.00] | 0.00 [0.00, 0.28] | 0.00 [0.00, 0.28] | 382 / 1018 |
| 200 | bm25+aliases | 1.00 [0.94, 1.00] | 1.00 [0.89, 1.00] | 0.87 [0.76, 0.93] | 0.00 [0.00, 0.28] | 1.00 [0.72, 1.00] |  |
| 200 | bm25+aliases+Jev | 1.00 [0.94, 1.00] | 1.00 [0.89, 1.00] | 0.97 [0.89, 0.99] | 0.00 [0.00, 0.28] | 0.00 [0.00, 0.28] | 345 / 508 |
| 200 | bm25+aliases+Jev, no R8 skip | 1.00 [0.94, 1.00] | 1.00 [0.89, 1.00] | 0.98 [0.91, 1.00] | 0.00 [0.00, 0.28] | 0.00 [0.00, 0.28] | 378 / 495 |
| 1000 | bm25+aliases | 0.97 [0.89, 0.99] | 0.93 [0.79, 0.98] | 0.82 [0.70, 0.89] | 0.00 [0.00, 0.28] | 1.00 [0.72, 1.00] |  |
| 1000 | bm25+aliases+Jev | 1.00 [0.94, 1.00] | 1.00 [0.89, 1.00] | 0.93 [0.84, 0.97] | 0.00 [0.00, 0.28] | 0.00 [0.00, 0.28] | 384 / 527 |
| 1000 | bm25+aliases+Jev, no R8 skip | 1.00 [0.94, 1.00] | 1.00 [0.89, 1.00] | 0.93 [0.84, 0.97] | 0.00 [0.00, 0.28] | 0.00 [0.00, 0.28] | 373 / 490 |

Paired comparison against bm25+aliases on the same queries (exact McNemar, two-sided; for NEW, "right" = not matched to an existing agent):

| N | Jev variant | metric | queries | only bm25+aliases right | only Jev right | p | verdict |
|---|---|---|---|---|---|---|---|
| 50 | bm25+aliases+Jev | recall@8 | 60 | 0 | 0 | 1.000 | identical |
| 50 | bm25+aliases+Jev | recall@8 paraphrase | 30 | 0 | 0 | 1.000 | identical |
| 50 | bm25+aliases+Jev | top-1 | 60 | 0 | 4 | 0.125 | not significant (p >= 0.05) |
| 50 | bm25+aliases+Jev | NEW correct (all 20) | 20 | 0 | 10 | 0.002 | significant |
| 50 | bm25+aliases+Jev | NEW correct near-miss | 10 | 0 | 10 | 0.002 | significant |
| 50 | bm25+aliases+Jev, no R8 skip | recall@8 | 60 | 0 | 0 | 1.000 | identical |
| 50 | bm25+aliases+Jev, no R8 skip | recall@8 paraphrase | 30 | 0 | 0 | 1.000 | identical |
| 50 | bm25+aliases+Jev, no R8 skip | top-1 | 60 | 0 | 4 | 0.125 | not significant (p >= 0.05) |
| 50 | bm25+aliases+Jev, no R8 skip | NEW correct (all 20) | 20 | 0 | 10 | 0.002 | significant |
| 50 | bm25+aliases+Jev, no R8 skip | NEW correct near-miss | 10 | 0 | 10 | 0.002 | significant |
| 200 | bm25+aliases+Jev | recall@8 | 60 | 0 | 0 | 1.000 | identical |
| 200 | bm25+aliases+Jev | recall@8 paraphrase | 30 | 0 | 0 | 1.000 | identical |
| 200 | bm25+aliases+Jev | top-1 | 60 | 0 | 6 | 0.031 | significant |
| 200 | bm25+aliases+Jev | NEW correct (all 20) | 20 | 0 | 10 | 0.002 | significant |
| 200 | bm25+aliases+Jev | NEW correct near-miss | 10 | 0 | 10 | 0.002 | significant |
| 200 | bm25+aliases+Jev, no R8 skip | recall@8 | 60 | 0 | 0 | 1.000 | identical |
| 200 | bm25+aliases+Jev, no R8 skip | recall@8 paraphrase | 30 | 0 | 0 | 1.000 | identical |
| 200 | bm25+aliases+Jev, no R8 skip | top-1 | 60 | 0 | 7 | 0.016 | significant |
| 200 | bm25+aliases+Jev, no R8 skip | NEW correct (all 20) | 20 | 0 | 10 | 0.002 | significant |
| 200 | bm25+aliases+Jev, no R8 skip | NEW correct near-miss | 10 | 0 | 10 | 0.002 | significant |
| 1000 | bm25+aliases+Jev | recall@8 | 60 | 0 | 2 | 0.500 | not significant (p >= 0.05) |
| 1000 | bm25+aliases+Jev | recall@8 paraphrase | 30 | 0 | 2 | 0.500 | not significant (p >= 0.05) |
| 1000 | bm25+aliases+Jev | top-1 | 60 | 1 | 8 | 0.039 | significant |
| 1000 | bm25+aliases+Jev | NEW correct (all 20) | 20 | 0 | 10 | 0.002 | significant |
| 1000 | bm25+aliases+Jev | NEW correct near-miss | 10 | 0 | 10 | 0.002 | significant |
| 1000 | bm25+aliases+Jev, no R8 skip | recall@8 | 60 | 0 | 2 | 0.500 | not significant (p >= 0.05) |
| 1000 | bm25+aliases+Jev, no R8 skip | recall@8 paraphrase | 30 | 0 | 2 | 0.500 | not significant (p >= 0.05) |
| 1000 | bm25+aliases+Jev, no R8 skip | top-1 | 60 | 1 | 8 | 0.039 | significant |
| 1000 | bm25+aliases+Jev, no R8 skip | NEW correct (all 20) | 20 | 0 | 10 | 0.002 | significant |
| 1000 | bm25+aliases+Jev, no R8 skip | NEW correct near-miss | 10 | 0 | 10 | 0.002 | significant |

Reliability and the R8 skip (`ranker.stats` deltas):

| N | ranker | Jev HTTP calls | failed calls | rank calls that fell back to stage 1 | R8 skipped Jev | of the 20 NEW queries, skipped | Jev $ |
|---|---|---|---|---|---|---|---|
| 50 | bm25+aliases+Jev | 65 | 0 (0 timeouts) | 0 of 65 | 15 of 80 (19%) | 0 of 20 | 0.0053 |
| 50 | bm25+aliases+Jev, no R8 skip | 80 | 1 (1 timeouts) | 1 of 80 | 0 of 80 (0%) | 0 of 20 | 0.0064 |
| 200 | bm25+aliases+Jev | 80 | 2 (2 timeouts) | 2 of 80 | 0 of 80 (0%) | 0 of 20 | 0.0063 |
| 200 | bm25+aliases+Jev, no R8 skip | 80 | 1 (1 timeouts) | 1 of 80 | 0 of 80 (0%) | 0 of 20 | 0.0064 |
| 1000 | bm25+aliases+Jev | 80 | 0 (0 timeouts) | 0 of 80 | 0 of 80 (0%) | 0 of 20 | 0.0065 |
| 1000 | bm25+aliases+Jev, no R8 skip | 80 | 0 (0 timeouts) | 0 of 80 | 0 of 80 (0%) | 0 of 20 | 0.0065 |

What the talker is told (the `likely_match` hints):

| N | ranker | routed queries with a hint | hint contains the right agent | routed queries wrongly told `likely_new_agent` (would spawn a duplicate) | NEW queries given a wrong `likely_match` | NEW queries given `likely_new_agent` |
|---|---|---|---|---|---|---|
| 50 | bm25+aliases+Jev | 59 of 60 | 59 of 59 | 1 of 60 | 0 of 20 | 20 of 20 |
| 50 | bm25+aliases+Jev, no R8 skip | 58 of 60 | 58 of 58 | 1 of 60 | 0 of 20 | 20 of 20 |
| 200 | bm25+aliases+Jev | 58 of 60 | 57 of 58 | 0 of 60 | 0 of 20 | 20 of 20 |
| 200 | bm25+aliases+Jev, no R8 skip | 59 of 60 | 58 of 59 | 0 of 60 | 0 of 20 | 20 of 20 |
| 1000 | bm25+aliases+Jev | 57 of 60 | 56 of 57 | 3 of 60 | 0 of 20 | 20 of 20 |
| 1000 | bm25+aliases+Jev, no R8 skip | 57 of 60 | 56 of 57 | 3 of 60 | 0 of 20 | 20 of 20 |

Paraphrase recall@8 on both paraphrase sets (30 tasks each, same tasks). Same-author paraphrases share no word with any card (the hard set); blind ones were written by another model from the task's intent plus the person and city, so they often repeat the topic word, person and city. McNemar pairs Jev against bm25+aliases on the same set:

| N | paraphrase set | bm25+aliases | Jev variant | with Jev | only bm25+aliases right | only Jev right | p | verdict |
|---|---|---|---|---|---|---|---|---|
| 50 | same-author | 1.00 [0.89, 1.00] | bm25+aliases+Jev | 1.00 [0.89, 1.00] | 0 | 0 | 1 | identical |
| 50 | same-author | 1.00 [0.89, 1.00] | bm25+aliases+Jev, no R8 skip | 1.00 [0.89, 1.00] | 0 | 0 | 1 | identical |
| 50 | blind | 1.00 [0.89, 1.00] | bm25+aliases+Jev | 1.00 [0.89, 1.00] | 0 | 0 | 1 | identical |
| 50 | blind | 1.00 [0.89, 1.00] | bm25+aliases+Jev, no R8 skip | 1.00 [0.89, 1.00] | 0 | 0 | 1 | identical |
| 200 | same-author | 0.80 [0.63, 0.90] | bm25+aliases+Jev | 1.00 [0.89, 1.00] | 0 | 6 | 0.0312 | significant |
| 200 | same-author | 0.80 [0.63, 0.90] | bm25+aliases+Jev, no R8 skip | 1.00 [0.89, 1.00] | 0 | 6 | 0.0312 | significant |
| 200 | blind | 1.00 [0.89, 1.00] | bm25+aliases+Jev | 1.00 [0.89, 1.00] | 0 | 0 | 1 | identical |
| 200 | blind | 1.00 [0.89, 1.00] | bm25+aliases+Jev, no R8 skip | 1.00 [0.89, 1.00] | 0 | 0 | 1 | identical |
| 1000 | same-author | 0.17 [0.07, 0.34] | bm25+aliases+Jev | 0.97 [0.83, 0.99] | 0 | 24 | 1.19e-07 | significant |
| 1000 | same-author | 0.17 [0.07, 0.34] | bm25+aliases+Jev, no R8 skip | 0.97 [0.83, 0.99] | 0 | 24 | 1.19e-07 | significant |
| 1000 | blind | 0.93 [0.79, 0.98] | bm25+aliases+Jev | 1.00 [0.89, 1.00] | 0 | 2 | 0.5 | not significant (p >= 0.05) |
| 1000 | blind | 0.93 [0.79, 0.98] | bm25+aliases+Jev, no R8 skip | 1.00 [0.89, 1.00] | 0 | 2 | 0.5 | not significant (p >= 0.05) |

## Stage 1 offline, same-author paraphrases (`--same-author`; the numbers this report showed before the fixture existed)

| N | ranker | recall@8 | recall@50 (stage-1 ceiling) | recall@8 paraphrase | recall@50 paraphrase | NEW false-match (all / near-miss) | p50 ms | roster tokens old to new |
|---|---|---|---|---|---|---|---|---|
| 50 | bm25 | 1.00 [0.94, 1.00] | 1.00 [0.94, 1.00] | 1.00 [0.89, 1.00] | 1.00 [0.89, 1.00] | 0.50 / 1.00 | 0.4 | 243 to 253 |
| 50 | bm25+aliases | 1.00 [0.94, 1.00] | 1.00 [0.94, 1.00] | 1.00 [0.89, 1.00] | 1.00 [0.89, 1.00] | 0.50 / 1.00 | 0.4 | 243 to 253 |
| 200 | bm25 | 0.90 [0.80, 0.95] | 1.00 [0.94, 1.00] | 0.80 [0.63, 0.90] | 1.00 [0.89, 1.00] | 0.50 / 1.00 | 1.5 | 989 to 253 |
| 200 | bm25+aliases | 0.90 [0.80, 0.95] | 1.00 [0.94, 1.00] | 0.80 [0.63, 0.90] | 1.00 [0.89, 1.00] | 0.50 / 1.00 | 1.7 | 989 to 253 |
| 1000 | bm25 | 0.60 [0.47, 0.71] | 0.97 [0.89, 0.99] | 0.20 [0.10, 0.37] | 0.93 [0.79, 0.98] | 0.50 / 1.00 | 7.9 | 4948 to 253 |
| 1000 | bm25+aliases | 0.58 [0.46, 0.70] | 0.98 [0.91, 1.00] | 0.17 [0.07, 0.34] | 0.97 [0.83, 0.99] | 0.50 / 1.00 | 8.8 | 4948 to 253 |

## Caveats

- Rosters and queries are templated (10 topics x 20 people x 8 cities); real wording and real cards are messier. Jev saw one-line cards
  with aliases, exactly as the live system renders them.
- One pass per query. Jev may not be deterministic; no repeat was run, so the intervals cover query sampling, not run-to-run noise.
- The two paraphrase sets disagree about how hard paraphrase is (see above); neither is real user text.
- A query is **ambiguous** when several cards share its topic and person and the text names no city. At N = 1000, 30 of 60 same-author queries
  are. For those, recall@8 means "the agent was among the look-alikes", and no ranker can put the right one first.
- Jev's NEW advantage is measured against a score threshold, not against the talker deciding from cards (the live check does that).
- Latency percentiles are over successful calls; timeouts are counted separately.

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
