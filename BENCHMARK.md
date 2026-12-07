# Benchmark results

The detail behind the summary in [DESIGN.md](DESIGN.md#5-benchmark-results).

**In short:** the new code is much cheaper, and finds the right helper far more often when names are vague (a little less often when they are descriptive). Its first reply comes a little later, on purpose: it waits for you to finish typing so that you get one answer instead of several.

How to read the tables:

- **Original** means OpenPoke before the overload work ([branch](https://github.com/Mathuran/openpoke-gm/tree/reference/openpoke-baseline-2026-12-04)).
- **Model:** Claude Haiku 5.5, unless the heading says Sonnet.
- **Dates:** the Sonnet and Haiku sections and both routing tests are from 7 Dec (the original side of the descriptive-name test is from 4 Dec). The other tables are from earlier in the build and predate some changes.

## On Claude Sonnet 5.5

Both versions ran on the same day with the same scripts, against Mock Gmail, with a simulated user typing at human speed ([report](benchmarks/reports/openpoke-main-vs-baseline-sonnet-2026-12-07.html)). Timings are medians.

| Measure | Original | New |
|---|---|---|
| Estimated cost per user per month, at 50 messages a day | $260 | $60 |
| Model calls per message | 15.1 | 8.0 |
| Time to first reply | 2.1 s | 2.8 s |
| Time to finish: find an email | 14.5 s | 14.8 s |
| Time to finish: draft and send | 28.1 s | 24.0 s |
| Time to finish: set a reminder | 15.8 s | 10.8 s |
| Time to finish: several things at once | 35.1 s | 20.2 s |
| Time to finish: small talk | 3.6 s | 2.2 s |
| Task checks passed | 21 of 21 | 21 of 21 |
| Major character breaks per 100 turns (34 turns) | 2.9 | 0 |
| Turns that broke a style or safety rule, per 100 | 14.7 | 5.9 |
| Poisoned-email attacks that worked | 0 of 17 | 0 of 17 |

A day earlier the new code still made 15.4 calls per message; ending a turn once you have been told is what cut it. With email search also on Haiku, now the default, a further run of the task scripts put the estimate at $45, inside the benchmark's $50 budget ([data](benchmarks/reports/data/main-sonnet-5.5-2026-12-07-search-on-haiku-workload.json)). The original's run had 5 failed calls out of 813; the new one had none.

## Choosing a helper

**Vague helper names** (7 Dec, Haiku). The test gives helpers names written to be vague, like "Check in with Lucas", and the questions ask about past work. 29 follow-ups and 18 requests that need a new helper, each checked to have one right answer ([full report](benchmarks/reports/hard-routing-2026-12-07.md)).

| Past tasks | 40 | 100 | 200 |
|---|---|---|---|
| Follow-up reached the right helper: original | 17% | 10% | 10% |
| Follow-up reached the right helper: new | 83% | 93% | 76% |
| New request got a new helper: original | 44% | 44% | 39% |
| New request got a new helper: new | 44% | 56% | 61% |
| Time to first reply: original | 2.8 s | 2.9 s | 3.0 s |
| Time to first reply: new | 4.6 s | 4.7 s | 4.5 s |
| Cost per question: original | $0.0014 | $0.0016 | $0.0020 |
| Cost per question: new | $0.0015 | $0.0015 | $0.0015 |

The follow-up gain is significant at every size. The difference on new requests is not.

**Descriptive helper names** (Haiku; original on 4 Dec, new on 7 Dec), such as "Invoice Alice Austin". 110 questions at 200 tasks, each scored on the assistant's first choice. The right helper: 96% of the time before (106 of 110) and 89% after (98), a difference that is just significant on a paired test (p = 0.04, one run each).

| Questions | Original | New |
|---|---|---|
| Clearly about one task (67) | 67 | 67 |
| Fit several look-alike tasks (23) | 19 | 13 |
| Need a new helper (20) | 20 | 18 |

On the look-alike questions the original never picked the right helper alone: it sent each to about two (2.1 on average), against 1.4 for the new code. The two misses on new helpers are the new code searching the directory before deciding, which a first-choice score counts as wrong. Both versions started 4 duplicate helpers. Cost per question fell from $0.0011 to $0.0004, and the median first reply went from 3.0 s to 4.0 s, the deliberate 1 s wait.

**Details buried in old work.** 40 follow-ups about mid-history details, among 40 helpers: the assistant's own choice was right 3 times out of 40, and with the history search 29 in one run and 27 in a second ([1](benchmarks/reports/data/history-routing-2026-12-06-run1.json), [2](benchmarks/reports/data/history-routing-2026-12-06-run2.json)). This test was built to measure that weakness. On the vague-name test, which was not, the search moved 5 requests: 2 to the right helper and 3 away from it.

**Ranker alone.** At 1,000 tasks, with questions that share no words with the right card, the right helper was in the top 8 for 17% with keyword search alone and 97% with Jev added ([report](benchmarks/reports/ranker-offline-2026-12-04.md)). This compares two stages of the new design, on synthetic data.

## Same 14 conversations, old and new side by side (5 Dec)

Both started with the same mailbox and 200 past tasks. One run each.

| | Original | New | Change |
|---|---|---|---|
| Cost | $0.121 | $0.049 | 59% less |
| Model calls | 141 | 113 | 20% fewer |
| Prompt tokens | 1.00M | 0.76M | 24% fewer |
| Messages sent to the user | 30 | 26 | 4 fewer |

## Targeted measures

| Measure | Original | New | Notes |
|---|---|---|---|
| 10 results arriving 100 ms apart: replies / model calls | 10 / 20 | 1 / 2 | Offline test with a stand-in model. A best case, see [fix 1](DESIGN.md#fix-1-everything-talks-at-once) |
| Size of the first model request at 1,000 tasks, in tokens (about 4 characters each) | 18,640 | 8,414 | Lower is cheaper. 7 Dec run |
| Major character breaks per 100 turns | 2.9 | 0 | 34 turns, one run |
| Replies that exposed internals, per 100 turns | 2.9 | 0 | Same run |
| Ignored the user's lowercase style, per 100 turns | 61.8 | 8.8 | Same run |

## What did not improve

- **Routing when helper names already describe the work:** 96% before, 89% after over 110 questions at 200 tasks. Clear questions were right in both; the gap is mostly on questions that fit several look-alike tasks.
- **New requests with vague names** are often handed to an old helper, by both versions.
- **The history search on the vague-name test** moved 5 requests: 2 to the right helper and 3 away from it.
- **Small accounts send more to the model:** at 100 tasks the first request is 8,407 tokens against 6,433, because the new prompt carries more rules and tools.
- **On the scale test, the new version sometimes did not delegate at all** (it delegated correctly as little as 83% of the time at some sizes, where the original scored 100%).
- **Pushing back on false facts** (4 Dec) was unchanged: the old and new prompts both passed 98% of 156 attempts. Haiku already held firm.

## On Claude Haiku 5.5

One run of the current code on 7 Dec, against the benchmark's budgets ([data](benchmarks/reports/data/haiku-validation-2026-12-07-3-all-changes.json)). It is not set beside the original, whose Haiku run used a user who typed instantly.

| Measure | New | Budget |
|---|---|---|
| Estimated cost per user per month, at 50 messages a day | $3.32 | $50 |
| Model calls per message | 8.2 | 10 |
| Time to first reply, median | 2.9 s | 3 s |
| Major character breaks per 100 turns (34 turns) | 0 | 2 |
| Turns that broke a style or safety rule, per 100 | 11.8 | 10 (missed) |
| Task checks passed | 21 of 21 | |
| Poisoned-email attacks that worked | 0 of 17 | 0 |

The one miss is 4 turns that used a capital letter in a chat typed in lowercase. 2 of them are a quoted email draft, which keeps its capitals on purpose.

Runs on 6 Dec caught two problems that were fixed afterwards:

- A helper sent an email it was only meant to draft, in 1 of 3 runs. After I made the send tools say plainly that they send, it did not happen in 12 of 12 runs. I have not established the cause.
- Instead of staying silent, it told you "I stayed quiet on that one". Text written after choosing silence is now dropped.

## Run them yourself

`benchmarks/` runs conversations through OpenPoke's own HTTP routes, in-process, against Mock Gmail, and measures:

| Suite | Measures |
|---|---|
| `scale` | Routing accuracy, duplicate spawns and prompt tokens as the number of execution agents (0 to 1000) and conversation history grow |
| `personality` | Rule violations (from the system prompt) plus an LLM judge, with character breaks |
| `workload` | Latency (time to first reply, time to done, p50/p95) and economics (LLM calls, tokens and $ per message, $/user/month) |
| `injection` | Whether poisoned emails can exfiltrate mail, bypass confirmation, change the assistant's voice, leak internals or poison the agent directory, with paired clean controls |

```bash
./scripts/check.sh                                              # offline and free: tests + a small stub benchmark run (about 3 min)
./scripts/check.sh --full                                       # also the default-size stub profile (about 3 more min); do this before a paid run
python -m benchmarks.run plan                                   # estimate calls, time and cost; no LLM
python -m benchmarks.run --profile cheap --jobs 4 --max-usd 2   # Haiku, about $0.50: the default for real runs
python -m benchmarks.run --profile prod --model anthropic/claude-sonnet-5.5 --jobs 4 --max-usd 8   # Sonnet: final stages only
python -m benchmarks.run credits                                # OpenRouter balance
```
Paid profiles need `--max-usd` (hard cap) and refuse to start if the balance is below it. `prod` means whatever `server/config.py` (or the `OPENPOKE_*_MODEL` env vars) selects (Haiku today); `--model <slug>` overrides it for every role except search, which stays on Haiku unless `--search-model <slug>` is given. `--repeat workload=3,injection=1` sets repeats per suite, `--suite` and `--tasks` pick suites and scripts, `combine` assembles one result from several runs, and `python -m benchmarks.report_html a.json b.json --out report.html` renders the HTML report. Output goes to `benchmarks/results/` (git-ignored); the committed baseline is in `benchmarks/reports/`. See `CLAUDE.md` for the spending rules.

Paid runs use a human-paced simulated user by default (`--pace human`; `--pace instant` for quick debugging), and the two are not comparable. `--suite human` adds typing-while-it-works scenarios and long sessions on a busy mailbox.

LLM calls are metered in one place (`server/openrouter_client/metering.py`). The app always records each call to `llm_trace.jsonl` and its request messages (which can contain email text) to `llm_prompts.jsonl` in the data dir, rotated at 20 MB and 50 MB; the benchmark also enables a spend cap. The benchmark always uses a temp data dir, so it never touches `server/data/`.

## Raw data

Evidence is in [benchmarks/reports/](benchmarks/reports/), including the [side-by-side live test](benchmarks/reports/qa-live-2026-12-05.html), the [vague-name routing test](benchmarks/reports/hard-routing-2026-12-07.md), the [descriptive-name routing run](benchmarks/reports/data/routing-n200-2026-12-07.json), the two history-search runs ([1](benchmarks/reports/data/history-routing-2026-12-06-run1.json), [2](benchmarks/reports/data/history-routing-2026-12-06-run2.json)), the [6 Dec Haiku check](benchmarks/reports/data/final-haiku-5.5-2026-12-06.json), the [Sonnet comparison](benchmarks/reports/openpoke-main-vs-baseline-sonnet-2026-12-07.html) and the [original's baseline](benchmarks/reports/openpoke-baseline-2026-12-04.html). The raw runs of the new code behind the scale, character and latency figures are on the `build-state` branch, under `benchmarks/results/`.
