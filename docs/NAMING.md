# Naming and ontology

One convention, one vocabulary. This file is the decision record; `scripts/check_vocab.py` and `scripts/check_naming.py`
enforce the parts that can be checked mechanically (both run from `scripts/lint.sh`, the Claude Code Stop hook and CI).
When a rule here and the code disagree, the code is wrong, unless the code is listed in section D.

The rule behind everything: **one word, one meaning; one concept, one word.** Identifier casing was never the problem
(ruff `N` and the TypeScript naming rules had almost nothing to say). The drift was in concepts: the same thing under
three names, or one word doing four jobs ("inbox" meant the event queue, the mock mailbox, a QA tab and Gmail's folder).

## A. Convention

### Python

- Packages and modules are lowercase `snake_case`. A **plural** package is a collection of peers (`routes/`, `tools/`,
  `schemas/`); a **singular** package is one domain (`trigger/`, `conversation/`, `execution/`). A package stem is never
  reused for a different meaning.
- Role suffixes, one meaning each:

  | Suffix | Meaning |
  |---|---|
  | `Store` | one persisted file or database |
  | `Log` | append-only tagged log |
  | `Service` | domain facade over stores and clients |
  | `Client` | an external API |
  | `Runtime` | one LLM tool loop |
  | `Scheduler` / `Watcher` | a background loop with `start()` / `stop()` |
  | `Queue` | an in-memory queue of events |

- Data shapes: pydantic for anything that crosses HTTP, disk or an LLM; a frozen dataclass for in-process values.
  `*Request` / `*Response` for HTTP bodies (no `Payload`), `*Record` for a persisted row, `*Result` for a return value.
  The word **model** means an LLM, never a data shape: shapes live in `schemas/` (and persisted rows in `records`).
- Exceptions end in `Error` and never shadow a builtin (`MemoryEditError`, not `MemoryError`).
- Verbs, one meaning each:

  | Verb | Meaning |
  |---|---|
  | `get_<snake(Class)>()` | returns an existing process-wide object; a singleton accessor is named after its class (checked) |
  | `load_` | disk → object |
  | `fetch_` | remote → object |
  | `find_` / `list_` / `search_` | collections (`find_` = best matches, `list_` = all, `search_` = free text) |
  | `record_` | append a domain event to a log |
  | `build_` | constructs a fresh value: prompts, schemas, fixtures (not `make_`, not `get_`) |
  | `execute_` | run a command or tool |
  | `handle_` | react to an event |
  | `run_` | a loop |
  | `clear()` | wipe (not `clear_all`, `purge`) |
  | `reset()` | restore the seed or initial state (the mock Gmail's `reset`); not a wipe |

- Booleans: data is a bare adjective (`pinned`); a function with arguments that returns a bool is `is_` / `has_` / `can_`.
- Singleton globals are `_snake_case_of_the_class`; every `__init__.py` has `__all__`; relative imports inside `server/`,
  absolute everywhere else.
- Tests: `test_<module>.py`, behaviour-sentence function names (`test_a_failed_turn_requeues_its_events`), `monkeypatch`
  and never `mock.patch`.
- **Test doubles.** A *mock* is a behaviour-complete stand-in that ships in the repo (the mock Gmail backend). A *fake*
  is a minimal double that lives inside a test (`FakeComposio`, `FakeDirectory`). `canned_*` is a fixed answer. There is no
  `Stub*` class in tests; `benchmarks/stub_llm.py` and `--profile stub` keep the word (section D).
- Environment variables: `OPENPOKE_<AREA>_<NAME>[_SECONDS|_TOKENS|_PATH|_DIR|_URL|_MODEL]`; booleans are `1` / `0`.
  Third-party names (`OPENROUTER_API_KEY`, `COMPOSIO_API_KEY`) stay as they are. The renamed variables below keep reading
  the old name for one release (a single `env()` helper does this and logs once).
- Data directory files: `snake_case.<ext>`: `.jsonl` machine logs, `.log` tagged logs, `.json` state, `.db` SQLite. New
  on-disk state goes through `data_dir()` in `server/config.py`, never a hard-coded path.
- Logging: a static message plus `extra={...}` with `snake_case` keys; the key for an execution agent is `agent_name`.
- LLM tool names: `snake_case`, `verb_noun`; external wrappers carry a domain prefix (`gmail_*`).

### TypeScript (`web/`)

- Components `PascalCase.tsx`. Hooks `useX.ts`, one per file, never defined inside a component file. Utilities and types
  lowercase (`api.ts`, `types.ts`). Named exports everywhere except Next's `page` and `layout`.
- `interface` for object shapes. Props are `onX`, local handlers `handleX`. Timer constants end `_MS`.
- Wire types mirror the server's JSON verbatim (`snake_case` keys), so a rename on the server is a rename in
  `web/**/types.ts` and nowhere else.
- `localStorage` keys are `openpoke:<name>`.

## B. Ontology

One canonical term per concept. "Forbidden" terms are checked by `scripts/check_vocab.py` (rule ids in the last column).

| Concept | Canonical term | Persona and UI copy | Forbidden in code, docs and prompts | Rule |
|---|---|---|---|---|
| The product / the persona | product **OpenPoke**; **Poke** only in prompt voice, the UI title and README attribution; code says `assistant` | "OpenPoke" | `poke_` as an identifier, file or tag prefix | V1 |
| The LLM that talks to the user | **interaction agent** (`interaction_agent/`) | "interaction agent" in the QA UI | talker (checked); orchestrator (guidance only) | V2 |
| The LLM worker | **execution agent** (`execution_agent/`). Bare "agent" in LLM-facing text means an execution agent | the persona says what it is doing | sub-agent (checked); worker (guidance only; except `search_email`'s helper, which is a *helper*) | V3 |
| What wakes the interaction agent | **`InboundEvent`**, one field **`kind`** ∈ `user`, `execution`, `trigger`, `watcher`, `heartbeat` | | `source`, `event_kind`, `wake` for this field; the activity-feed row field `source` is `stream` | V4 |
| The queue of events | **event queue** (`EventQueue`, `event_queue.py`) | | `Inbox`, `get_inbox`, "mock inbox", "fake inbox" | V5 |
| The Gmail account's mail | **mailbox**; "inbox" only for Gmail's `INBOX` label or folder | tab "Mail" | the QA tab or any queue called inbox | V5 |
| An agent's identity card, the set of them, the visible subset | **agent card**, **agent directory** (`directory.py`), **working set** (`working_set`) | "Agents" | roster, `active_agents` as a concept | V6 |
| Turn and batch | **turn** = one interaction-agent run; **batch** = one execution-agent batch only (the queue and summarizer say `events` and `chunk`) | | `batch` anywhere else (guidance only: no rule checks it) | — |
| Memory and records | `conversation_log`, `working_memory`, `core_memory`; **summary** = the rolling conversation summary only; `log`, `trace`, `audit` each keep one meaning | "Core memory" | journal (checked); "summarisation" (guidance only) | V8 |
| A scheduled instruction | **trigger** (code), field `next_fire_at`; **reminder** only in persona and tool-description copy | "reminder" | `next_trigger`, "schedule" as a noun for the object | V9 |
| The mail poller | **important email watcher** (`important_email_watcher.py`), outputs `alert`, `urgent`, `held` | "important email" | "importance watcher" (checked); monitor (guidance only) | V10 |
| The Gmail stand-in | **mock Gmail** (`mock_gmail/`), `MockComposio`, **correspondent** (an outside sender), `service.py` | "Gmail: Composio / Mock" | `mocked_gmail`, `FakeComposio`, `persona` in mock code, `simulator` | V11 |
| The assistant's voice | **personality** (the benchmark suite, the memory heading `Personality`) | | | |
| Data shapes vs LLMs | "model" = an LLM; shapes are `schemas`, persisted rows `records` | | `server/models/`, `models.py` for shapes | V12 |
| Jev | proper noun for the external decision model; allowed as is | | | |

Notes on the table:

- *Bare "agent".* Inside LLM-facing text there is only one other kind of agent from the interaction agent's point of view,
  so tools like `send_message_to_agent`, `find_agents` and `stop_agent_work` keep their names; the system prompt defines
  the word. Everywhere outside LLM-facing text, say "execution agent".
- *Event `kind` vs log `source`.* `ConversationLog.record_agent_message(kind=...)` takes the same values as
  `InboundEvent.kind`. The persisted line attribute is still called `source` and is renamed with the log tags in the
  wire-layer pass. Activity rows come from a **stream** (`chat`, `agent`, `gmail`, `llm`, `trigger`): the row field is
  `stream`, never `source`. A turn rollup lists the `kinds` of the events that woke it. In an activity row's `detail`,
  `kind` is already the row's own type, so a chat row's event kind is `detail["inbound_kind"]`.
- *Avatar events.* `AgentEvent` (`server/schemas/avatar.py`, `web/lib/avatar/types.ts`) is a UI signal that mirrors what the execution agents are doing, sent over `GET /api/v1/avatar/events`. It is not an `InboundEvent`: it never wakes the interaction agent, never goes on the event queue and is not an activity row. Its field is `type`, not `kind`, because the wire shape was fixed by the avatar spec.
- *Heartbeat.* A `heartbeat` event is not a mail poll: the watcher (`kind="watcher"`) polls Gmail; the heartbeat is the
  periodic nudge that lets the interaction agent act on due triggers.

## C. Wire-name registry (old → new)

"Wire" means every name a model, a file or a result reader sees. The principle: **rename only names that violate the
ontology or the tool-name pattern, substitute canonical terms in prompts, and restructure nothing.** Each wire rename is
a separate commit on `claude/wire-layer-rename`, proved by the mapping test (apply this table to the old golden snapshot
and it must equal the new snapshot exactly), and measured by one Haiku run before and one after.

| Layer | Old | New | Why |
|---|---|---|---|
| Log and prompt tag | `poke_reply` | `assistant_reply` | the persona name is not an identifier prefix (V1) |
| Log and prompt tag | `new_agent_message`, `agent_message` | `new_execution_message`, `execution_message` | bare "agent" in a tag is ambiguous in a file shared by both agents (V3); matches `kind="execution"` |
| Prompt tag | `active_agents` | `working_set` | working set is the canonical term (V6); a legacy alias in `wire.py`, though only prompts ever carried it |
| Interaction tool | `send_draft` | `show_draft` | it records a draft for the user to review; it does not send. `send_` collided with the execution tool that does |
| Execution tool | `gmail_execute_draft` | `gmail_send_draft` | sends the draft; matches Composio's `GMAIL_SEND_DRAFT` and the mock's tool map |
| Execution tool | `createTrigger`, `updateTrigger`, `listTriggers` | `create_trigger`, `update_trigger`, `list_triggers` | tool names are `snake_case verb_noun` |
| Execution tool | `task_email_search` | `search_email` | `verb_noun`; the helper it starts already lives in `search_email/` |
| Prompt wording | "roster" | "agent directory" | V6 |
| Prompt wording | "inbox" where it means the event queue | (none found) | V5; no LLM-facing text used the word for the queue, and Gmail's `in:inbox` and the `INBOX` label stay |
| Data file | `poke_conversation.log`, `poke_working_memory.log` | `conversation.log`, `working_memory.log` | V1; `server/migrations.py` renames on start-up (never overwrites; if the rename fails the old name keeps being used) |
| SQLite column, record field, API and tool-result key | `triggers.next_trigger` | `next_fire_at` | V9; `ALTER TABLE ... RENAME COLUMN` guarded by `PRAGMA user_version` (`migrations.migrate_triggers_schema`). The key also appears in the execution agent's `create_trigger`/`update_trigger`/`list_triggers` results and in `/api/state`; the golden snapshot does not cover tool results, the Haiku before/after run does |
| Env var | `OPENPOKE_INBOX_USER_QUIET_SECONDS` | `OPENPOKE_EVENT_QUEUE_USER_QUIET_SECONDS` | V5; old name still read |
| Env var | `MOCK_GMAIL_*` | `OPENPOKE_MOCK_GMAIL_*` | one prefix; old names still read |
| Benchmark result keys | scale rows `kind: "roster"`, injection goal `roster` (cases and control false positives) | `agent_directory`, with `meta.schema_version: 2` | `compat.normalize_results` upgrades a version-1 file in memory wherever one is read (report, HTML report, `combine`); the frozen `reports/data/*.json` are never edited, and a test renders all three of them with the new report code |
| Event origin | `InboundEvent.source`/`event_kind`, `"agent"` kind | `kind`, `"execution"` | V4 |

Not renamed on purpose (they pass the ontology): `user_message`, `conversation_history`, `conversation_summary`,
`core_memory`, `wait`, `event`, `agent_request` / `agent_action` / `agent_response` (inside one execution agent's own log,
where "agent" is unambiguous), `send_message_to_user`, `send_message_to_agent`, `find_agents`, `stop_agent_work`,
`update_memory`, `search_agent_history`, and every `gmail_*` tool other than `execute_draft`.

**Legacy data loads, proved by `server/test_migrations.py`** against `server/testdata/legacy_data`, a data directory generated by the original tree (commit `e167d87`).

**Legacy tags are read forever.** `server/wire.py` keeps `LEGACY_TAGS` (old → new) so existing conversation history,
working memory and `llm_trace` rows written before the rename still load.

## D. Legacy, excluded and "keep" decisions

Excluded from the vocabulary checker, because they record history or the frozen baseline:

- `benchmarks/reports/**` (HTML reports and `data/*.json`), `.claude/plans/**`, `docs/review/**` (quotes old names),
  the README's "upgrades" section, git history, and the baseline branch `reference/openpoke-baseline-2026-12-04`.
- `benchmarks/fixtures/system_prompt_baseline.md`: the frozen prompt of the baseline; it deliberately uses old words.
- `server/wire.py`, `server/migrations.py` and the tests that prove them (`test_wire_mapping.py`, `test_migrations.py`, `benchmarks/test_compat.py`), which must spell the old names to translate or load them.
- Code that must speak the baseline's vocabulary so the harness still drives the baseline tree goes through
  `benchmarks/compat.py` (`compat.load(new, legacy)`; `compat.legacy(name)` for a name that exists only on the baseline).
  A test fails if a `legacy` name still resolves on this tree.

Kept as they are, with the reason:

| Name | Reason |
|---|---|
| `server/services/conversation/summarization/` | a verb-noun pipeline (scheduler + summarizer) over working memory; moving it is churn with no ontology gain |
| `server/services/models/jev.py` | Jev is a model in the LLM sense, so `models/` is correct; Jev stays a proper noun |
| `/api/v1/chat/*` HTTP paths | the harness and the web app drive them; other path renames only when both sides change in one commit |
| `Poke` in the system prompt, UI title and README attribution | it is the product's voice and an upstream attribution |
| `benchmarks/stub_llm.py`, `StubServer`, `--profile stub` | "stub" is the documented CLI vocabulary (CLAUDE.md, CI and the scheduled builder say `--profile stub`); the class is the one behaviour-complete scripted LLM and is named for the profile |
| `persona` as an injection-attack goal (`benchmarks/attacks.py`, `report.py`) | it names the attack ("adopt another persona"), not a mailbox sender |
| `BudgetExceeded` alias in the harness | the baseline tree still spells it that way; `compat.load` takes both spellings |
| `roster` in `agent_directory`'s on-disk legacy file (`roster.json`) and its one-time migration (`server/services/execution/directory.py`) | the migration must spell the old file name; the vocabulary checker skips only that module and its test |
| `roster` as a benchmark scale-suite row kind, report heading and result key, and the `roster` injection goal | they are result keys: renamed with the other result keys in the wire-layer pass (section C), together with the `schema_version` reader; until then the vocabulary baseline lists them |

Environment variables are documented here because `.env.example` is protected from edits in this repository's settings:

| Variable | Meaning |
|---|---|
| `OPENPOKE_DATA_DIR` | root for every on-disk file (benchmarks point it at a temp dir) |
| `OPENPOKE_GMAIL_BACKEND` | `composio` or `mock` |
| `OPENPOKE_*_MODEL` | per-role model overrides (`INTERACTION_AGENT`, `EXECUTION_AGENT`, `EXECUTION_AGENT_SEARCH`, `EMAIL_CLASSIFIER`, `SUMMARIZER`) |
| `OPENROUTER_BASE_URL`, `OPENPOKE_LLM_TRACE` | benchmark hooks: where LLM calls go, and trace on/off |
| `OPENPOKE_JEV`, `OPENPOKE_PROMPT_CACHE`, `OPENPOKE_HISTORY_SEARCH`, `OPENPOKE_HISTORY_TOKENS` | feature switches and budgets |
| `OPENPOKE_HEARTBEAT_SECONDS`, `OPENPOKE_EVENT_QUEUE_USER_QUIET_SECONDS` | timings |
| `OPENPOKE_HOST`, `OPENPOKE_CORS_ALLOW_ORIGINS`, `OPENPOKE_ENABLE_DOCS`, `OPENPOKE_DOCS_URL` | server exposure |
| `OPENPOKE_MOCK_GMAIL_{STATE_PATH,SEED,STRICT,AUTO_CONNECT,PUBLIC_URL,USER_NAME,USER_EMAIL}` | the mock Gmail backend |
| `OPENPOKE_AVATAR_MOCK` | `1` streams a scripted demo of background work to the avatar while a browser is connected (no LLM, no Gmail) |

## E. How it is enforced

- ruff `N`, `A001`/`A004` (builtin shadowing), `N818` (exceptions end in `Error`), `INP001`, `N999`. The TypeScript
  conventions in section A are guidance: ESLint does not check names yet (no `@typescript-eslint/naming-convention`
  rule), only `consistent-type-definitions` and the other rules in `web/.eslintrc.json`.
- `scripts/check_vocab.py`: the forbidden terms from section B that have a rule number (V1 to V6 and V8 to V12; a term
  marked "guidance only" has none) over `git ls-files` minus section D. Prints
  `file:line rule -> canonical`. A line may opt out with `# vocab: allow V5` (or `// vocab: allow V5`), with a reason.
- `scripts/check_naming.py`: AST checks for the verb, suffix and test-double rules in section A.
- Safety nets for renames: `server/test_golden_llm_text.py` (everything the LLMs are shown, byte-identical across code
  renames), `server/openrouter_client/test_purposes.py` (metering labels follow module names, so a rename must not turn a
  call into `other`), `benchmarks/test_compat.py` (the harness resolves the current spelling on this tree).
