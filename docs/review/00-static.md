# Static review (Gate 4)

Tree: `c3ce64d` (Gates 1 to 3 combined: lint/type/format adoption, one naming convention and ontology, wire-layer rename).
Measured on 7 Dec 2026, all offline ($0), with tools installed in a scratch venv so the project's own environment stays
as `setup.sh` leaves it: radon, vulture, bandit, deptry, pip-audit, coverage, `npm audit`, ESLint, plus a small AST
import-graph script. Nothing here changes code; the fixes it proposes are listed in "Fix queue" at the end and are
applied in Gate 6 (low-risk ones) or queued for assessment.

Line numbers refer to `c3ce64d`. Every number below came from a tool run on this tree, not from memory.

## 1. Summary

| Area | Result | Reading |
|---|---|---|
| Lint, format, types | ruff, ruff format, mypy (174 source files), eslint (0 errors), tsc, prettier all green | gate holds; debt is ratcheted, not hidden |
| Ratchet debt | ruff 68 findings in 29 files (27 non-test entries) + 65 mypy-override modules + 346 ESLint warnings | all real findings; each entry is deleted when its file is touched |
| Import structure | 95 modules, 302 edges; **no cycle at module level**, three cycles once function-level imports count (2, 4 and 15 modules) | the cycles are held apart by lazy imports; the 15-module knot is the agent runtime core |
| Layering | 2 low-level modules import a higher one (`config` ↔ `runtime_settings`, `utils.timezones` ↔ `timezone_store`) | both are lazy; real but small |
| Complexity | 55 server functions at radon grade C or worse (1 F, 3 E, 11 D, 40 C), plus 40 in `benchmarks/` (report builders); worst `_fold_into_actions` (54), `_match_term` (36), `build_feed` (33), `update_trigger` (31) | the QA feed builder, the Gmail client and the trigger update are the hot spots |
| Dead code | 8 definitions with no caller anywhere (grep over code, tests, docs, web) | safe to remove in Gate 6 |
| Duplication | the same XML line codec exists 3 times, and **all three corrupt a payload containing a backslash followed by `n`** | a real bug, found by the duplication check (details in 4.1) |
| Import-time side effects | `import server.app` creates `conversation/`, `working_memory.log`, `execution_agents/` and `triggers.db` | no process can import the app without touching the data directory |
| Coverage | 82% of 7,879 server statements, 397 tests; web has 0 tests | the dark spots are exactly where the leads are (section 6) |
| Security tools | pip-audit: 0 known vulnerabilities in 32 Python packages. bandit: 55 findings, 2 HIGH (both SHA-1 used as an id, not for security), 4 MEDIUM, 49 LOW. `npm audit`: 22 advisories (2 critical, 12 high, 8 moderate) | the `next` critical one is reported, not fixed (Next 14 to 16 is out of scope) |
| Dependencies | no Python lockfile, `>=` lower bounds only, one deliberate upper pin | reproducibility gap, reported |
| Naming conformance | `check_vocab.py` and `check_naming.py` pass; 6 baselined vocabulary findings in 5 files | the ratchet can only fall |

## 2. Tool gate and ratchets

- **Python**: `ruff check`, `ruff format --check`, `mypy` all pass. Ratchet baseline in `pyproject.toml`: 68 findings in
  29 files at adoption (PLR0912 9, C901 8, S101 8, PERF401 7, DTZ005 6, PLR0913 5, PLW2901 5, and 12 rules with fewer).
  Globally ignored rules that hide more debt: `BLE001` (blind `except Exception`, 115 hits at adoption), `S110`
  (`try/except/pass`), `E741`, `SIM105`, `B905`, `RUF059`. 65 modules carry a mypy `ignore_errors` override.
- **Web**: ESLint 0 errors, **346 warnings** (the `--max-warnings 346` ratchet). By rule:
  `no-unsafe-member-access` 142, `no-unsafe-assignment` 66, `prefer-nullish-coalescing` 57, `no-explicit-any` 45,
  `no-unsafe-argument` 28, `no-unsafe-call` 5, `no-unsafe-return` 3. 18 of 28 files have findings; 116 warnings sit in
  `components/settings/SettingsModal.tsx`, 46 in `components/qa/ActivityFeed.tsx`, 26 in `app/page.tsx`. The 142
  `no-unsafe-member-access` hits are one root cause: the API responses are typed `any` (the `fetch(...).json()` results
  are not given a type), so one shared typed `api.ts` layer would retire most of them in one change.
- **Hooks and CI**: `.claude/settings.json` hooks and `scripts/lint.sh` run the same tools; `./scripts/check.sh` runs
  lint then the tests and a stub benchmark.

## 3. Structure

Module graph from an AST walk of `server/` (production modules only, 95 of them, tests and `testdata` excluded).

- **Cycles.** With module-level imports only there are none. Counting function-level imports (which the code uses on
  purpose to break cycles) three strongly connected sets appear:
  1. `server.config` ↔ `server.services.runtime_settings` (2 modules; the settings object reads the stored runtime
     settings, which read `data_dir()` from `config`).
  2. `conversation.log` ↔ `summarization` (`scheduler`, `summarizer`, package) (4 modules).
  3. The agent runtime core, **15 modules**: `execution_agent.{batch_manager, runtime, tasks, tools, tools.gmail,
     tools.registry, tasks.search_email.{tool, gmail_internal}}`, `interaction_agent.{agent, runtime, tools}`,
     `conversation.event_queue`, `services.gmail`, `gmail.client` and `gmail.important_email_watcher`. The interaction
     agent calls the execution agent, which reports back through the event queue to the interaction agent; the Gmail
     watcher also feeds the interaction agent. This is the real architecture (a loop), but it means no part of it can be
     imported, tested or reasoned about alone, and a lazy import is the only thing between it and an `ImportError`.
- **Layer violations** (a low-level module importing a higher one): `config` → `services.runtime_settings` and
  `utils.timezones` → `services.timezone_store`. Both are function-level imports.
- **Fan-in** (most depended on): `logging_config` 36, `config` 27, `services.execution` 11, `wire` 10,
  `mock_gmail.records` 9, `utils.timezones` 7, `services.trigger` 7. **Fan-out** (most dependencies): `services.activity`
  10, `important_email_watcher` 10, `interaction_agent.tools` 10, `interaction_agent.runtime` 9, `interaction_agent.agent` 9.
  `activity.py` is both the most complex module and one of the most coupled.

## 4. Complexity, duplication, side effects

### 4.0 Complexity hot list (radon cyclomatic complexity, grade D or worse in `server/`)

Production code only (tests and `testdata` excluded). `server/` has 55 functions at grade C or worse: 1 F, 3 E, 11 D,
40 C. The 15 at grade D or worse:

| Function | Complexity | Note |
|---|---|---|
| `services/activity.py` `_fold_into_actions` (:691) | 54 (F) | the single worst function in the server |
| `services/mock_gmail/query.py` `_match_term` (:398) | 36 (E) | the Gmail search-operator matcher |
| `services/activity.py` `build_feed` (:940) | 33 (E) | |
| `services/trigger/service.py` `TriggerService.update_trigger` (:69) | 31 (E) | ratchet entry C901 |
| `services/activity.py` `_agent_stream` (:378) | 29 (D) | |
| `agents/interaction_agent/agent.py` `render_working_set` (:148) | 27 (D) | |
| `services/gmail/client.py` `fetch_status` (:288) | 27 (D) | |
| `agents/interaction_agent/runtime.py` `_run_interaction_loop` (:292) | 26 (D) | the turn loop |
| `services/gmail/client.py` `_extract_email` (:106) | 26 (D) | |
| `services/conversation/core_memory.py` `CoreMemory.update` (:160) | 23 (D) | |
| `services/gmail/client.py` `_fetch_profile_from_composio` (:190) | 23 (D) | |
| `agents/execution_agent/runtime.py` `ExecutionAgentRuntime.execute` (:61) | 22 (D) | |
| `services/gmail/important_email_watcher.py` `_poll_once` (:167) | 22 (D) | the mail watcher loop |
| `services/gmail/client.py` `disconnect_account` (:382) | 22 (D) | |
| `services/mock_gmail/service.py` `MockGmail.mark` (:496) | 21 (D) | |

`benchmarks/` has 40 more at grade C or worse, mostly the report-section builders (`compare` 46 F, `jev_markdown` 40 E,
`sections` 37 E, `routing_section` 34 E, `workload_section` 33 E, `sycophancy_section` 31 E). Maintainability index below
A: `services/activity.py` (1,081 lines) and `benchmarks/report.py` grade **C** (0.00), and `gmail/client.py`,
`mock_gmail/{service,query,tools}.py`, `benchmarks/{ranker_bench,run}.py` grade B. `activity.py` rebuilds the whole
feed from the log files on each poll; it is the file the review should read most carefully (unit S6).

### 4.1 Duplication

- **Three copies of the XML line codec** (`_encode_payload` / `_decode_payload`, `_parse_line`, `_parse_line_attrs`) in
  `services/conversation/log.py:32-39`, `services/conversation/summarization/working_memory_log.py:21-28` and
  `services/execution/log_store.py:29-38`. They are identical, so one fix is needed in three places, and a
  future edit will drift.
  **Bug (reproduced, all three copies):** the encoder turns each newline into the two characters `\` `n`, and the
  decoder turns every `\` `n` back into a newline, so a payload that already contains a backslash followed by `n`
  (a Windows path such as `C:\new\table`, a regex, a code snippet the user pasted) comes back with a line break in it
  (`C:` + newline + `ew\table`). Reproduced with `_decode_payload(_encode_payload(s)) != s` on all three codecs. The
  corruption lands in the conversation history the model sees, in the working memory, and in execution-agent logs.
  Fix is not mechanical (it changes the on-disk encoding, so old files need a reader for the old form), so it goes to
  the assessment queue; consolidating the three copies into one module is the low-risk half.
- **`utc_now` / `_now` helpers: 5 variants** in `trigger/scheduler.py:15` (`_utc_now`), `trigger/utils.py:15`
  (`utc_now`), `conversation/event_queue.py:61` (`_now`), `conversation/heartbeat.py:41` (`_now`),
  `execution/directory.py:31` (`_utcnow`), alongside `now_in_user_timezone` in `utils/timezones.py` and the mock
  Gmail clock. They all return an aware UTC `datetime`; having five makes "what time is it" untestable in one place
  (tests monkeypatch each separately).
- **Three persistence styles**: atomic (temp file then `os.replace`) in `runtime_settings.py:132`,
  `core_memory.py:148` and `mock_gmail/store.py:128`; **non-atomic** `write_text` in `gmail/seen_store.py:111`,
  `timezone_store.py:43`, `core_memory.py:129` (the anchor file) and `working_memory_log.py:76`; and
  `working_memory_log.py:160` writes a fixed `.tmp` name (atomic, but two writers would collide). A crash during a
  non-atomic write can leave a truncated file; a truncated `gmail_seen.json` could make the watcher treat already-seen
  mail as new (to be confirmed in unit S2).
- **Timestamp formatting**: `trigger/scheduler.py:19` and `trigger/utils.py:24` both format an aware datetime as a
  `Z`-suffixed ISO string with second precision, independently.

### 4.2 Import-time side effects

`import server.app` against an empty data directory creates `conversation/`, `conversation/working_memory.log`,
`execution_agents/` and `triggers.db` (measured). Module-level singletons are constructed at import
(`trigger/__init__.py:10-11` builds the `TriggerStore` and `TriggerService`; each store module reads `_DATA_DIR = data_dir()`). Consequences: tests and
benchmarks must set `OPENPOKE_DATA_DIR` before the first import (the harness does; `server/conftest.py` sets it per test, after collection has imported the modules, so collection alone still touches the default directory, which `scripts/setup.sh` now avoids by setting it for its checks);
`data_file()` (the start-up migration) runs a file rename at import time; and the default data directory is
`server/data/` inside the source tree, so a read-only checkout would be expected to fail at import rather than at
start-up (not tried). Not a bug today; it is the reason several harness patches are order-sensitive.

### 4.3 Dead code

Candidates from `vulture --min-confidence 60`, each checked by grep over `server`, `benchmarks`, `web`, `docs`,
`scripts` and the README.

**No caller anywhere (remove in Gate 6; suite must stay green):**

| Definition | Location | Note |
|---|---|---|
| `_resolve_interaction_runtime` | `services/gmail/important_email_watcher.py:23` | the watcher resolves the runtime another way; its `TYPE_CHECKING` import goes with it if unused |
| `DEFAULT_POLL_INTERVAL_SECONDS` | `services/gmail/important_email_watcher.py:29` | comment says "kept for callers that import it"; there are none |
| `GmailSeenStore.has_entries` | `services/gmail/seen_store.py:28` | |
| `ExecutionAgentLogStore.load_recent` | `services/execution/log_store.py:179` | |
| `ChatRequest.openrouter_messages` and `ChatMessage.as_openrouter` | `schemas/chat.py:34`, `:22` | the second is used only by the first |
| `RuntimeSettings.to_dict` | `services/runtime_settings.py:41` | the `asdict` import goes with it |
| `Harness.seed_agents` | `benchmarks/harness.py:322` | |
| `MockClock.advance` | `services/mock_gmail/clock.py:60` | no caller; a time-travel hook for tests, kept unless Gate 6 decides otherwise |

**False positives (do not remove):** FastAPI route and exception handlers (`routes/*`, `app.py`), pydantic
`model_config` and validators (`_coerce_content`), dataclass fields that are written to `llm_trace.jsonl` and read by
the web UI (`cached_tokens`, `cost_source`, `n_messages`, `n_tools`) or set by callers (`execution_agents_used`,
`recorded_reply`), `BaseHTTPRequestHandler.do_POST/log_message` in `stub_llm.py`, pytest fixtures, `row_factory`
assignments, a replacement-function parameter (`mgr` in `harness.py:262`), and the `s3key` field (a Composio contract
name). `vulture` also flags two unused loop variables named `yes` in `benchmarks/test_sycophancy_bench.py:134,142`
(test nit).

## 5. Security and dependency tooling

### 5.1 bandit (all 55 findings, none filtered, triaged by class)

| Finding | Where | Verdict |
|---|---|---|
| B324 weak SHA-1 (HIGH) | `services/activity.py:107`, `mock_gmail/tools.py:182` | used to derive a short id from a key, not a security use. Fix: `hashlib.sha1(..., usedforsecurity=False)` (same digest, silences the finding). Low-risk. |
| B104 bind to all interfaces (MEDIUM) | `config.py:79` (`OPENPOKE_HOST` default `0.0.0.0`) | **real**: combined with `OPENPOKE_CORS_ALLOW_ORIGINS` defaulting to `*` (`config.py:123`) and no authentication on any route, anyone on the network can read the conversation and send mail. Changes runtime behaviour, so it goes to the assessment queue. |
| B608 string-built SQL (MEDIUM) | `services/trigger/store.py:67`, `:85` | column names come from code (`TriggerService` builds the dicts), values are bound parameters, so there is no injection today; one added key from user input would make it one. Low-risk fix: an allowlist of column names. |
| B310 `urlopen` (MEDIUM) | `benchmarks/run.py:594` | fixed `https://` URL, harmless |
| B110 try/except/pass (15) | `batch_manager.py:149`, `interaction_agent/agent.py:103`, `config.py:24`, `metering.py:278,301,317`, `activity.py:179,659`, `heartbeat.py:92`, `working_memory_log.py:176`, `directory.py:217`, `results.py:24,29`, `gmail/client.py:122`, `ranker_bench.py:481` | silent swallowing; the ones on the metering path can hide lost cost records (feeds unit S5/B1) |
| B101 `assert` as validation (9, one in a `conftest.py`) | `mock_gmail/{routes,service,store,tools}.py` | stripped under `python -O`; mock-only code, but request validation by `assert` raises 500 instead of 4xx |
| B311 `random` (6), B603/B607/B404 subprocess (17), B105 (2) | benchmarks, scripts | non-cryptographic randomness, fixed argument lists, false-positive "passwords" (`'0.8'`, `'0'`) |

### 5.2 Dependencies

- **pip-audit**: 0 known vulnerabilities across 32 resolved packages.
- **`npm audit`** (web, Next 14.2 / ESLint 8.57): 22 advisories: **2 critical** (`next`, `cross-spawn`), 12 high,
  8 moderate. Of these, advisories fixable by a non-major update: `ajv`, `baseline-browser-mapping`, `brace-expansion`,
  `browserslist`, `cross-spawn`, `flatted`, `js-yaml`, `minimatch`, `nanoid`, `picomatch`, `source-map-js`, `yaml`,
  `postcss-selector-parser` (lockfile-only; Gate 6 applies it only if eslint, tsc and the production build pass).
  The rest (`next`, `postcss` via `next`, `eslint`, `eslint-config-next`, `@next/eslint-plugin-next`, `glob`,
  `file-entry-cache`, `flat-cache`, `rimraf`) need a **major** upgrade (Next 16, ESLint 10), which was explicitly left
  out of scope and is reported for the owner.
- **Reproducibility**: Python dependencies are lower-bounded (`fastapi>=0.115.0`, `pydantic>=2.7.0`, ...) with no lock
  file, so a fresh install can pick up a breaking release. The one upper pin is deliberate and documented
  (`opentelemetry-api<1.46`: 1.46 breaks FastAPI's ASGI telemetry). Dev tools (`ruff==0.16.9`, `mypy==2.3.1`) are
  exact. Recommendation: generate a `requirements.lock`/constraints file in CI.
- **deptry**: its reports of `python-dateutil`, `beautifulsoup4` and `composio` are tool false positives (module-name
  mapping, and `composio` lives in the optional `requirements-composio.txt`); `opentelemetry-api` is the intentional pin.
  No genuinely unused or undeclared dependency.

## 6. Test coverage and gaps

397 server tests pass in 14 s (`coverage run`, `server/` only; the benchmark harness has its own 100+ tests and a stub
benchmark). Line coverage 82% (6,500 of 7,879 statements). The least-covered production modules:

| Coverage | Module | Why it matters |
|---|---|---|
| 0% | `server/server.py` | CLI entrypoint, 20 lines |
| 21% | `conversation/summarization/summarizer.py` | produces the rolling conversation summary |
| 22% | `execution_agent/runtime.py` | the execution agent's LLM tool loop |
| 33% | `utils/responses.py` | |
| 34% | `execution_agent/tasks/search_email/tool.py` | the email search sub-agent |
| 36% | `conversation/chat_handler.py` | the request path of every message |
| 37% | `summarization/scheduler.py` | |
| 38% | `trigger/service.py` | **trigger creation, update and recurrence maths** (DST logic) |
| 49% | `execution_agent/tools/triggers.py` | the LLM-facing trigger tools |
| 56% | `routes/meta.py` | |
| 58% | `openrouter_client/client.py` | the LLM transport (retry/backoff paths) |
| 59% | `trigger/scheduler.py` | the loop that fires reminders |
| 60% | `timezone_store.py` | |
| 68% to 75% | `app.py`, `gmail/{seen_store,processing,client}.py`, `interaction_agent/runtime.py` | the Gmail ingress and the turn loop |

The well-covered areas are the mock Gmail (93% to 99%), the agent directory and ranker (95% to 97%), the event queue
(95%) and the metering (94%). Web has **no tests** (`web/` holds no `*.test.*` file). The reminders path is the
clearest gap: the scheduler and the service that computes the next fire time are the least tested code that acts on the
user's behalf at a time they are not watching.

## 7. Naming conformance

`scripts/check_vocab.py`: OK with 6 baselined findings in 5 files (V1 in `test_log.py` and `test_activity.py`, V3 in
the interaction-agent system prompt, V6 in `benchmarks/judge.py`, V11 in `benchmarks/mailbox.py`; each is a documented
reason or a frozen string). `scripts/check_naming.py`: OK. ruff `N`, `A` and `INP001` rules are on. The only remaining
drift found while reading, none enforced by a tool yet: `config.py` reads `OPENPOKE_HOST`, `OPENPOKE_PORT`,
`OPENPOKE_CORS_ALLOW_ORIGINS` and the model names with `os.getenv` in `Field(default=...)`, which is evaluated once at
class-definition time rather than through the `env()` helper (legacy-name fallback).

## 8. Fix queue from this gate

**Low-risk, applied in Gate 6** (each in a themed commit, `./scripts/check.sh` after each):

1. Remove the 8 dead definitions in 4.3 (the `MockClock.advance` one is a judgement call; default: keep).
2. `hashlib.sha1(..., usedforsecurity=False)` at `services/activity.py:107` and `mock_gmail/tools.py:182`.
3. Column-name allowlist in `trigger/store.py` `insert` and `update`.
4. Non-major `npm audit fix` (lockfile only), verified with eslint, tsc and `next build`.
5. Consolidate the three XML line codecs into one module **without changing behaviour** (the round-trip fix is item A below).
6. Replace the five `utc_now` variants with one helper (only if the tests that patch them stay green).

**Needs assessment (not fixed without approval; carried into `remaining-issues.md`):**

- A. The `\n` round-trip corruption in the three log codecs (on-disk format change, old files must still read).
- B. `OPENPOKE_HOST=0.0.0.0` + CORS `*` + no authentication (behaviour change; breaks the dev flow for phone or LAN use).
- C. Non-atomic writes of `gmail_seen.json`, `timezone`, the core-memory anchor and the working-memory log.
- D. The 15-module import knot (design change; reported, not fixed).
- E. A lockfile for Python dependencies; Next 14 to 16 and ESLint 8 to 10.
- F. Raising coverage on the dark modules (trigger service and scheduler, execution agent runtime, summarizer,
  `chat_handler`, `openrouter_client`), and any web test at all.

## 9. Leads handed to the line-by-line review (Gate 5)

- Trigger scheduler: `trigger/scheduler.py:62-70` wraps the **whole loop** in one `try`, so the first exception raised by
  `_poll_once` (for example a transient SQLite error from `get_due_triggers`) logs "loop crashed" and the coroutine ends;
  no reminder fires again until the process restarts. Unit S4 verifies, and a regression test is the proof.
- `gmail/client.py` (four functions at complexity 22 to 27) and `important_email_watcher.py` (`_poll_once`, 22) with
  `except Exception` and silent `pass`.
- `activity.py`: `_fold_into_actions` (54) and an unguarded `.group()` that mypy found; the feed is rebuilt from the
  logs on every poll.
- `openrouter_client/metering.py`: three `try/except/pass` blocks on the cost-recording path.
- `execution_agent/runtime.py` and `trigger/service.py` have the lowest coverage among the code that acts for the user.
- mypy-ignored modules (65): the real bugs found while adopting types are in unit S1/S5/S6 leads (`conversation/log.py`,
  `search_email/gmail_internal.py`, `gmail/client.py`, `batch_manager.py`).
