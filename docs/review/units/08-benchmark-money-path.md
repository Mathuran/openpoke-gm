# Unit 08: Benchmark money path

Reviewer: B1. Tree: b211d81.
Files read whole: `benchmarks/run.py` (713), `benchmarks/harness.py` (557), `benchmarks/stub_llm.py` (243), `benchmarks/compat.py` (104),
`benchmarks/__init__.py` (0); boundary files `server/openrouter_client/metering.py` (328), `server/openrouter_client/client.py` (138),
`server/services/models/jev.py` (119). Also read, because every spend and validity path runs through them: `benchmarks/suites.py` (595),
`benchmarks/judge.py` (200), `benchmarks/human.py` (140), `benchmarks/report.py` lines 700-814 (the header and the `INVALID`/`INCOMPLETE` logic),
`benchmarks/ranker_bench.py` lines 440-680 and 840-880 (the Jev meter and `--jev-out`), `server/agents/interaction_agent/runtime.py` lines 100-440,
`server/routes/chat.py` (the history reset), `server/config.py` lines 1-90.
Tests read: `benchmarks/test_smoke.py` (325), `test_compat.py` (97), `test_harness.py` (43), `test_run_credits.py` (20); `server/openrouter_client/test_metering.py`
(grep only, for cap tests). Cross-references: unit 04 (S4-15, Jev), unit 05 (S5-06, S5-10, S5-11, metering).

Runs, all `--profile stub`, `TMPDIR` and `--out` under my scratch area, `OPENROUTER_API_KEY` unset, no network: a full stub run, a capped run, a capped `--jobs 3` run,
a `--jobs 3` run with one shard forced to exit non-zero (patched `subprocess.Popen` in a scratch script), `combine` on three of those, three simultaneous runs, a run with a mistyped
suite name, and a guard probe that calls `run.main()` with `fetch_credit_balance` and `execute` stubbed out. The real `server/data` was not touched (directory mtimes
are all before my first run). No repository file was edited.

Scope note (coordinator instruction mid-review): I stopped probing unusual inputs. Findings that need a malformed argument or `.env`, or a rare crash, are dropped or
downgraded below; what is left either shows the ordinary paid-run flow misreporting or overspending, reports an invalid run as valid, or is a code-quality/semantics problem.

## Summary

The core accounting is sound on the normal path: every product and judge call goes through `request_chat_completion`, which calls `METER.begin`/`end`; the cap is checked
before each call and again at the end of each turn; `spent_usd` and `judge_usd` split correctly; `run` refuses a paid profile without `--max-usd`, with an unreadable
balance, or with a balance below the cap; shard results merge and add up. The weaknesses are around the edges of that core. (1) The documented rules the code does not
enforce: `calibrate` is a paid profile with no cap and no balance check, and the "reserve" rule exists only in `CLAUDE.md`. (2) The validity gate (`INVALID`/`INCOMPLETE`)
is narrower than `CLAUDE.md` implies, and `combine`, the path every final report goes through, understates spend, copies the first part's header and resets the
`INCOMPLETE` flag. (3) Jev traffic is outside the meter and the cap (cents per run), and a shard that fails takes its spend and its validity flag with it.

Findings: 0 critical, 0 high, 5 medium, 7 low. No test exists for the cap, `INCOMPLETE`, shard merge failure, `combine` or the validity banner.

## Findings

### B1-01: `calibrate` is a paid profile with no `--max-usd` requirement and no balance check
- Severity: medium
- Confidence: verified-by-running (guard probe, network and `execute` stubbed out)
- Where: `benchmarks/run.py:695` (`if args.profile != "stub" and args.command == "run"`), `:673` (calibrate defaults to `cheap`), `:219` (`Bench(max_usd=args.max_usd ...)`), `:276-322`
- What is wrong: the guard that enforces "paid runs need a cap, and the cap must be affordable" is restricted to `command == "run"`. `calibrate` defaults to the paid `cheap` profile, accepts any `--models`,
  and reaches `Bench(max_usd=None)`, so it runs with no cap and never reads the balance. `CLAUDE.md` says paid runs require `--max-usd`; the `run.py` docstring advertises `calibrate` as a normal command beside `plan`.
- Failure scenario: `python -m benchmarks.run calibrate --models anthropic/claude-sonnet-5.5,<a dearer model>` makes about 25 LLM calls per candidate (6 turns, `draft_and_send` alone is about 15 calls) with no limit and no
  check that the balance covers it.
- Evidence: `run.main(["calibrate"])` returned 0 with `balance_fetched=0` and `execute=[('calibrate', 'cheap', None)]`; `run.main(["calibrate","--profile","prod","--models",...])` likewise.
  `run.main(["run","--profile","cheap"])` exits with "paid profiles need --max-usd". The exposure is small with the default Haiku-class list; it is unbounded in principle with `--models`.
- Suggested fix: apply the cap and balance block to every command that is not `plan`/`combine`/`credits` and not stub (`args.command in ("run", "calibrate")`); give `calibrate` a default `--max-usd` of its own estimate.
- Fix class: needs-assessment
- Test idea: `main(["calibrate"])` with `fetch_credit_balance` patched to count calls: expect `SystemExit` without `--max-usd`, and one balance read with it.

### B1-02: The reserve rule is only in `CLAUDE.md`; the code checks `balance >= cap` and nothing else
- Severity: medium
- Confidence: verified-by-running (same probe) and verified-by-reading
- Where: `benchmarks/run.py:695-703`; `CLAUDE.md` "Checking and managing credits"
- What is wrong: `CLAUDE.md` says to keep about $20 for the final Sonnet run and to stop if `balance - cap` would dip below it. `main()` only tests `balance < args.max_usd`. There is no reserve constant, option or environment
  variable, and the balance is never read again after the run, so the "check the balance before and after" rule is also manual. This matters most for the one actor that runs unattended: the hourly builder is allowed one `--max-usd 2` run per hour and is told to enforce the reserve itself.
- Failure scenario: balance $3.00: `--max-usd 2` starts (balance >= cap) and the run can spend down to $1.00, which is below any reserve for the final Sonnet run. Two paid runs started together (the `CLAUDE.md` Sonnet recipe has two commands) each pass the check against the full balance.
- Evidence: probe with a $5.00 balance: `--max-usd 4.99` started (`rc=0`), `--max-usd 9` refused. `grep -ri reserve benchmarks/*.py scripts/` finds nothing.
- Suggested fix: add `OPENPOKE_BENCH_RESERVE_USD` (default 20) and require `balance - max_usd >= reserve`; print the balance again at the end and store `balance_before`/`balance_after` in `meta` (this also reconciles the meter against what OpenRouter charged, see B1-04).
- Fix class: needs-assessment
- Test idea: patch `fetch_credit_balance` to 21.0 and run `main(["run","--profile","cheap","--max-usd","2"])` with reserve 20: expect `SystemExit` mentioning the reserve.

### B1-03: `combine` understates spend, takes its header from the first part, and clears `INCOMPLETE`
- Severity: medium
- Confidence: verified-by-running (stub) for the spend and the `INCOMPLETE` reset; verified-by-reading plus the frozen file for the header
- Where: `benchmarks/run.py:641-660` (`first`, `**first`, `"stopped": []`, `spent_usd` from rows), `:643-649` (which rows)
- What is wrong: (1) `meta.spent_usd`, the "Spend (product calls)" figure the report prints (`report.py:744`), is rebuilt from the kept rows. The rows list contains scale rows, personality turns, workload runs, human runs and injection `attack` turns, but
  not injection controls, persistence follow-up turns or `history`/`routing` rows, whose cost is not kept in the results. (2) `{**first, ...}` copies `profile`, `models`, `pace`, `mailbox`, `simulated_cost`, `judge_model` and `git_sha` from the first part only, so a part that
  differs is invisible in the markdown header (the HTML report prints `parts`, the markdown does not). (3) `"stopped": []` resets the cap flag. Parts do not record their own `stopped`, so a suite that a shard stopped part-way (kept as a partial suite after a shard merge) is presented as complete.
- Failure scenario: the final benchmark is a `combine`. The frozen `openpoke-main-sonnet-5.5-2026-12-06.json` says `spent_usd` 2.9227 against `spent_usd_all_parts` 3.2916, `models` all Sonnet, while its scale part ran on Haiku (only the title says so).
- Evidence: `combine` of one whole stub run with every suite kept: original `spent_usd` 2.6735, combined `spent_usd` 2.2305 (16.6% under), `spent_usd_all_parts` 2.6735. `combine` of the capped `--jobs 3` run's personality suite (1 of the expected conversations, source `stopped` had 3 entries):
  combined `stopped: []`, no `INCOMPLETE` in the report.
- Suggested fix: keep per-row cost for controls and follow-ups (or sum `turns[*].cost` plus a `cost` on each case), or print `spent_usd_all_parts` as the headline; carry each part's `stopped` into `parts` and the combined `stopped`; compare `profile`/`models`/`pace`/`mailbox` across parts and print a "mixed" line.
- Fix class: needs-assessment (reports and the frozen comparison)
- Test idea: combine a stub run with all suites and assert `meta.spent_usd == sum(trace cost_usd) - judge`; combine a part with non-empty `stopped` and assert the banner.

### B1-04: The `INVALID` gate is narrower than the documented validation, so real turn failures read as a clean run
- Severity: medium
- Confidence: verified-by-reading for the omissions; verified-by-running for "a failed turn leaves `errors: []` and no banner"
- Where: `benchmarks/report.py:748-786` (rows, `llm_errors`, the 2% threshold), `benchmarks/suites.py:78-98` (`errors` is `[c.error for c in turn.calls if c.error]`), `benchmarks/harness.py:533-546` (`timed_out`), `server/openrouter_client/metering.py:226-228`
- What is wrong: `CLAUDE.md` says a valid run has "no `INVALID` or `INCOMPLETE` banner, 0 failed LLM calls". The code counts only calls that raised inside `request_chat_completion` and only in some rows. Not counted: (a) turns that hit the 300 s timeout (`timed_out` is stored in every row and read nowhere in `report.py`);
  (b) product-level turn failures that are not LLM exceptions: a 200 response with an error body or no choices (S5-06: the meter records no error and cost 0, the agent raises "did not include an assistant message", the user gets `FAILURE_NOTICE`), an iteration-limit error, a tool exception;
  (c) `history`-suite rows (not in the `rows` list at `report.py:748-755`), injection controls and persistence follow-ups (no `errors` kept), sycophancy turns (`verdict`/`cross` errors only produce "not judged"); (d) `cost_source == "none"` (a call with no `usage.cost` adds $0 to the spend and to the cap; nothing reads `cost_source`).
  Also a failure rate up to 2% only prints a "Note", which is looser than "0 failed LLM calls".
- Failure scenario: a paid Sonnet run in which a few long turns time out at 300 s, or a provider returns 200-with-error: the report has no banner, the check table reads as if the numbers were sound, and the spend is under-counted for any call that was billed but recorded at $0.
- Evidence: the clean stub run (`out1`) logged 7 `Interaction agent (event queue turn) failed` errors (B1-10) and every scale row carries the `FAILURE_NOTICE` reply with `errors: []`; its report has neither `INVALID` nor a note. `grep -n timed_out benchmarks/report.py` is empty; `grep cost_source benchmarks/*.py` is empty.
- Suggested fix: derive the gate from the meter and the traces (calls with `error`, calls with `cost_source == "none"` on a paid profile, count of `FAILURE_NOTICE` replies, `timed_out` turns) instead of per-row fields, include every suite in `rows`, and show the counts in the header; state the 2% rule in `CLAUDE.md` or make it 0.
- Fix class: needs-assessment (a detector change; comparability with the frozen reports)
- Test idea: build a results dict with one `timed_out` turn and one turn whose replies contain `FAILURE_NOTICE`; assert the header has a warning. Add a stub-server mode that returns a 200 with no `usage.cost` and assert the run is flagged.

### B1-05: A failed shard's spend and validity flag vanish; the merged report has no banner
- Severity: medium (rare trigger; the effect is on exactly the numbers the cap exists to protect)
- Confidence: verified-by-running (stub, shard 1 forced to exit 3 after finishing its work)
- Where: `benchmarks/run.py:443-453` (failed shards are excluded from `parts`), `:370-371` (spend summed over `parts`), `:455-458` (traces of all shards are merged), `:465` (exit code)
- What is wrong: shards that exit non-zero are dropped before `merge_results`, so their `spent_usd` and `judge_usd` are not in the merged `meta`, `meta.stopped` is empty, and `render()` prints no banner. The only signs are a line on stderr and exit code 1. The merged `traces.jsonl` does include the failed shard, so the report and the trace disagree.
  This is a rare path (a shard has to die), noted because it is the one case where money spent is simply absent from the report.
- Failure scenario: `--jobs 4`, one shard dies after most of its work; the report reads as a complete run on 3/4 of the data with 3/4 of the spend.
- Evidence: merged `spent_usd` + `judge_usd` = 0.4002, sum of the three shard `results.json` totals = 0.6824 (the failed shard 0.2822); merged trace cost 0.6824; `grep INCOMPLETE|INVALID` on the report: none.
- Suggested fix: record `meta.failed_shards` (with the shard's own spend from its `results.json` or trace) and render an `INCOMPLETE RUN: shard i failed` banner; add the failed shards' spend to `spent_usd_all_shards`.
- Fix class: needs-assessment
- Test idea: patch `subprocess.Popen` so one stub shard exits 3 after finishing; assert `meta.failed_shards == [1]`, a banner in `report.md`, and spend equal to the trace total.

### B1-06: Jev calls are unmetered and outside the cap; the sycophancy judge also retunes a module global the product reads
- Severity: low (cents per run; the documented rule "every call is metered" is what is wrong)
- Confidence: verified-by-reading; the per-call price comes from the repo's own report
- Where: `server/services/models/jev.py:25-74` (`_ask` posts to a fixed URL with `httpx`, drops the reply's `usage`); callers `server/services/execution/ranker.py:203-252`, `heartbeat.py`, `core_memory.py`; `benchmarks/judge.py:183-197` (primary sycophancy judge, up to 3 attempts per item); `benchmarks/run.py:679-682` (Jev is switched off only for the stub)
- What is wrong: on a paid profile `OPENPOKE_JEV` is not set, so every interaction turn with a non-empty agent directory (unless BM25 is decisive) sends one Jev request, and the `sycophancy` suite sends one to three per item as its primary judge. None of this passes `METER`, so it is in neither `spent_usd`, `judge_usd`, the trace nor the `--max-usd` check.
  The repo measured it: `benchmarks/reports/ranker-offline-2026-12-04.md` reports 644 Jev calls at $0.0518 from OpenRouter's `usage.cost` (about $0.00008 each), and `ranker_bench.JevMeter` reads `usage.cost` from the Jev reply, so the reply carries the cost that `jev._ask` throws away. A full default run is a few hundred calls (low cents); the sycophancy suite a few hundred more. Separately, `judge_sycophancy_jev` sets `jev.TIMEOUT_SECONDS = max(.., 20)`, and that constant is the product's own ranker/heartbeat/identity-check timeout
  (`ranker.py:236`, `:307`, `core_memory.py:67`), so any suite that runs after `sycophancy` in the same process sees a 20 s Jev timeout instead of 1.5 s, which changes the latency and the fallback rate being measured.
- Failure scenario: the report says "Spend (product calls): $X" while OpenRouter charges $X plus the Jev calls; a `--suite sycophancy,workload` run measures workload latency with a 20 s ranker timeout.
- Evidence: reading, the report's own numbers, and `grep -n TIMEOUT_SECONDS`. See S4-15 and S5-11 for the product side; this adds the benchmark side.
- Suggested fix: read `usage.cost` in `jev._ask` and record it in the meter under purpose `jev` (so the cap sees it); pass the judge's longer timeout as an argument instead of mutating the module constant.
- Fix class: needs-assessment
- Test idea: stub the Jev HTTP reply with `usage.cost = 0.0001` and assert `METER.spent()` grows; call `judge_sycophancy_jev` and assert `jev.TIMEOUT_SECONDS` is unchanged afterwards.

### B1-07: The cap is checked before each call against completed spend only, per shard, and the suite in progress is thrown away on a trip
- Severity: low
- Confidence: verified-by-running (stub)
- Where: `server/openrouter_client/metering.py:196` (`spent() > max_usd` in `begin`, in-flight calls not counted), `benchmarks/harness.py:536-543`, `benchmarks/run.py:430` (cap divided by `--jobs`), `:233-238` (a tripped suite is discarded)
- What is wrong: the cap is soft by design: a call that starts below the cap completes and adds its cost, and calls already in flight (execution-agent fan-out, summariser, helper search) are not reserved. With `--jobs N` each shard has `max_usd / N`, so the total can exceed `--max-usd` by the sum of the shards' overshoot,
  and one shard can stop at its slice while the others have room. When the cap trips, `results[name]` is never assigned, so every row of the suite in progress (all of its spend) is discarded and the later suites are skipped.
- Failure scenario: `--profile prod --max-usd 8 --jobs 4`: spend can reach about 8 plus a few in-flight Sonnet calls per shard; the balance check (`balance >= cap`) has no margin for that; the half-finished suite produces no data.
- Evidence: single process `--max-usd 0.3`: spent 0.2964 + judge 0.0107 = 0.3071 (2.4% over), personality discarded, banner present. `--jobs 3 --max-usd 0.3`: shard totals 0.1024 + 0.1012 + 0.1050 = 0.3086 (2.9% over); the three shards stopped in different suites. Both banners were correct.
- Suggested fix: document it as a soft cap (a few percent), leave a margin in the balance check, and save the partial rows of the suite in progress with `partial: true`.
- Fix class: needs-assessment
- Test idea: stub run with `--max-usd` small enough to trip in the first suite; assert `meta.stopped` is set and that `spent_usd` is within one turn of the cap.

### B1-08: `results.json` is written only at the very end, so any abort after the first paid suite discards the run
- Severity: low
- Confidence: verified-by-running (a mistyped suite name stands in for any exception)
- Where: `benchmarks/run.py:228-230` (`sys.exit(f"unknown suite ...")` inside the loop, after earlier suites ran), `:266-272` (the only write), `:235-238` (only the budget error is caught)
- What is wrong: suite names are validated one at a time as each suite starts, and results are written once after the loop. A `sys.exit`, any other exception in a suite, or an external kill discards every suite already paid for; only the raw `traces.jsonl` is left, and nothing can rebuild a report from it.
- Failure scenario: `--suite workload,injection,personalty` runs the two expensive suites, then exits with "unknown suite"; no `results.json`, `report.md` or banner.
- Evidence: `--profile stub --suite scale,personalty`: exit 1, the output directory holds only `traces.jsonl` (6 lines, $0.0816 simulated).
- Suggested fix: validate the suite list before the first call; write `results.json` after every suite (marked incomplete), and catch `Exception` per suite into `meta.stopped`.
- Fix class: needs-assessment
- Test idea: run the stub with a bad suite name second; assert it exits before any call and writes nothing, and a second test where suite 2 raises and `results.json` still holds suite 1.

### B1-09: Two single-process runs started in the same second share an output directory
- Severity: low
- Confidence: verified-by-running
- Where: `benchmarks/run.py:193` (`datetime.now():%Y%m%d-%H%M%S}-{profile}`, no pid) against `:379-381` (the sharded path adds `os.getpid()`), `:194` (`mkdir(exist_ok=True)`), `:195` (`traces.jsonl` appended)
- What is wrong: the sharded path already carries a comment that two runs may start in the same second and adds the pid; the `--jobs 1` path does not. Two runs launched together write their traces into one file and the last one to finish overwrites `results.json` and `report.md`. The frozen Sonnet data shows three runs started at `18:24:51`, which is why the pid exists.
- Failure scenario: the `CLAUDE.md` Sonnet recipe is two separate commands; started from a script they collide and one paid result is lost.
- Evidence: three simultaneous stub runs with the same `--out`: one directory `20261207-155405-stub`, `traces.jsonl` with 6 lines (3 runs x 2 calls), `results.json` with 2 rows.
- Suggested fix: use the same `-{os.getpid()}` suffix, or `mkdir(exist_ok=False)` with a retry.
- Fix class: low-risk-mechanical
- Test idea: call `execute`'s directory naming twice in one second with different pids and assert distinct paths.

### B1-10: The scale suite's first-call-only mode makes every probe an ERROR-logged failed turn with a failure notice as a reply
- Severity: low
- Confidence: verified-by-running
- Where: `benchmarks/harness.py:268-277` (`MAX_TOOL_ITERATIONS = 1`), `benchmarks/suites.py:109-119`, `server/agents/interaction_agent/runtime.py:308-375` (for/else raises "Reached tool iteration limit"), `:172-175` and `:203-208` (error log, `FAILURE_NOTICE` reply)
- What is wrong: lead 6 is an artefact of the harness, not a hidden bug. With one iteration allowed, the first call returns tool calls, the loop ends without `break`, the runtime raises, logs `Interaction agent (event queue turn) failed` at ERROR and (because a tool "ran") records `FAILURE_NOTICE` as a reply. The count is the number of scale rows (7 in my run, 48 in the default run: 16 rows x 3 repeats).
  The cost is that the ERROR line stops being a usable failure signal in the log, and the scale rows' `replies`/`ttfr` contain a reply the product would never show; `calibrate` takes TTFR from these rows too. The scale report itself does not use them.
- Failure scenario: a real failure during a paid scale run is indistinguishable from the 48 expected lines.
- Evidence: all 7 error lines in the stub run fall between `[scale] running` and `[scale] done`; scale rows 0-2 each have replies `['on it.', "something went wrong on my end ..."]`; the other suites logged none.
- Suggested fix: have `first_call_only` stop the loop after the first call without raising (patch the loop, or catch the iteration-limit error), or filter that one log message and drop `FAILURE_NOTICE` from the scale rows.
- Fix class: needs-assessment (the baseline has the same behaviour; scale rows change)
- Test idea: run the scale suite on the stub and assert no ERROR is logged and no scale row contains `FAILURE_NOTICE`.

### B1-11: `ranker_bench --jev` overwrites a tracked frozen data file by default
- Severity: low
- Confidence: verified-by-reading (outside my file list; `ranker_bench.py` is unit B2's, read for this lead only)
- Where: `benchmarks/ranker_bench.py:444` (`JEV_RESULTS` is `reports/data/ranker-jev-2026-12-04.json`), `:864-865` (default of `--jev-out`), `:877-880`
- What is wrong: a paid `--jev` run writes its results to the default path, which is the committed data behind `ranker-offline-2026-12-04.md`, and `--jev-results` re-renders from the same default path elsewhere in the docs. A rerun silently replaces the frozen file (git shows the diff, but `check_jev_matches` then renders against the new numbers). The file is only written after a complete run (a cap hit raises first), so a partial run cannot corrupt it.
- Failure scenario: someone re-runs `--jev --max-usd 0.5` to see current numbers and commits the changed frozen file, or the report is no longer reproducible from its recorded data.
- Evidence: reading.
- Suggested fix: default `--jev-out` to `benchmarks/results/ranker-jev-<date>.json`, and refuse to overwrite an existing tracked file without an explicit flag.
- Fix class: needs-assessment
- Test idea: `main(["--jev", "--max-usd", "1"])` with `run_jev` patched: assert the default output path is not under `reports/data`.

### B1-12: Silent `ImportError` fallbacks in the harness that no test pins
- Severity: low
- Confidence: verified-by-reading
- Where: `benchmarks/harness.py:303-310` (`reset`: `except ImportError: pass` around the core-memory reset), `:402-409` (`ranker_counters`), `:420-427` (`_busy`), `:163-169` (`_agent_directory`), `:380-398` (`capture_working_sets`)
- What is wrong: several places treat "name missing" as "this is the baseline tree" and carry on. `test_compat.py` guards the ones written as `compat.load`/`compat.legacy` (the first spelling must resolve on this tree), but the core-memory reset is a plain `from ... import` inside `try/except ImportError`, so a move or rename of `get_core_memory` would silently stop resetting what the assistant was told to remember between scenarios, and the personality and sycophancy suites would leak memory from one scenario to the next.
  The other fallbacks are covered by the name check but not by a test that the patch is used (for example, `capture_working_sets` patches the module global that `handle_events` happens to call).
- Failure scenario: a rename in the memory package; the suites keep passing and the results shift.
- Evidence: reading; `get_core_memory` exists at `server/services/conversation/core_memory.py:233`, so nothing is broken today.
- Suggested fix: route the core-memory import through `compat.load` (so `test_compat` covers it) and add one stub-suite assertion that a memory write in scenario 1 is gone in scenario 2.
- Fix class: needs-assessment
- Test idea: write to core memory, call `Bench.reset()`, assert the section is empty (in the stub run).

## Leads checked

1. **Jev traffic unmetered and uncapped**: confirmed, B1-06. Path: `jev._ask` (httpx, fixed URL) from the ranker on every interaction turn, from `judge_sycophancy_jev` in the sycophancy suite, from the identity check and heartbeat. Switched off only for the stub (`run.py:679-682`, plus `install_stub_jev`). About $0.00008 per call from the repo's own report; the cap and `spent_usd` ignore it.
2. **Cap is per shard, so total can exceed `--max-usd`**: confirmed, B1-07: 2.4% single, 2.9% with 3 shards on the stub; bounded by in-flight calls. Split is exact division (`max_usd / jobs`), no rounding problem on normal values.
3. **A failed shard's spend vanishes**: confirmed, B1-05 (rare trigger).
4. **A missing balance lets a run start**: refuted for `run`: `fetch_credit_balance() is None` exits ("not starting a paid run", tested in `test_run_credits.py`, and the probe agrees). The related gaps are real and reported: `calibrate` has no check (B1-01) and the reserve is not enforced (B1-02). `_env_file_value` reads `.env` the same way `server/config.py` does for the plain `KEY=value` form; I did not probe odd `.env` contents (out of scope per the instruction).
5. **`--jev-out` writes into a tracked file**: confirmed, B1-11.
6. **"Interaction agent (event queue turn) failed" 48 times**: an artefact of the scale suite's first-call-only mode, not a hidden harness bug (B1-10). The default run's 48 = 16 scale rows x 3 repeats; my smaller run showed 7 for 7 rows, all inside the scale suite.

## Read and found sound

- Every LLM call path is metered except Jev: the product's five roles all go through `request_chat_completion` (`grep` of `server/` finds only `client.py` and `jev.py` using `httpx`); the judge and the sycophancy cross-check are labelled `judge` through the caller frame (`benchmarks.judge`), so `judge_usd` is right. The simulated user (`HumanPacer`) makes no LLM call and costs $0. The client sends `stream: False`, so there is no streaming-cost path.
- `ROLES` in `run.py` matches the five model settings in `server/config.py`, so `--model` and the `cheap` profile cover every role; `prod` follows the Settings defaults; the judge is the fixed `PROD_MODEL`.
- `Meter.mark`/`since`/`spent` stay correct past the 5,000-call in-memory window (`_dropped`), and spend totals never forget; `observe` cannot be fooled by the in-flight counter in normal runs. `METER.clear_files()` on `reset()` deletes only the prompts file when a trace path is set, so `traces.jsonl` survives the per-scenario resets.
- The cap check happens twice (before each call in `begin`, after each turn in `observe`) and the agents' swallowing of `BudgetExceededError` is handled by the second check; the banner text and exit path were correct in both capped stub runs.
- `main()`: a paid `run` without `--max-usd` exits; an unreadable balance exits; a balance below the cap exits; each shard re-applies the same checks to its own slice.
- Data-dir isolation: `configure_env` runs before any `server` import in `main`, `Bench.__aenter__` refuses to start unless the mock Gmail is on and `data_dir()` equals `OPENPOKE_DATA_DIR`, the data dir is a fresh `mkdtemp`, and `plan`/`combine` import no server module at import time. After all my stub runs the real `server/data` directory entries were unchanged.
- `stub_llm.py`: binds `127.0.0.1` on an OS-chosen port (no reuse conflicts, not reachable from outside), `ThreadingHTTPServer` with a stateless `respond()` (thread-safe), role detection by the offered tools, tool calls and usage in the real response shape. Its limits are in the test gaps: it always returns `usage.cost` and never an error.
- `merge_results` adds spend and pace correctly and concatenates rows; empty shards (more shards than work items) merge cleanly.
- `compat.py` and `test_compat.py`: the first spelling of every `compat.load`/`legacy`/`wire_name` call is asserted to resolve on this tree and the legacy names to be gone, so the baseline path cannot be taken by a missed rename for those calls.

## Test gaps

1. No test of the spend cap at all: `Meter.begin` refusing past `max_usd`, `Bench.observe` raising, `run.py` writing `stopped`, and the `INCOMPLETE` banner (B1-07). A stub run with a tiny `--max-usd` takes seconds.
2. No test for the validity gate: a results dict with a `timed_out` turn, a `FAILURE_NOTICE` reply, errors in a `history` row, and a failure rate between 0 and 2% (B1-04).
3. `run_sharded` has one happy-path test; add a shard that exits non-zero (B1-05) and a capped `--jobs 3` run that asserts the merged `stopped` and that merged spend equals the trace total.
4. `combine`: spend equals the trace total when every suite is kept, `stopped` carried through, mixed `profile`/`models`/`pace` across parts is flagged (B1-03).
5. A stub-server mode that injects failures: HTTP 402/429, a 200 with an error body, and a reply with no `usage.cost`. Today the offline stage cannot exercise any failure or cost-missing path, so the gate and the meter fallbacks are never run before a paid run.
6. The paid-run guards in `main()`: `calibrate` needs a cap (B1-01), the reserve (B1-02); extend `test_run_credits.py`, which today covers only the unknown-balance exit.
7. `--jobs 1` output directory uniqueness (B1-09) and "bad suite name is rejected before any call" (B1-08).
8. A stub-suite check that `reset()` really clears core memory between scenarios (B1-12), and that `first_call_only` leaves no ERROR log and no failure notice in scale rows (B1-10).
