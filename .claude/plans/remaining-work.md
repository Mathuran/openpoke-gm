# Remaining work: Fri 4 Dec → Mon 7 Dec

Written Fri 4 Dec, 16:35 Toronto (21:35 UTC). The hourly cloud builder is **disabled** (trigger `trig_01PyEPx7SZFcqw2hkhUJ9VKJ`; re-enable from claude.ai/code/routines if needed). From here the work happens in local sessions.

**Clock:** build freeze is Sun 6 Dec, 19:00 Toronto (about 50 h left). Submit Mon 7 Dec. Interview Tue 8 Dec.

## Where things stand

- **On `main` (`a824b5a`, 169 tests):** all of plan §2 (A routing, B fan-in, O orchestrator, C context) and the offline benchmarks (ranker tables, burst 10→1 turns, idle heartbeat 0 calls, sycophancy suite). Persona budgets pass on Haiku.
- **Not built:** the §11 design-review fixes (R1–R14). They were only in the local, uncommitted copy of the plan, so the builder never saw them.
- **Not measured:** live routing at N=200 (allowed to be cut, per §6 item 2), and the final Sonnet comparison against the baseline.
- **Budget:** OpenRouter balance about $32.50. Keep about $20 for the final Sonnet run (about $8–12).

## Who does what

- **Claude (in a session, you review):** code, tests, benchmark changes, README drafts.
- **You only:** the smoke test, the demo, approving paid Sonnet spend, `/code-review`, approving the README, making the repo public.

## Fri evening: housekeeping + the never-cut fixes

| # | Task | Who | Done when |
|---|---|---|---|
| 1 | Commit the updated plan (with §11) and this file to `main`; pull local `main` (16 behind; the untracked plan blocks the pull) | Claude | Local `main` = `origin/main` |
| 2 | Remove the stale `CLAUDE.md` exception for the hourly builder; prune the 3 retired worktrees (`openpoke-upgrades`, `inbox`, `adoring-shannon`) | Claude | No dead references |
| 3 | **R4 exactly-once events:** releasing the turn flag and checking the queue happen under one lock; test a message that arrives as a turn ends | Claude | Race test passes |
| 4 | **R2 heartbeat fingerprint:** fire only when Gate 1 sees something new | Claude | Test: one held alert → one fire, not one per tick |
| 5 | **R3 aliases from the user's words only** (blocks email content from hijacking routing) | Claude | Injection-style test passes |
| 6 | **R1 cache-friendly prompt order:** stable → volatile; working set frozen per turn; memory edits applied at turn end. First check whether OpenRouter caches the talker model | Claude | Prompt-prefix test; cached-token share in a stub trace |

R1–R4 are "never cut". Each one goes on its own `feat/<slug>` branch, is squash-merged after `./scripts/check.sh`, and is one PR.

## Sat: benchmark credibility + the first real-app check

| # | Task | Who |
|---|---|---|
| 7 | **Smoke test** on mocked Gmail in the web UI: send, follow-up, burst, mid-turn steer. Note anything broken | **You** (about 30 min) |
| 8 | Fix whatever the smoke test finds | Claude |
| 9 | **R5:** report BM25 recall@50 next to recall@8 | Claude |
| 10 | **R13 blind paraphrases** (a different model writes them from intent only) and **R14** 95% intervals + McNemar paired test | Claude |
| 11 | One Haiku run to re-measure after R1–R5 (about $0.60, `--max-usd 2`) | You approve, Claude runs |
| 12 | Optional if ahead: **R6** top-2 gap instead of p ≥ 0.8, **R7** pin cap, **R8** skip Jev when BM25 is decisive | Claude |
| 13 | Optional: harder sycophancy cases (multi-turn pressure, authority claims). The current suite is at the ceiling, 30/30 both ways | Claude |
| 14 | Demo dry run of the 7 §7 steps; write a demo script (seed 200 agents, paraphrase route, duplicate guard, archive/revive, burst, "no wait, it's Sarah", pushback) | Claude writes the script, you run it |

Skip R9–R12 unless Saturday finishes early. They're polish, and also good "next steps" for the README.

## Sun: freeze, final numbers, write-up

| # | Task | Who | By |
|---|---|---|---|
| 15 | **`/code-review medium`** on `main`; fix findings | You start it, Claude fixes | Sun noon |
| 16 | Code freeze: no more `server/` changes after this | — | Sun ~14:00 |
| 17 | **Final Sonnet run** (workload ×3, injection ×1, personality ×2, then `combine` with Haiku scale), per `CLAUDE.md` | **You** (about $8–12) | Sun ~16:00 |
| 18 | README: fill in the Sonnet table, the R-fix results, trade-offs (§8), "next" list; drop the DRAFT banner | Claude drafts, **you approve** | Sun 19:00 |
| 19 | Record the 2-minute demo | **You** | Sun night |

## Mon 7 Dec: submit

20. Final read of the README on GitHub.
21. Make the repo public; share the link. (**You**)

## Interview prep (Mon)

- Walk through the §8 trade-offs: BM25 + Jev vs embeddings, one queue per conversation, self-edited identity risks.
- Know the headline numbers: recall@8 (with intervals after R14), burst 10→1, idle heartbeat 0 calls, character breaks 5.9→0, sycophancy at the ceiling (and what you'd do next).

## Cut order if behind

Drop in this order: 13 → 12 → 10 (keep R5) → live routing N=200 → 11. **Never cut:** R1–R4, the smoke test, the Sonnet run, the README.
