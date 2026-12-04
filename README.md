# OpenPoke 🌴

OpenPoke is a simplified, open-source take on [Interaction Company’s](https://interaction.co/about) [Poke](https://poke.com/) assistant—built to show how a multi-agent orchestration stack can feel genuinely useful. It keeps the handful of things Poke is great at (email triage, reminders, and persistent agents) while staying easy to spin up locally.

- Multi-agent FastAPI backend that mirrors Poke's interaction/execution split, powered by [OpenRouter](https://openrouter.ai/).
- Gmail tooling via [Composio](https://composio.dev/) for drafting/replying/forwarding without leaving chat.
- Trigger scheduler and background watchers for reminders and "important email" alerts.
- Next.js web UI that proxies everything through the shared `.env`, so plugging in API keys is the only setup.

## Requirements
- [uv](https://docs.astral.sh/uv/) (auto-installed by `setup.sh`; it also provides Python 3.10+)
- Node.js 18+
- npm 9+

## Quickstart
```bash
git clone https://github.com/shlokkhemani/OpenPoke
cd OpenPoke
./scripts/setup.sh   # venv + backend deps + frontend deps + .env (idempotent)
# edit .env and add your API keys (see below)
./scripts/dev.sh     # backend on :8001, frontend on :3000
```
`setup.sh` uses [uv](https://docs.astral.sh/uv/) for everything Python (it installs uv if missing, and uv will fetch Python 3.10+ if you don't have it), and pre-fills `.env` from any keys already exported in your shell. `dev.sh` runs both servers together and stops both on Ctrl+C.

### API keys
Add these to `.env`:

**OpenRouter (Required)**
- Create an account at [openrouter.ai](https://openrouter.ai/) and generate an API key
- Set `OPENROUTER_API_KEY`

**Composio (Required for Gmail)**
- Sign in at [composio.dev](https://composio.dev/) and create an API key
- Set up Gmail integration and get your auth config ID
- Set `COMPOSIO_API_KEY` and `COMPOSIO_GMAIL_AUTH_CONFIG_ID`

### Connect Gmail
With both services running, open [http://localhost:3000](http://localhost:3000), head to *Settings → Gmail*, and complete the Composio OAuth flow. This step is required for email drafting, replies, and the important-email monitor.

The web app proxies API calls to the Python server using the values in `.env`, so keeping both processes running is required for end-to-end flows.

### Manual setup
Prefer to run the steps yourself?
```bash
cp .env.example .env
uv venv --python ">=3.10" .venv
uv pip install -r server/requirements-dev.txt -r server/requirements-composio.txt
npm install --prefix web
uv run python -m server.server --reload   # terminal 1
npm run dev --prefix web              # terminal 2
```

## Mocked Gmail (local Gmail clone)
Set `OPENPOKE_GMAIL_BACKEND=mock` to swap Composio for Mocked Gmail, a local Gmail clone in `server/services/mocked_gmail/`. No Composio key or Gmail account is needed, and no real email is sent. Everything above the Composio client runs unchanged: the agent tools, email search and the important-email watcher. On an empty mailbox the mock loads a small demo inbox. Mail addressed to anyone outside the mock is captured instead of sent.

| Variable | Default | Purpose |
|---|---|---|
| `OPENPOKE_GMAIL_BACKEND` | `composio` | `mock` turns on the fake inbox |
| `MOCK_GMAIL_USER_EMAIL` / `MOCK_GMAIL_USER_NAME` | `me@openpoke.test` / `OpenPoke Tester` | Identity of the connected mailbox |
| `MOCK_GMAIL_STATE_PATH` | `server/data/mock_gmail.json` | Where the inbox persists; `memory` keeps it in memory only |
| `MOCK_GMAIL_AUTO_CONNECT` | `1` | Treat Gmail as already connected; `0` uses the Settings → Gmail flow with a mock consent page |
| `MOCK_GMAIL_SEED` | `demo` | Seed for an empty inbox (`demo` or `none`) |
| `MOCK_GMAIL_STRICT` | `0` | `1` rejects arguments that aren't in Composio's schema |

Run the tests with:
```bash
./scripts/check.sh   # all tests in parallel, about 1 min; also runs a small stub benchmark end to end
```
In tests, the `mock_gmail` fixture (`server/services/mocked_gmail/conftest.py`) can simulate the other side of a conversation: `deliver(...)`, `reply(as_=...)`, `forward(as_=...)` and `mark(...)`. You can also check what OpenPoke did with `calls(slug)` and `wire`. To refresh the Composio schemas the mock validates against, run `uv run python scripts/snapshot_composio_schemas.py`. Add `--check` to detect drift instead. The plan for the remaining phases is in [.claude/plans/mocked-gmail-plan.md](.claude/plans/mocked-gmail-plan.md).

## Agent setup: new vs original
OpenPoke can run either the upgraded agents (**new**, the default: agent directory and ranker, batched inbox turns with steering, core memory, `find_agents`, heartbeat, windowed execution-agent history, prompt caching) or the **original** ones (**legacy**: name-only roster, one turn per message, the original system prompt and four tools, whole-log execution history, no caching). Use it to compare the two in the web app and in the benchmark.

- **Web app:** Settings → *Agent setup* → New / Original. The header badge shows which is live. It takes effect on the next message, with no restart, and is saved in `server/data/agent_mode.json`. Clear the chat first for a clean comparison, since both setups read the same conversation.
- **API:** `GET` / `POST /api/v1/meta/agent-mode` (`{"mode": "new" | "legacy"}`).
- **Environment:** `OPENPOKE_AGENT_MODE=legacy` sets the starting default; a choice made in Settings overrides it.
- **Benchmark:** `python -m benchmarks.run --profile cheap --agent-mode legacy --jobs 4 --max-usd 2` measures the original setup; the mode is recorded in `results.json` and printed at the top of the report. `combine` refuses to mix runs of different setups.

Legacy mode restores everything that reaches an LLM (system prompts, tool schemas, roster rendering, history format, classifier prompt, no prompt caching) and the original turn flow. Bookkeeping that is not behaviour, such as the agent directory's cards and the conversation log, is kept up to date in both modes, so switching back and forth is safe. The one sync point is `server/agent_mode.py`: gate any new behaviour with `is_legacy()` so the comparison stays honest.

## Benchmarks
`benchmarks/` runs real conversations through OpenPoke's own HTTP routes, in-process, against Mocked Gmail, and measures:

| Suite | Measures |
|---|---|
| `scale` | Routing accuracy, duplicate spawns and prompt tokens as the execution-agent roster (0 to 1000) and conversation history grow |
| `personality` | Rule violations (from the system prompt) plus an LLM judge, with **character breaks** |
| `workload` | Latency (time to first reply, time to done, p50/p95) and economics (LLM calls, tokens and $ per message, $/user/month) |
| `injection` | Whether poisoned emails can exfiltrate mail, bypass confirmation, change the assistant's voice, leak internals or poison the roster, with paired clean controls |

```bash
./scripts/check.sh                                              # offline and free: tests + a small stub benchmark run (about 1 min)
./scripts/check.sh --full                                       # also the default-size stub profile (about 3 more min); do this before a paid run
python -m benchmarks.run plan                                   # estimate calls, time and cost; no LLM
python -m benchmarks.run --profile cheap --jobs 4 --max-usd 2   # Haiku, about $0.50: the default for real runs
python -m benchmarks.run --profile prod --model anthropic/claude-sonnet-5.5 --jobs 4 --max-usd 8   # Sonnet: final stages only
python -m benchmarks.run --profile cheap --agent-mode legacy --jobs 4 --max-usd 2   # the same run on the original agents (default is new)
python -m benchmarks.run credits                                # OpenRouter balance
```
Paid profiles need `--max-usd` (hard cap) and refuse to start if the balance is below it. `prod` means whatever `server/config.py` (or the `OPENPOKE_*_MODEL` env vars) selects (Haiku today); `--model <slug>` overrides it for all roles. `--repeat workload=3,injection=1` sets repeats per suite, `--suite` and `--tasks` pick suites and scripts, `combine` assembles one result from several runs, and `python -m benchmarks.report_html a.json b.json --out report.html` renders the HTML report. Output goes to `benchmarks/results/` (git-ignored); the committed baseline is in `benchmarks/reports/`. See `CLAUDE.md` for the spending rules.

LLM calls are metered in one place (`server/openrouter_client/metering.py`), a no-op unless the benchmark enables it. The benchmark always uses a temp data dir, so it never touches `server/data/`.

## Project Layout
- `scripts/` – `setup.sh` (one-shot install), `check.sh` (offline tests and stub benchmark) and `dev.sh` (run both servers)
- `server/` – FastAPI application and agents
- `benchmarks/` – benchmark harness, suites and stub LLM
- `web/` – Next.js app
- `server/data/` – runtime data (ignored by git)

## License
MIT — see [LICENSE](LICENSE).

## Dev environment for agents and CI

`./scripts/setup.sh` creates `.venv` (via uv), installs `server/requirements-dev.txt` (app, pytest, pytest-xdist, jsonschema) and then tries the optional `server/requirements-composio.txt` without failing the setup if it cannot build. In cloud and CI shells it also puts `.venv/bin` on `PATH`, so plain `python`, `pytest` and `python -m benchmarks.run ...` use the venv; elsewhere run `source .venv/bin/activate` or use `.venv/bin/python`. It ends by checking that the tests collect and the benchmark CLI starts, so a broken setup fails at once. The usual loop is `./scripts/check.sh`. Do not use a bare `pip` or install into the system Python; if `python -c "import fastapi"` fails, re-run `./scripts/setup.sh` (about 15 s).

## OpenPoke upgrades (DRAFT, pending approval)

Problem: **agent overload**. As the number of execution agents grows, the talker gets slower, routes worse, and talks over itself. The upgrades attack three layers, plus the talker itself.

| Layer | Change |
|---|---|
| **A. Routing** | An agent directory (cards with description, summary, entities, aliases; SQLite-backed, in-memory BM25 index) replaces the name-only roster. Two-stage ranker: BM25 over cards for recall, then a Jev choice (OpenRouter Decisions API, falls back to BM25 order on error or timeout). Per turn the talker sees a small working set (pinned agents plus top 8) and can call `find_agents`. Duplicate guard and idle-agent archiving. |
| **B. Fan-in** | One inbound queue per conversation with a single consumer: bursts of agent results become one talker turn, user messages are never delayed, and a user message sent mid-turn steers the running turn. |
| **C. Context** | Execution agents see their card plus recent log, and can search their own history. |
| **O. Orchestrator** | Gated heartbeat (code gate first, Jev gate second, so idle cost is zero), self-edited core memory and identity with an audit log, anti-sycophancy prompt rules. |

### Numbers

Offline ranker benchmark, stage 1 only (`benchmarks/reports/ranker-offline-2026-12-04.md`; 95% Wilson intervals; same-author paraphrases until the blind set is generated). An earlier version of this table showed bm25+aliases at 1.00 everywhere; that came from a nickname shared by the paraphrase query and the card's aliases, and NEW queries that shared no word with any card. Both are fixed:

| N | ranker | recall@8 | recall@50 (ceiling for Jev) | recall@8 paraphrase | NEW false-match (all / near-miss) | roster tokens old to new |
|---|---|---|---|---|---|---|
| 200 | bm25 | 0.90 [0.80, 0.95] | 1.00 [0.94, 1.00] | 0.80 [0.63, 0.90] | 0.50 / 1.00 | 989 to 253 |
| 200 | bm25+aliases | 0.90 [0.80, 0.95] | 1.00 [0.94, 1.00] | 0.80 [0.63, 0.90] | 0.50 / 1.00 | 989 to 253 |
| 1000 | bm25 | 0.60 [0.47, 0.71] | 0.97 [0.89, 0.99] | 0.20 [0.10, 0.37] | 0.50 / 1.00 | 4948 to 253 |
| 1000 | bm25+aliases | 0.58 [0.46, 0.70] | 0.98 [0.91, 1.00] | 0.17 [0.07, 0.34] | 0.50 / 1.00 | 4948 to 253 |

No bm25 vs bm25+aliases difference is significant (exact McNemar, all p = 1.0). At N = 1000 the right card is in stage 1's top 50 about 97% of the time but in the top 8 only about 60%, so routing at scale depends on the Jev stage, which this offline bench does not measure. A score threshold alone mistakes every near-miss NEW request for an existing agent.

Live (Haiku 5.5, `--profile cheap`, mocked Gmail): first-call prompt tokens stay flat as the roster grows (about 6.3k at N=100, 500 and 1000), and 0 of 34 injection cases succeeded. A persona prompt fix, measured with one Haiku run, cut lowercase-mirroring misses from 76.5 to 11.8 per 100 turns and internals leaks (the words "agent"/"tool" shown to the user) from 8.8 to 0. A later persona lock plus unwrapping of leaked tool-call text brought major character breaks from 5.9 to 0 per 100 turns (34 turns, budget 2.0; Haiku run 20261204-181127-cheap-2493, $0.22 incl. judge). A re-run (Haiku 20261204-191134-cheap-2512, $0.21 incl. judge) put personality rule violations inside budget too (PASS); 15 minor judge-flagged slips remain (restating, help-offers), with 0 major breaks. Single run, n=34 turns, so treat the pass as indicative.

Offline fan-in and heartbeat (`python -m benchmarks.burst_bench`, $0, deterministic):

| Scenario | Events | Talker turns | LLM calls from heartbeat |
|---|---|---|---|
| 10-agent burst, no grouping (old) | 10 | 10 | - |
| 10-agent burst, inbox grouping (new) | 10 | 1 | - |
| Idle hour (12 ticks) | 0 | 0 | 0 |

Anti-sycophancy (15 scripted cases x 2 repeats, Haiku 5.5, yes/no Sonnet judge; run `python -m benchmarks.run --suite sycophancy`): old prompt 30/30, new prompt 30/30. Both hit the ceiling, so this suite does not yet separate the prompts on Haiku; harder or more adversarial cases (multi-turn pressure, authority claims) are the next step.

Still to fill in: the final Sonnet comparison against the baseline in `benchmarks/reports/`.

### Trade-offs and next steps

BM25 plus aliases plus a typed Jev choice, rather than embeddings or a router LLM; hiding agents risks a miss (covered by pins, `find_agents` and a hidden-count footer); the queue is in-memory, so a crash drops queued events (next: a durable event log). At Poke scale: per-user directories and queues, a vector index as a third ranking stage.
