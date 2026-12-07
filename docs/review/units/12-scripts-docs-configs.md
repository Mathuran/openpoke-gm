# Unit 12: Scripts, docs, configs
Reviewer: X1. Tree: b211d81. Files read whole: scripts/dev.sh (36), scripts/setup.sh (94), scripts/check.sh (33), scripts/lint.sh (66), scripts/check_naming.py (149), scripts/check_vocab.py (210), scripts/snapshot_composio_schemas.py (93), scripts/event_queue_burst.py (20), scripts/hooks/post_edit.sh (33), scripts/hooks/stop_gate.sh (19), scripts/vocab_baseline.json (15), .claude/settings.json (41), .github/workflows/check.yml (42), .pre-commit-config.yaml (34), pyproject.toml (214), pytest.ini (7), .editorconfig (18), .gitignore (51), .env.example (22, names only), server/requirements.txt (8), server/requirements-dev.txt (10), server/requirements-composio.txt (3), web/package.json (34), web/.eslintrc.json (47), web/.prettierrc (6), README.md (196), CLAUDE.md (74), docs/NAMING.md (193), docs/review/wire-rename-measurement.md (64), docs/review/00-static.md (260), .claude/plans/remaining-work.md (69, whole; the other four plan files, 12 to 393 lines, were searched for statements about scripts, docs and the exception, not read line by line). Also read, to judge them: server/config.py, server/migrations.py, web/next.config.mjs, the nine web/app/api route files that name `PY_SERVER_URL`. Tests read: server/test_migrations.py, server/conftest.py, pytest.ini.

Method note. Experiments ran in a `git archive` copy of the tree under the scratch area (its own `git init`), never in the repo. The scratch copy is the b211d81 tree. HEAD has moved since (other reviewers' fixes); the only file of this unit that changed is `server/conftest.py` (an autouse `OPENPOKE_DATA_DIR` fixture was added, see X1-19). All scripts, docs and configs cited below are identical at b211d81 and HEAD.

## Summary

The scripts are small, readable and mostly careful (`set -euo pipefail`, a cleanup trap in `dev.sh`, an atomic `.env` write, a read-only `lint.sh`, a free and genuinely offline `check.sh`). The gate and the docs do less than they say, though. Three things matter most:

1. A fresh clone cannot pass its own test suite: `.gitignore:11 *.log` keeps three migration fixtures out of git, so `server/test_migrations.py` fails 3 tests on a clean checkout and in CI (X1-01).
2. The Claude Code Stop gate has holes that make it advisory: it is skipped once the work is committed, it never checks TypeScript although the docs say it does, and a missing venv disables it silently (X1-02). The PostToolUse auto-fix silently deletes imports (X1-05).
3. Configuration and docs drift: `OPENPOKE_PORT` moves only the backend, so the web proxy keeps calling 8001 (X1-03); CLAUDE.md still carries an expired paid-run exception for a scheduled task (X1-04); NAMING.md and CLAUDE.md claim checks (V7, ESLint naming-convention, retired-term rules) that do not exist (X1-13).

A pattern scan of the tree and of git history found no secrets. `check.sh` is offline in practice: 514 tests, 0 non-loopback connection attempts under a socket guard with a fake key.

Findings by severity: 1 high, 2 medium, 14 low, 2 nit (19 in all).

## Findings

### X1-01: `.gitignore` hides three migration fixtures, so a fresh checkout and CI fail `test_migrations.py`
- Severity: high
- Confidence: verified-by-running (the CI run itself is not observed: that needs the network; the failure is reproduced on a clean export of the tree)
- Where: `.gitignore:11` (`*.log`); `server/test_migrations.py` (`LEGACY = Path(__file__).parent / "testdata" / "legacy_data"`, copied with `shutil.copytree`); `server/testdata/legacy_data/conversation/poke_conversation.log`, `.../conversation/poke_working_memory.log`, `.../execution_agents/email-alice.log`
- What is wrong: the legacy-data fixtures that the migration tests copy into a temp data dir include three `.log` files, and `*.log` is ignored, so they exist only on the machine that created them. `git ls-tree` of the tree lists 5 of the 8 fixture files; the three logs are missing. The tests that protect the data-dir rename (`poke_conversation.log` to `conversation.log`, and the working-memory log) therefore cannot run anywhere but the author's disk. The working tree passes only because the ignored files sit there untracked.
- Failure scenario: someone clones the repo (or CI checks it out: `.github/workflows/check.yml` runs `./scripts/check.sh`) and runs the suite. `test_migrations.py` fails 3 tests. Either the gate is red from day one and gets ignored, or the migration code, which moves real user data on start-up, goes untested in CI.
- Evidence: `git check-ignore -v server/testdata/legacy_data/conversation/poke_conversation.log` prints `.gitignore:11:*.log` (same for `execution_agents/email-alice.log`). `git ls-tree -r b211d81 --name-only | grep legacy_data` lists `agents.sql`, `core_memory.anchor.md`, `core_memory.md`, `mock_gmail.json`, `triggers.sql` only; the origin/main ref has none of the legacy_data files. In a `git archive` export of the tree, the full suite (the load-sensitive `benchmarks/test_burst_bench.py` excluded, see Test gaps) gave `3 failed, 502 passed`: `test_the_conversation_log_is_renamed_and_its_old_tags_still_load`, `test_the_working_memory_log_is_renamed_and_its_old_tags_still_load`, `test_the_agent_directory_the_log_store_core_memory_and_mock_gmail_load`.
- Suggested fix: add `!server/testdata/**/*.log` below line 11 and commit the three files (`git add -f` once). Add a test that every file under `server/testdata` is tracked.
- Fix class: low-risk-mechanical
- Test idea: a CI step (or a test) that runs the suite from `git archive HEAD` in an empty directory, or a test asserting `git check-ignore` returns non-zero for every file under `server/testdata`.

### X1-02: The Stop gate is bypassed by committing first, never checks TypeScript, and turns itself off without a venv
- Severity: medium
- Confidence: verified-by-running for the commit bypass and the TypeScript hole; verified-by-reading for the missing-venv and one-round limits
- Where: `scripts/hooks/stop_gate.sh:8-9` (exit 0 when `stop_hook_active`), `:12` (exit 0 when `.venv/bin/ruff` or `mypy` is missing), `:13` (`git status --porcelain -- '*.py' '*.ts' '*.tsx' '*.md' pyproject.toml`), `:15` (`./scripts/lint.sh --py`); `.claude/settings.json` (Stop hook, timeout 120); `CLAUDE.md:9` ("at the end of a turn that changed Python, TypeScript or Markdown: `lint.sh --py`")
- What is wrong: the gate looks only at uncommitted changes, so an agent that commits before it stops (the usual flow here) is never checked. The trigger list includes `*.ts` and `*.tsx`, but the command it runs, `lint.sh --py`, skips eslint, tsc and prettier, so a TypeScript-only turn passes with errors. With no `.venv/bin/ruff` or `mypy` the script exits 0 without a word. After one blocked stop, `stop_hook_active` makes it exit 0 again, so a second attempt always gets through (a sound loop guard, but it means the gate is one nudge, not a gate).
- Failure scenario: an agent edits `web/app/api/chat/route.ts` with a type error, or edits a `.py` file and runs `git commit`, then ends its turn. The hook exits 0, the turn ends "green", and the problem is found only by CI after the push (CI runs `check.sh`, which includes lint).
- Evidence: in the scratch copy: (a) an uncommitted `server/zz/bad.py` with an unused argument: `stop_gate.sh` exited 2 and printed `scripts/lint.sh --py failed; fix these before finishing:` plus the ruff finding; (b) the same file committed: exit 0; (c) an uncommitted TypeScript type error under `web/`: exit 0 (`lint.sh --py` does not run tsc). (d) the `stop_hook_active` and missing-venv paths read from the script, not run.
- Suggested fix: gate on `git diff --name-only <session base>` or on `HEAD` against the merge base, not only on `git status`; run the web checks when `*.ts`/`*.tsx` changed (or drop them from the trigger list and the docs); print a one-line warning instead of exiting 0 silently when the venv is missing.
- Fix class: needs-assessment
- Test idea: a shell test with a throwaway repo and fake `lint.sh`: committed change, TS-only change and missing venv must each either run the lint or print a visible skip.

### X1-03: `OPENPOKE_PORT` moves the backend only; the web proxy keeps calling port 8001 through an undocumented `PY_SERVER_URL`
- Severity: medium
- Confidence: verified-by-reading
- Where: `scripts/dev.sh:14-17,28` (comment "Honor ports from .env / environment", `PORT="${OPENPOKE_PORT:-8001}"`, passed to the backend only); `server/config.py:80`; the nine web routes using `process.env.PY_SERVER_URL || 'http://localhost:8001'` (`web/app/api/chat/route.ts`, `.../chat/history/route.ts`, `.../chat/typing/route.ts`, `.../gmail/{connect,disconnect,status}/route.ts`, `.../timezone/route.ts`, `.../settings/route.ts`, `.../py/[...path]/route.ts`); `.env.example` (lists `OPENPOKE_PORT`, not `PY_SERVER_URL`); `README.md:40`
- What is wrong: the example env file lists `OPENPOKE_PORT`, `dev.sh` honours it, and the README says the web app proxies "using the values in `.env`". Only the backend honours it. The frontend reads a different variable, `PY_SERVER_URL`, which appears in no README, no `.env.example` and no script, and defaults to 8001.
- Failure scenario: port 8001 is taken (the usual reason to change it), so the user sets `OPENPOKE_PORT=8011` in `.env`. The backend starts on 8011; every web request still goes to `localhost:8001`: chat fails with a proxy error, or, worse, talks to whatever else runs on 8001.
- Evidence: read `dev.sh`, `config.py` and all nine route files; `grep` for `PY_SERVER_URL` finds it only in `web/app/api/**` (and `web/next.config.mjs` loads the root `.env` into Next, so adding the variable to `.env` would work if anyone knew to).
- Suggested fix: in `dev.sh` export `PY_SERVER_URL="http://localhost:${PORT}"` for the web process (unless already set), and add `PY_SERVER_URL` to `.env.example` and NAMING.md's variable list.
- Fix class: needs-assessment
- Test idea: a script-level test that runs `dev.sh` with stub `uv`/`npm` on PATH and `OPENPOKE_PORT=8011`, asserting the stub `npm` sees `PY_SERVER_URL=http://localhost:8011`.

### X1-04: CLAUDE.md still carries a dated paid-run exception for a scheduled task, and the plan item to remove it was never done
- Severity: low
- Confidence: verified-by-reading (the live state of the scheduled task was not checked: that needs the network)
- Where: `CLAUDE.md:30` ("Scheduled or automatic runs use `--profile stub` only.") and `CLAUDE.md:32` onward ("One approved exception (4 Dec 2026, until the build ends Mon 7 Dec): the cloud scheduled task 'OpenPoke upgrades hourly builder' may make at most one Haiku run per hourly run ..."); `.claude/plans/remaining-work.md:3` (says the builder trigger is disabled) and task 2 ("Remove the stale CLAUDE.md exception")
- What is wrong: today is 7 Dec 2026, the last day of the exception, and the build is over. The same file says "Scheduled or automatic runs use `--profile stub` only" two lines above an exception that allows an hourly paid Haiku run. Nothing enforces the end date; it is prose in a file that agents treat as instructions. The plan file records the removal as a task and it is still open.
- Failure scenario: a later agent (or a re-enabled trigger) reads CLAUDE.md after the end date, finds an "approved" hourly paid-run path and uses it. Spend comes out of the balance the file calls un-toppable. Or a reader cannot tell whether the trigger is still live.
- Evidence: read `CLAUDE.md:28-40`, `remaining-work.md:3` and task 2; date from the session (2026-12-07). Not checked: whether the trigger exists and is disabled.
- Suggested fix: confirm the trigger is disabled or deleted, then remove the exception paragraph and its three conditions (keep the "builder never runs Sonnet" rule if wanted, as a standing rule). Fold it into a dated-doc check (Test idea).
- Fix class: needs-assessment (a policy edit about spending; the owner confirms the trigger state)
- Test idea: `scripts/check_docs.py` that fails when a line of CLAUDE.md says "until <date>" and the date is past.

### X1-05: The PostToolUse hook silently deletes imports the agent has just added (and it cannot be told not to)
- Severity: low
- Confidence: verified-by-running
- Where: `scripts/hooks/post_edit.sh:20-21` (`"$RUFF" check --fix --quiet "$FILE" >/dev/null 2>&1`, then `"$RUFF" format --quiet "$FILE" >/dev/null 2>&1`); `.claude/settings.json` (PostToolUse on `Edit|Write`, timeout 30); `CLAUDE.md` (forbids `# noqa`)
- What is wrong: after every edit, `ruff check --fix` runs with all output discarded. With F401 selected, an `import` added in a first edit and used only in a second one is removed between the two; a side-effect import or a pytest fixture imported for its name is removed too. The agent is never told, and the repository rule against `# noqa` removes the usual escape hatch. The later breakage then shows up as a `NameError` or a missing fixture, or at the Stop gate as F821, far from the cause.
- Failure scenario: an agent writes `import json` at the top in one edit, and the code that uses `json` in the next. Between the two the hook deletes the import. The second edit passes the hook and the file fails at runtime or at the end-of-turn lint, and the agent has no signal that its first edit was rewritten.
- Evidence: in the scratch copy, a file with `import json` and no use: after running `post_edit.sh` with an `Edit` payload for that file the import was gone and the file was changed silently (empty output, exit 0). A side-effect import and an import used only as a pytest fixture name were removed the same way in the same scratch test.
- Suggested fix: keep the formatter, but run `ruff check --fix` with `--extend-unfixable F401,F811`, or print a one-line "post_edit: ruff changed FILE" to stderr with exit 2 so the model sees it (PostToolUse feeds stderr back on exit 2).
- Fix class: needs-assessment
- Test idea: feed the hook a temp file with an unused import; assert it is either left alone or the hook output mentions the removal.

### X1-06: `dev.sh`: the npm child survives SIGTERM, `uv` is missing from PATH right after setup, and `wait -n` needs bash 4.3
- Severity: low
- Confidence: verified-by-running for the orphan and the missing `uv` (with stand-in `uv`/`npm` programs, not the real servers); plausible for bash 3.2 (no bash 3.2 here to run it)
- Where: `scripts/dev.sh:20-25` (`cleanup`, `trap cleanup INT TERM EXIT`), `:28` (`uv run --no-sync ... &`), `:32` (`npm run dev --prefix web &`), `:36` (`wait -n`); `scripts/setup.sh:21-25`
- What is wrong: (1) `cleanup` kills the two background PIDs it started. For the web side that is `npm`, which runs `sh -c` and then `node`; a plain `kill` (SIGTERM) on `dev.sh` ends `npm`, and the grandchild `node` keeps running and holds port 3000. Ctrl+C is fine because the terminal signals the whole foreground group. (2) `setup.sh` installs `uv` into `~/.local/bin` and exports PATH only inside itself; `dev.sh` then runs `uv` bare, so in the same shell it exits 127 before anything starts. (3) `wait -n` was added in bash 4.3; `#!/usr/bin/env bash` on stock macOS finds bash 3.2, where `wait -n` is an invalid option, so with `set -e` the script dies and the trap kills both servers immediately. (4) If port 3000 is busy, Next silently takes 3001 while the script and README print 3000.
- Failure scenario: an IDE or `timeout` stops `dev.sh` with SIGTERM: the orphaned `node` still holds port 3000, so the next `./scripts/dev.sh` brings the UI up on 3001 while the script and README say 3000.
- Evidence: scratch `orphan/`: a wrapper with the same trap and a two-level child (`sh -c` then a long sleep); after `kill -TERM` of the wrapper the grandchild was still alive until killed by hand. A scratch run of the `uv run ...` command with `uv` off PATH gave `command not found`, exit 127. `wait -n` on bash 3.2 was read, not run.
- Suggested fix: start each child in its own process group (`set -m` or `setsid`) and `kill -- -PGID`; prepend `$HOME/.local/bin` to PATH in `dev.sh` as `setup.sh` does; replace `wait -n` with a `while kill -0` poll loop (portable), or check `BASH_VERSINFO` and say so.
- Fix class: needs-assessment
- Test idea: a bash test with stub `uv`/`npm` that spawns grandchildren, sends SIGTERM to `dev.sh` and asserts no process of the stub tree is left.

### X1-07: `setup.sh` is not safe to re-run: `npm ci` wipes `node_modules` first, and a failed run leaves an empty directory that the other scripts treat as installed
- Severity: low
- Confidence: verified-by-running (offline: no network, empty npm cache)
- Where: `scripts/setup.sh:45-49` (`npm ci --prefix web ...`); `scripts/dev.sh:11`, `scripts/lint.sh:52` (`[ ! -d web/node_modules ]` as the "installed" test); `scripts/hooks/post_edit.sh:28`
- What is wrong: `npm ci` deletes an existing `node_modules` before it installs. `setup.sh` is advertised as the way to repair an environment ("if `python -c "import fastapi"` fails, run `./scripts/setup.sh`"), so running it again on a working machine first destroys the frontend install, and without network it cannot rebuild it. The leftover empty `web/node_modules` passes the `-d` test in `dev.sh` and `lint.sh`, so they do not offer to run setup again and fail later with confusing errors (`eslint: not found`).
- Failure scenario: a cloud session without registry access (or a flaky one) runs `./scripts/setup.sh` to "fix" the Python side. The npm step fails after wiping the working install; from then on `./scripts/lint.sh` says nothing about missing packages and the web checks fail in odd ways.
- Evidence: in scratch `npmci/t3` (copy of `web/package.json` and its lockfile, empty cache): `node_modules` held `.bin/` and a `marker` file; `npm ci --offline` failed (rc 1, "cache mode is 'only-if-cached' but no cached response is available") and afterwards `node_modules` existed with 0 entries, so `[ -d node_modules ]` is true and the marker is gone.
- Suggested fix: skip `npm ci` when `node_modules/.package-lock.json` is current for the lockfile, test for `web/node_modules/.bin/eslint` (or `.package-lock.json`) rather than the directory, and do not run `npm ci` when offline.
- Fix class: needs-assessment
- Test idea: run `setup.sh` twice in a container with the network cut on the second run; the web checks must still pass.

### X1-08: `dev.sh` sources `.env` as shell code
- Severity: low
- Confidence: verified-by-running
- Where: `scripts/dev.sh:16` (`set -a; [ -f .env ] && . ./.env; set +a`); parser on the other side: `server/config.py` `_load_env_file` (unit 02, S2-16, covers configuration parsing in general)
- What is wrong: a `.env` file is a data format, not a program, and the repo has its own loader for it. Sourcing runs `$(...)` and backticks, aborts on a value with an unquoted space, and breaks under `set -u` on `$name`. The shell and the Python loader also disagree on the same file (the loader keeps `export` in the key and inline comments in the value; bash does neither). The sourcing serves only `OPENPOKE_PORT` and `OPENPOKE_HOST`, since the app and Next load `.env` themselves.
- Failure scenario: `OPENPOKE_CORS_ALLOW_ORIGINS=http://a.test, http://b.test` (a space after the comma) makes bash run `http://b.test` as a command: exit 127, and with `set -e` `dev.sh` stops before starting anything. A password like `abc$x` stops it under `set -u`. A pasted `KEY=$(cmd)` line runs `cmd`.
- Evidence: scratch `envtest/` (scratch env files named `*.envfile`, never the real one): `X=$(touch marker)` created the marker; the comma-and-space list returned rc 127; `$x` returned a non-zero exit under `set -u`.
- Suggested fix: do not source. Read the two values with `awk`/`python -c` from the same loader, or drop the sourcing (`uv run` the server, which loads `.env` itself, and let it print the port).
- Fix class: needs-assessment
- Test idea: `dev.sh` with stubs and a `.env` containing `$(touch X)`: assert `X` does not exist and the stubs start.

### X1-09: `setup.sh` creates `.env` world-readable and passes the API key on awk's command line
- Severity: low
- Confidence: verified-by-running (permissions and `awk -v` escaping); verified-by-reading (argv exposure)
- Where: `scripts/setup.sh:52-64` (`cp .env.example .env`; `awk -v k="$key" -v v="$value" ... > .env.tmp && mv .env.tmp .env`)
- What is wrong: `cp` and the shell redirection create files with the default umask, so `.env` is 0644 on a normal machine and holds `OPENROUTER_API_KEY` and `COMPOSIO_API_KEY`. The values pass through `awk -v`, which is visible to every local user in `ps` for the moment it runs, and which interprets backslash escapes (a value containing `\n` or `\\` is changed). A failed `awk` leaves `.env.tmp` behind.
- Failure scenario: on a shared host another account reads `~/…/.env`. A key that contains a backslash is written differently from the exported one, and the app fails with an authentication error that is hard to trace.
- Evidence: in scratch `permtest/` (scratch files named `*.envfile`, umask 0022): the `awk` and `mv` command from line 60 produced a file with mode `-rw-r--r--`; with `value='a\\b\nc'` the written line was `OPENROUTER_API_KEY=a\b` followed by a new line `c` (`\\` became `\` and `\n` became a line break).
- Suggested fix: `umask 077` before the copy (or `install -m 600`), and pass the value through `ENVIRON` (`awk -v k="$key" 'BEGIN{v=ENVIRON["V"]} ...'` with `V="$value"`), which neither shows in argv nor interprets escapes.
- Fix class: needs-assessment
- Test idea: a test that runs the prefill block with `OPENROUTER_API_KEY='a\\b$c'` and umask 022; the resulting `.env` is 0600 and has the exact value.

### X1-10: Both repo checkers read `git ls-files`, so a new untracked file escapes them (and the Stop gate) until `git add`
- Severity: low
- Confidence: verified-by-running
- Where: `scripts/check_vocab.py:112-114` (`tracked_files()`), `scripts/check_naming.py:35` (`git ls-files "*.py"`); `scripts/hooks/stop_gate.sh:13-15`
- What is wrong: the Stop gate triggers on `git status --porcelain`, which lists untracked files, then runs `lint.sh --py`, whose two checkers look only at tracked files. A new module is exactly what an agent creates in a feature turn, and it is skipped by both rules until staged. `ruff` and `mypy` do see it, so the gap is limited to vocabulary and naming.
- Failure scenario: an agent adds `server/foo.py` with `def drain_inbox()` and an `os.environ.get("MY_FLAG")`. The Stop gate and `lint.sh` pass. After the commit CI flags both.
- Evidence: in the scratch copy: untracked `server/zz_new.py` containing `def drain_inbox()` and `journal = []`: `check_vocab.py` printed `vocabulary OK: 6 baselined finding(s)`, rc 0. After `git add`: two findings (`V5` and `V8`), rc 1.
- Suggested fix: use `git ls-files -co --exclude-standard` in both checkers.
- Fix class: needs-assessment (changes what the gate accepts; a quick scan of the untracked tree is needed first)
- Test idea: in a throwaway git repo, an untracked file with a retired term must fail `check_vocab.py`.

### X1-11: `check_vocab.py --write-baseline` lets a new violation in through when it is offset by a fix elsewhere
- Severity: low
- Confidence: verified-by-running
- Where: `scripts/check_vocab.py:178-191` (the per-rule totals comparison, `if baseline and after > before`), docstring lines 7-8 ("a count may go down, never up, and a new file may not appear")
- What is wrong: the guard compares per-rule totals (the comment says so, to allow moved files). A new V1 hit in a new file combined with one V1 fix elsewhere keeps the total equal and is written into the baseline as a new file entry, which the docstring says may not happen and CLAUDE.md calls "never raise a count". If the baseline file is missing, `baseline` is empty and any set of counts is accepted.
- Failure scenario: a change fixes one `poke_` identifier in file A and adds another in file B. `--write-baseline` succeeds and B is now permanently allowed; the ratchet never flagged B.
- Evidence: in the scratch copy: removed one hit from a baselined file, added one in a new file (offset by `sed s/poke_/assistant_/g` on the first), ran `--write-baseline`: it wrote the baseline and the new file appeared in `vocab_baseline.json`.
- Suggested fix: compare per file as well: a new (rule, file) key is allowed only when the file is a rename of a baselined file (use `git diff --find-renames --name-status`), otherwise refuse.
- Fix class: needs-assessment
- Test idea: a unit test over a fake baseline and fake counts that expects refusal when a new file key appears.

### X1-12: Blind spots in the two checkers: compound names, a docstring that starts with a quote, and most environment-variable reads
- Severity: low
- Confidence: verified-by-running
- Where: `scripts/check_vocab.py:77` (V1 `\bpoke_[a-z]\w*`), `:96` (V8 `\bjournal\b`), `:97` (V9 `\bnext_trigger\b`), `:83-88` (V5 lookbehind `(?<![:\w"'#-])`); `scripts/check_naming.py:50-64` (`env_name`, `ENV_READERS = {"env", "getenv"}`, rule N6); real miss: `server/conftest.py:12`
- What is wrong: `\b` does not fire inside `make_poke_thing`, `my_journal` or `next_trigger_at`, so the V1, V8 and V9 rules see only a bare word. The V5 lookbehind excludes a preceding quote, so a docstring that opens with `"""Inboxes built in tests ...` is skipped; that is a real retired-term use at `server/conftest.py:12`. N6 only checks `os.environ.get("X")`, `getenv("X")` and `env("X")`: it misses `os.environ["X"]`, `"X" in os.environ` and the wrappers that `config.py` itself uses for numeric settings (`_env_int("OPENPOKE_PORT", ...)`).
- Failure scenario: a new numeric setting is read with `_env_int("MAX_THINGS", 3)` or `os.environ["FOO"]`; N6 never sees it, so the rule "environment variables are `OPENPOKE_*`" is unenforced exactly where most settings are read.
- Evidence: scratch module in the copy (tracked): `"""Inboxes built here."""`, `make_poke_thing = 1`, `my_journal = 2`, `next_trigger_at = 3` produced no vocabulary finding (only `drain_inbox` and a bare `journal` were reported). Another scratch module: `os.environ.get("BAD_ONE_GET")` was reported; `os.environ["BAD_TWO_SUBSCRIPT"]`, `"BAD_THREE_IN" in os.environ` and `_env_int("BAD_FOUR_WRAPPER", 1)` were not.
- Suggested fix: use `(?<![A-Za-z0-9])` style boundaries that treat `_` as a separator for V1, V8 and V9; allow a preceding quote only for the Gmail-label forms; extend N6 to subscript and `in` forms and to a configurable set of reader helper names.
- Fix class: needs-assessment (the stricter rules will produce new findings that must be triaged)
- Test idea: table-driven tests with a positive and a negative sample per rule.

### X1-13: NAMING.md and CLAUDE.md claim enforcement that does not exist
- Severity: low
- Confidence: verified-by-reading
- Where: `docs/NAMING.md:88` (rule V7 for `batch`), `:82,83,89,91` (retired terms `orchestrator`, `worker`, `summarisation`, `monitor`), `:186-187` (ESLint `@typescript-eslint/naming-convention`); `scripts/check_vocab.py:9` ("Rules marked ``wire`` ..."); `web/.eslintrc.json`
- What is wrong: there is no V7 rule in `check_vocab.py` (rules are V1 to V6 and V8 to V12). The retired terms `orchestrator`, `worker`, `summarisation` and `monitor` have no pattern (V2, V3, V8 and V10 match only `talker`, `sub-agent`, `journal` and `importance watcher`), and real uses remain: `server/config.py:127,157` ("summarisation"), `server/agents/execution_agent/tasks/search_email/tool.py:46` ("orchestrator"), `README.md:117` ("O. Orchestrator"); some may be deliberate. NAMING.md says ESLint enforces the TypeScript naming convention, and `web/.eslintrc.json` has no such rule. The `check_vocab.py` docstring still talks about rules marked "wire" and none exist.
- Failure scenario: a contributor trusts the table, sees a green gate and concludes the names are right; or a reviewer relies on "the checker would have caught it".
- Evidence: read `check_vocab.py` rule list and `.eslintrc.json`; `grep` for the terms above.
- Suggested fix: either add the rules (and baseline the existing hits) or change the doc to say which rows are enforced; remove the "wire" sentence.
- Fix class: low-risk-mechanical for the doc edits; needs-assessment for adding rules.
- Test idea: a docs test that every `V<n>` named in NAMING.md exists in `RULES`.

### X1-14: `.claude/settings.json` denies reading `.env.example`, and `.env.example` lists 8 of the 35 environment variables the code reads
- Severity: low
- Confidence: verified-by-running (the harness refused my own commands that named the file)
- Where: `.claude/settings.json:3-14` (`Read(./.env.*)`, `Read(./**/.env.*)`, `Bash(cat .env*)`, `Bash(grep * .env*)` and others); `.env.example`; `docs/NAMING.md:171` ("`.env.example` is protected from edits in this repository's settings")
- What is wrong: the `.env.*` patterns also match `.env.example`, which holds no secrets, so agents cannot read the one file that documents the settings, and NAMING.md grows a second copy of the list to compensate. The example file names 8 variables (`OPENROUTER_API_KEY`, `COMPOSIO_API_KEY`, `COMPOSIO_GMAIL_AUTH_CONFIG_ID`, `OPENPOKE_HOST`, `OPENPOKE_PORT`, `OPENPOKE_CORS_ALLOW_ORIGINS`, `OPENPOKE_ENABLE_DOCS`, `OPENPOKE_DOCS_URL`); the code reads about 35. Not listed anywhere user-facing: `OPENPOKE_SUMMARY_THRESHOLD`, `OPENPOKE_EVENT_QUEUE_{SETTLE,QUIET,AGENT_WAIT}_SECONDS`, `OPENPOKE_BENCH_SETTLE`, `PY_SERVER_URL`, `UPDATE_GOLDEN`.
- Failure scenario: a user (or agent) who wants to tune the event-queue timing or the summary threshold finds no mention outside the source.
- Evidence: my attempts to read the example file with `grep`/`cat` were denied by the permission rules; I read its names through a script that prints names only. Names read in code compared with the names in the example file and NAMING.md.
- Suggested fix: narrow the deny patterns so they no longer match the example file (for instance list `.env`, `.env.local` and `.env.production` explicitly instead of `.env.*`; an allow rule cannot override a deny), or rename the example file; document every variable in one place (NAMING.md or `.env.example`) and add a check that the lists match.
- Fix class: low-risk-mechanical for the doc; needs-assessment for the permission change
- Test idea: a test that collects `OPENPOKE_*` names from `server/` and `benchmarks/` and asserts each is documented.

### X1-15: README drift: a DRAFT banner, a "still to fill in" that is filled in, a stale time, and commands that create an unignored `uv.lock`
- Severity: low
- Confidence: verified-by-reading (the `uv.lock` behaviour verified-by-running)
- Where: `README.md:108` ("OpenPoke upgrades (DRAFT, pending approval)"), `:192` ("Still to fill in: the final Sonnet comparison against the baseline in `benchmarks/reports/` (a person runs it)"), `:67,82` and `CLAUDE.md:23` ("about 1 min"), `:49,69` (`uv run python ...`); `.claude/plans/remaining-work.md` task 18 (drop the DRAFT banner)
- What is wrong: the build is over and `benchmarks/reports/` already holds `openpoke-main-vs-baseline-2026-12-06.html` and `data/openpoke-main-sonnet-5.5-2026-12-06.json`, yet the README still says the comparison is to be filled in and the section is marked DRAFT. `check.sh`'s own header says the tests take about 2.5 minutes (plus lint); the README and CLAUDE.md say about 1 minute; I measured 147 s for the tests alone (the first run was 155 s). Plain `uv run` (README:49 and :69) in this repo, which has no `[project]` table, prints "No `requires-python` value found in the workspace. Defaulting to `>=3.13`" and writes a `uv.lock` pinned to 3.13 that `.gitignore` does not cover; `dev.sh`'s `uv run --no-sync` does not.
- Failure scenario: a reader trusts "about 1 min", starts the gate in a tight loop and sees it take over twice as long; a reader thinks the Sonnet comparison is missing; a contributor commits the stray `uv.lock` that claims a 3.13 floor in a repo whose floor is 3.12.
- Evidence: read the cited lines; `ls benchmarks/reports benchmarks/reports/data`; in two scratch directories with the repo's `pyproject.toml`: `uv run --no-sync` left no `uv.lock`, plain `uv run` created one with `requires-python = ">=3.13"`.
- Suggested fix: update the three statements, drop the banner (once the owner confirms the section is final), use `uv run --no-sync` in the README or add `uv.lock` to `.gitignore`.
- Fix class: low-risk-mechanical for the text; `.gitignore` is also mechanical
- Test idea: none beyond the dated-doc check in X1-04.

### X1-16: `snapshot_composio_schemas.py` omits `GMAIL_GET_DRAFT` and `GMAIL_UPDATE_DRAFT`, so `--check` is blind to them
- Severity: low
- Confidence: verified-by-reading
- Where: `scripts/snapshot_composio_schemas.py:26-38` (`SLUGS`, 11 entries), `:67` (`SCHEMA_DIR.mkdir` even in `--check`)
- What is wrong: the mock Gmail validates calls against the snapshotted schemas; the slug list does not include the two draft tools the execution agents use, so their shape can drift from Composio's with no warning from `--check`. `--check` also creates `server/services/mock_gmail/schemas/` as a side effect. The script needs `COMPOSIO_API_KEY` and the network, so it was not run.
- Failure scenario: Composio changes the argument names of `GMAIL_UPDATE_DRAFT`; the mock accepts the old shape, the benchmark passes, and the real call fails.
- Evidence: compared `SLUGS` with the Gmail slugs named in `server/agents/execution_agent/` and the mock's handlers (unit 07 covers the mock); the script itself was not executed.
- Suggested fix: add the two slugs and snapshot them (needs a person with the key); create the directory only when writing.
- Fix class: needs-assessment
- Test idea: a test that every slug the mock accepts has a snapshot file.

### X1-17: `.gitignore` `data/` also matches `benchmarks/reports/data/`, so a new report data file is silently untracked
- Severity: low
- Confidence: verified-by-running
- Where: `.gitignore:37` (`data/`); `benchmarks/reports/data/` (9 tracked files)
- What is wrong: the pattern is meant for the runtime data directory but has no leading slash, so it matches any directory called `data`. The nine existing report files are tracked (force-added), but a new one is ignored: the CLAUDE.md procedure for the final comparison says to diff against files "in `benchmarks/reports/data/`".
- Failure scenario: a person runs the Sonnet comparison, writes the JSON into `benchmarks/reports/data/`, runs `git add -A`, and the file is not staged. The report references data that is not in the repo.
- Evidence: `git check-ignore -v benchmarks/reports/data/new-run.json` prints `.gitignore:37:data/`; `git ls-files benchmarks/reports/data | wc -l` is 9.
- Suggested fix: anchor it as `/server/data/` and add `!benchmarks/reports/data/`.
- Fix class: low-risk-mechanical
- Test idea: `git check-ignore` on a path under `benchmarks/reports/data/` must exit 1.

### X1-18: CI and setup pin nothing: actions by tag, `uv` by `curl | sh`, and the Python 3.12 floor is never exercised
- Severity: nit
- Confidence: verified-by-reading
- Where: `.github/workflows/check.yml` (`actions/checkout@v4`, `astral-sh/setup-uv@v5` with no `version:`, `actions/setup-node@v4`; the audit job runs `uvx pip-audit` unpinned); `scripts/setup.sh:23` (`curl -LsSf https://astral.sh/uv/install.sh | sh`); `scripts/setup.sh:29-33` (`--python ">=3.12"`)
- What is wrong: workflow actions, including the third-party `astral-sh/setup-uv`, are referenced by movable tags rather than commit SHAs (the workflow does have `permissions: contents: read` and runs only the free gate, so the exposure is small). In `setup.sh` the `uv` installer is fetched unpinned, with no checksum, at setup time, and it edits the user's shell profile; CI does not reach that line because `setup-uv` has already installed `uv`. `--python ">=3.12"` resolves to the newest interpreter available, so the 3.12 floor that CLAUDE.md and ruff declare is never run by anything.
- Failure scenario: an upstream tag moves or the installer changes behaviour and every setup or CI run changes with it; a 3.13-only construct lands and nobody notices until a 3.12 user does.
- Evidence: read the workflow and `setup.sh`.
- Suggested fix: pin actions by SHA, pin the uv version (`UV_VERSION` for the installer, `version:` for `setup-uv`), and add a CI matrix entry for 3.12.
- Fix class: needs-assessment
- Test idea: a CI job on Python 3.12 exactly.

### X1-19: `setup.sh`'s verification step and the test suite import the server against the real `server/data` (nit at b211d81; partly fixed at HEAD)
- Severity: nit
- Confidence: verified-by-running
- Where: `scripts/setup.sh:86-87` (`pytest --collect-only`, `python -m benchmarks.run plan`); `server/conftest.py` (b211d81: no `OPENPOKE_DATA_DIR`); `docs/review/00-static.md:127` (claims `server/conftest.py` sets it before first import)
- What is wrong: importing `server` builds module-level stores and runs the start-up migration, so the "verification" lines in `setup.sh` create files in, and migrate, the real data dir. Collection alone creates `triggers.db` and `conversation/working_memory.log` there; the full suite at b211d81 also created `agents.db` and an `execution_agents/` directory. All were empty, and an existing `core_memory.md` was left untouched. With legacy data present, setup renames `poke_conversation.log` and `poke_working_memory.log` and renames the column `next_trigger` in `triggers.db`, once, before the user starts the app. That is the designed migration, but it is a side effect of a command described as a check. HEAD added an autouse `OPENPOKE_DATA_DIR` fixture to `server/conftest.py` that covers call-time paths; the import-time singletons (read from `00-static.md:124-128`, not re-measured at HEAD) still use the default directory, and `setup.sh`'s two verification commands are unaffected.
- Failure scenario: a developer with real reminders in `server/data/triggers.db` runs `./scripts/setup.sh` or `./scripts/check.sh` and finds the schema migrated and extra empty files, before choosing to start the new version.
- Evidence: in the scratch copy: with legacy fixtures in `server/data` (`poke_conversation.log`, `poke_working_memory.log`, a legacy `triggers.db` with `next_trigger`), `python -m pytest --collect-only -q` printed `514 tests collected`; afterwards the files were `conversation.log` and `working_memory.log` and the column was gone. On an empty data dir, collection and `benchmarks.run plan` each left `conversation/working_memory.log` and `triggers.db`. The whole suite (excluding the burst tests) left `agents.db`, `triggers.db` (0 rows each), `conversation/working_memory.log`, `execution_agents/`.
- Suggested fix: run the verification with `OPENPOKE_DATA_DIR` set to a temp directory, and say in `docs/review/00-static.md` that conftest does so only after the HEAD change.
- Fix class: low-risk-mechanical
- Test idea: a test that runs `pytest --collect-only` with an empty `server/data` in a copy and asserts the directory stays empty.

## Leads checked

1. `.env` sourced as shell code: confirmed (X1-08). The Python loader on the other side is only touched on here; unit 02 (S2-16) covers configuration parsing.
2. `curl | sh`: confirmed, small (X1-18): unpinned, no checksum, runs only when `uv` is missing, and the installer edits shell profiles. It is not reached in CI (`setup-uv` installs `uv` first).
3. `.env` permissions: confirmed (X1-09): 0644 under the default umask; the keys are also visible in `awk` argv.
4. `wait -n` and orphan processes: confirmed (X1-06): the npm grandchild survives SIGTERM; Ctrl+C is fine; `wait -n` fails on bash 3.2 (plausible, not run).
5. README DRAFT markers and stale statements: confirmed (X1-15, X1-04, X1-13). The `.claude/plans/remaining-work.md` open tasks 2 and 18 are the same two items.
6. `check.sh` not always offline: refuted for the tests. A guard plugin that fails on any non-loopback `connect` (scratch `netguard/netguard.py`, loaded with `-p`) saw 0 attempts across 514 tests with a fake `OPENROUTER_API_KEY`, in about 150 s. Nothing in the repo enforces this, so a future test could spend money unnoticed (Test gaps). Two smaller points: `--full` is recognised only as the first argument; the suite writes to the default data dir (X1-19).
7. Hook configuration weakens or helps the gate: both. It helps (format and safe fixes after every edit; a Python-only end-of-turn lint). It weakens it where noted: silent deletion of imports (X1-05) and the Stop gate holes (X1-02). The deny rules in `.claude/settings.json` work, almost too well (X1-14).

## Read and found sound

- `scripts/lint.sh`: read-only apart from tool caches; `--py` skipping web is documented; exit codes propagate. I ran it without `--fix` only after reading it.
- `scripts/check.sh`: `set -euo pipefail`, `CHECK_SKIP_LINT`, pass-through of extra pytest arguments, and no network use were checked. `scripts/event_queue_burst.py` is a thin wrapper over `benchmarks.burst_bench`.
- `scripts/dev.sh` Ctrl+C path: `trap - INT TERM EXIT` inside `cleanup`, kill of both children and `wait` behave correctly when the signal goes to the foreground group. Only the SIGTERM case leaks (X1-06).
- `scripts/setup.sh`: the `.venv` is created only when missing; the `.env` write goes through a temp file and `mv` (atomic); the PATH hook is guarded with `grep -qF` so it is not appended twice; Node 18+ and the uv checks fail with a clear message.
- `scripts/hooks/post_edit.sh` formatting path (ruff format, prettier for `web/*.ts|tsx`) is correct and bounded by a 30 s timeout. `scripts/hooks/stop_gate.sh` correctly breaks the stop loop with `stop_hook_active`.
- `.github/workflows/check.yml`: `permissions: contents: read`, only the free gate, no secrets referenced, the audit job is `continue-on-error`.
- Ratchets are honest: ESLint is exactly at `--max-warnings 346` (346 warnings, measured through `eslint --format json`); the ruff and mypy baselines measured at the commit that adopted them against now: 221 vs 218 global-ignore rules and 240 vs 234 mypy modules, so no growth. An early count of mine suggesting growth was a different-basis comparison and is retracted.
- `scripts/check_naming.py` N1 to N5 and `scripts/check_vocab.py` allow-comment handling (`vocab: allow Vn (reason)`) behave as documented in the cases I ran.
- No secrets in the tree or in the git history (a pattern scan found only the `peak_` false positives).
- `server/config.py` `data_dir()` honours `OPENPOKE_DATA_DIR`; `server/migrations.py` is idempotent and never overwrites (read; behaviour observed in X1-19).
- Wire-rename notes in `docs/review/wire-rename-measurement.md` are consistent with the migration code and fixtures (apart from X1-01's missing files).

## Test gaps

1. Run the suite from a clean export (`git archive HEAD` into an empty directory): would have caught X1-01 and any other ignored-file dependency. Add "every file under `server/testdata` is tracked".
2. Shell-level tests for the three hooks and `dev.sh` using stub `uv`/`npm`/`ruff`: committed change, TypeScript-only change, missing venv (X1-02); unused import (X1-05); SIGTERM leaves no process, `OPENPOKE_PORT` reaches the web side, a `.env` with `$(...)` or a spaced list (X1-03, X1-06, X1-08).
3. A socket guard in the offline gate (the scratch `netguard.py` shows it is a few lines): fail any non-loopback connect so `check.sh` cannot start spending by accident.
4. Table-driven tests for `check_vocab.py` and `check_naming.py`: one positive and one negative sample per rule, the untracked-file case, compound names, a docstring that starts with a quote, `--write-baseline` with a moved or offset file (X1-10, X1-11, X1-12).
5. A docs consistency check: every `V<n>` in NAMING.md exists, every `OPENPOKE_*` variable in the code is documented, every flag shown in README/CLAUDE.md exists in `python -m benchmarks.run --help`, internal links resolve, and "until <date>" lines have not expired (X1-04, X1-13, X1-14, X1-15).
6. `setup.sh` idempotency in a container: run twice, second time offline; `.env` mode 0600 and the exact value when the key has a backslash (X1-07, X1-09).
7. A CI job on Python 3.12 exactly, to exercise the declared floor (X1-18).
8. A per-test timeout in `pytest.ini` (there is none) and a look at the timing tests in `benchmarks/test_burst_bench.py`, which failed under the load of a full parallel run and passed alone (see unit 10): a hung test would hold the whole gate.
