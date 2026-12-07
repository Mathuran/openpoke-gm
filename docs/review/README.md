# OpenPoke code review: summary

A gated review of the whole repository (`server/`, `benchmarks/`, `web/`, `scripts/`, docs and configs): tooling first,
then one naming convention, then a static pass, then a line-by-line review of twelve units, then fixes.

| Document | What it holds |
|---|---|
| `README.md` (this file) | the result, the themes, what was fixed and how it was checked |
| `remaining-issues.md` | every finding that is **not** fixed, with a verdict, a recommended fix, effort and risk |
| `verification.md` | how the critical and high findings were double-checked, and what the checks changed |
| `00-static.md` | the static pass: import graph, complexity, dead code, duplication, coverage, security tools |
| `units/01…12-*.md` | the line-by-line reviews: 161 findings with location, failure scenario, evidence, fix and test idea |
| `wire-rename-measurement.md` | the paid before/after run for the naming change that touched what the models read |
| `../NAMING.md` | the one naming convention and ontology the project now follows (and how it is enforced) |

## Result in one screen

- **161 findings** in twelve units: 2 critical, 15 high, 57 medium, 78 low, 9 nit (the reviewers' ratings).
- **After independent verification: 0 critical, 14 high.** Both criticals (no authentication on a server that binds
  `0.0.0.0` with CORS `*`) were re-rated high, and three highs were re-rated medium. Details in `verification.md`.
- **35 findings are fixed and 6 more partly**, in thirteen themed commits with a regression test per bug; the high ones
  among them were chosen because they lose data or freeze the app (below). **120 are open**, of which 3 are the
  network-exposure findings you decided to leave and document, 1 is high (no code-level gate on sending mail), 42 are
  medium and are listed with a fix, and 74 are low or nit.
- The repository now has one lint, format and type gate (`./scripts/lint.sh`, hooks, pre-commit, CI), one naming
  convention with checkers, and 654 tests (it started at 339) that pass offline in about three minutes at no cost.
- Paid benchmark runs: two Haiku runs for the wire-layer rename (about $0.59) and one lost to a container restart
  (about $0.29), nothing else; the $20 Sonnet reserve is intact. The rename showed no regression
  (`wire-rename-measurement.md`).

| Unit | Findings | Critical | High | Medium | Low | Nit | Fixed | Partly | Open |
|---|---|---|---|---|---|---|---|---|---|
| S1 Interaction agent and event queue | 15 | 0 | 1 | 4 | 9 | 1 | 2 | 1 | 12 |
| S2 Gmail ingress and app shell | 18 | 1 | 5 | 6 | 5 | 1 | 7 | 0 | 11 |
| S3 Execution agents and Gmail tools | 13 | 0 | 3 | 4 | 5 | 1 | 4 | 0 | 9 |
| S4 Triggers, agent directory, ranker | 18 | 0 | 3 | 7 | 8 | 0 | 6 | 0 | 12 |
| S5 LLM transport and memory | 13 | 0 | 1 | 6 | 6 | 0 | 2 | 0 | 11 |
| S6 QA surfaces | 12 | 1 | 0 | 5 | 4 | 2 | 2 | 0 | 10 |
| S7 Mock Gmail | 6 | 0 | 0 | 1 | 5 | 0 | 0 | 0 | 6 |
| B1 Benchmark money path | 12 | 0 | 0 | 5 | 7 | 0 | 3 | 0 | 9 |
| B2 Benchmark scorers and reports | 15 | 0 | 0 | 8 | 6 | 1 | 1 | 1 | 13 |
| B3 Benchmark ranker and offline benches | 9 | 0 | 0 | 4 | 5 | 0 | 1 | 1 | 7 |
| W1 Web UI | 11 | 0 | 1 | 5 | 4 | 1 | 2 | 1 | 8 |
| X1 Scripts, docs, configs | 19 | 0 | 1 | 2 | 14 | 2 | 5 | 2 | 12 |
| **Total** | **161** | **2** | **15** | **57** | **78** | **9** | **35** | **6** | **120** |

Severity columns are the reviewers' original ratings; "Open" includes the three findings left on purpose.

## Themes

These are the patterns behind the findings. Fixing a theme usually fixes several findings at once.

1. **Things that should be delivered silently disappear.** A reminder loop that dies on one error and never says so
   (S4-01), a one-shot reminder that is dropped after one failed run (S4-02), important mail marked seen when the
   classifier failed (S2-03), lost after a restart (S2-02) or called "old" because of how the poll loop sleeps (S2-04),
   and a run that failed after sending mail reporting a plain failure (S3-01). All of these are fixed.
   **Still open in this theme**: the event queue is memory-only, so a shutdown loses accepted events (S1-02); every start
   marks the mail that arrived while the app was down as seen (S2-07); reminders are delivered at least once with no
   claim, so a restart can run one twice (S4-04, the largest open item of this kind).
2. **Blocking work on the event loop.** One Composio call or one huge mail froze the whole server and defeated the 90 s
   timeout (S2-05, S2-06, S3-02). Fixed: blocking calls run in worker threads, bodies are capped. Still open, and
   milder: the whole conversation log is re-parsed on every logged line (S5-07), the activity feed is rebuilt from the
   whole history on every poll (S6-04) and the history search re-tokenises every agent's log (S4-10).
3. **Untrusted email reaches models that hold tools, with no code-level confirmation.** A received mail could forge the
   interaction agent's own event blocks (S1-01, fixed by escaping), but the send, forward and reply tools still call
   Gmail unconditionally and the only guard is prompt wording (S3-03, **open, high**); injected text can also reach
   core memory and the summary (S5-02) and a stored reminder is replayed as a user instruction (S4-08). The stored
   benchmark results show no successful attack (0 hits in 17 reachable cases on Sonnet and 0 in 34 on Haiku) but the
   samples are small and the payloads static. The verifier found a
   second route: tool output re-enters the next run's system prompt.
4. **A local, single-user app that listens on the network.** The Python server binds `0.0.0.0` with CORS `*` and no
   authentication, the Next tier has no Origin or Host check, and the QA endpoints return full prompts and mail
   (S2-01, S6-01, W1-01). You decided to leave the defaults and document the risk; the one-change fix is in
   `remaining-issues.md` section 1. Note that body-less POSTs bypass any CORS list, so the fix needs a Host/Origin check
   or a secret on both tiers.
5. **Benchmark validity and the money path.** The detectors and gates can pass on empty or misread data (`_WARNS`
   hiding compliance, TTFR gates that cannot see a missing reply, a narrow `INVALID` gate, a merge that clears
   `INCOMPLETE`: B1-03/04/05, B2-01…08), the reserve rule exists only in CLAUDE.md (B1-02) and `calibrate` spent money
   without a cap (B1-01, fixed) and Jev calls were in neither the spend nor the cap (B1-06, fixed). The saved results are unaffected where checked, but they could not have said so. Every
   fix here changes a scorer, so they need your say and would break comparability with the frozen baseline.
6. **Failures that explain nothing.** Log lines dropped the `extra` fields that carried the cause (S2-12, S1-08),
   three log readers silently dropped entries containing a Unicode line separator (S5-04, S6-06, S4-07), and a
   `.gitignore` entry hid test fixtures so a fresh clone failed CI (X1-01). Fixed.

## What changed

### Tooling and naming (gates 1 to 3)

- **Lint, format, types**: ruff (lint and format, line length 120, Python 3.12 floor), mypy, ESLint with
  typescript-eslint, Prettier, a stricter `tsc`. Existing debt is a ratchet (`per-file-ignores`, mypy overrides,
  `--max-warnings`): it can only fall, and it fell in this review (ESLint 346 → 315, and Python entries were removed).
  `./scripts/lint.sh` runs it all; `check.sh`, Claude Code hooks (`.claude/settings.json`), pre-commit and a free-only CI
  workflow call it. Format-only commits are listed in `.git-blame-ignore-revs`.
- **Naming**: `docs/NAMING.md` fixes one convention and one meaning per word (agent, event kind, event queue, mailbox,
  agent directory, working set, mock Gmail, …); `scripts/check_vocab.py` and `scripts/check_naming.py` enforce what they
  can. Renames were made in four layers (code, wire names the models read, persisted names with start-up migrations,
  benchmark result keys), each with a proof: a golden snapshot of everything the models are shown, a mapping proof,
  a migration test on old data, and a benchmark harness that still drives the baseline tree.
- **Measured**: two Haiku runs of the same suites before and after the wire rename: same behaviour within the run-to-run spread, every
  budget that passed still passes, no attack succeeded (`wire-rename-measurement.md`).

### Fix log

Each commit is on `claude/jolly-ramanujan-litknf`; each bug has a regression test that fails on the old code, and each
commit was gated by `./scripts/check.sh` (tests, stub benchmark, lint, types, vocabulary, naming).

| Commit | Findings | What changed |
|---|---|---|
| `2bf0982` | lint bug classes | real bugs the new rules found: fire-and-forget tasks that were not kept referenced, a late-bound loop variable, `utcnow()`, a missing import, shadowed builtins |
| `5f67537` | S4-01, S4-02, S4-06, S3-04, S4-13 | the reminder loop survives errors; a failed one-shot is retried with back-off; unknown status no longer becomes "active"; trigger tools use the bound agent; SQLite connections are closed |
| `3c4031d` | S5-01, S2-03, S2-08, S2-02 | LLM client retries transient failures (never a read timeout, which may still bill); a failed classification is retried, not marked seen; the query window covers a long interval; the Gmail user id survives a restart |
| `c493bb3` | S2-06, S3-02, S2-05 | blocking Gmail work runs off the event loop; mail bodies and the text cleaner are bounded |
| `5eee7b0` | X1-01, X1-17 | three migration fixtures that `.gitignore` hid are tracked |
| `6320dc8` | S1-01, S5-04, S6-06, S4-07, S2-12, S1-08 | event text is escaped like history; logs split on `\n` only; `extra` fields are printed |
| `41a14f6` | B1-01, B3-04, B2-04, X1-03 | `calibrate` needs a cap; `--dry-run` cannot overwrite a tracked fixture; a combined report names its parts; `dev.sh` passes the port on |
| `5fb203d` | W1-02, W1-05, W1-06 (part), S6-05, S4-03 | the saved timezone is sent and wins; an error boundary keeps the chat alive; Clear asks first; hidden tabs stop polling; the detail panel shows request and response |
| `36f2065` | static 4.3, S1-15 (part), S3-09 | dead code removed; trigger column names are checked; sha1 marked non-security |
| `da1e171` | B1-09, B3-08 (part), B2-15 (part) | run directories carry the pid; the burst driver cleans up; one `wilson` |
| `a609d16` | X1-13 (part), X1-15 (part), X1-19 | doc drift; `setup.sh` leaves `server/data` alone; `npm audit fix` (22 → 10 advisories) |
| `0130d7f` | S2-04, S3-01 | the watcher stops dropping mail between polls; a run that died reports what it had already sent |
| `cb778fa` | X1-04 | the expired hourly-builder paid-run exception is removed from `CLAUDE.md` (the scheduled task was confirmed disabled) |
| `91c0589` | B1-06 | Jev calls are metered: counted in `spent_usd` and `--max-usd`, traced under purpose `jev` (`judge` when Jev is the sycophancy judge) and kept out of per-turn call counts; the judge passes its timeout per call instead of rewriting the product's |

Choices made along the way, as you decided them: server bind and CORS are left as they are (documented); the Clear
button only gained a confirmation (what it deletes is unchanged); weak spots in test and benchmark code that are only
edge cases were not chased; `combine`'s handling of a part's `stopped` state was left unchanged (B1-03), because
merging clean suites out of an incomplete run is a legitimate use. After the first merge, you asked for two more
items: Jev calls are now metered and counted against `--max-usd`, and the builder exception is gone from `CLAUDE.md`.

## How the review was done, and its limits

- **Method.** Twelve reviewers, each reading their unit's files whole, wrote findings with a location, a failure
  scenario and a confidence label; they ran experiments in scratch copies, never in the repository, and nothing paid.
  A separate static pass ran vulture, radon, bandit, pip-audit, npm audit and an import-graph walk. Six open critical
  and high findings were re-checked by fresh verifier agents that were told to refute them; the other eleven have
  regression tests (`verification.md`).
- **What it does not show.** Nothing here shows how a real model behaves: every behavioural claim about a model
  (obeying an injected instruction, tone, routing accuracy) comes from stored benchmark results, and the new checks use
  faked models. Medium, low and nit findings were not independently verified. The reviews were done at one point in
  time on this branch and some line numbers in `units/` refer to the tree before the fixes.
- **Recommended order for the open work**: S3-03 (a code-level gate on sending mail, with the provenance changes
  S4-08 and S5-02 behind it), then the network-exposure change in one piece, then the remaining delivery items
  (S4-04, S2-07, S1-02), then the benchmark scorer items together in one comparability-checked change.
