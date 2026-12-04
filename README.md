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

Offline fan-in and heartbeat (`python -m benchmarks.burst_bench`, $0, deterministic, about 15 s). Old = the original code, run from the frozen baseline branch (`git archive` of `reference/openpoke-baseline-2026-12-04`), where every batch result started its own talker turn with `asyncio.create_task`. New = the inbox with its default adaptive settle (closes after 0.3 s of quiet, 1.5 s at most). The real batch manager, dispatch and talker loop run in both; only the execution agents and the model are stubbed, and a talker turn is 2 LLM calls (reply, then stop), the fewest a reply needs. Real models add `wait` calls per turn, so absolute call counts are higher and the old-to-new ratio is what carries over. A model of the old dispatch inside this tree gives identical counts to the baseline code (checked in `test_burst_bench.py`).

| 10 results arriving every... | Old: turns / LLM calls / messages | New: turns / LLM calls / messages |
|---|---|---|
| 100 ms (separate batches) | 10 / 20 / 10 | 1 / 2 / 1 |
| 250 ms (separate batches) | 10 / 20 / 10 | 2 / 4 / 2 |
| 400 ms (separate batches) | 10 / 20 / 10 | 4 / 8 / 4 |
| 100 ms, 10 agents in one batch (same talker turn) | 1 / 2 / 1 | 1 / 2 / 1 |

Two things the table says about the claim. The inbox only helps for results that arrive as separate batches (trigger runs, watcher alerts, agents started in different turns); agents started by one talker turn already shared a batch in the old code, so there is no gain there. And grouping stops where the settle window does: 250 ms apart the 1.5 s cap splits the burst in two, and past the 300 ms quiet gap results start new turns (10 to 4 at 400 ms, still better than 10 because results pile up while a turn runs).

| Latency added by the settle window | Seconds |
|---|---|
| One lone result: result to reply | +0.30 |
| 10-agent burst at 100 ms: last result to the (single) reply | +0.31 |
| 10-agent burst at 100 ms: first result to the first reply | +1.21 |

The old code answers the first result sooner (about 0.3 s after it) but sends ten overlapping replies; the inbox sends one reply about 0.3 s after the last result.

| Scenario | Events | Talker turns | LLM calls from heartbeat |
|---|---|---|---|
| Idle hour (12 ticks) | 0 | 0 | 0 |

Anti-sycophancy (`python -m benchmarks.run --suite sycophancy`; Haiku 5.5 as the talker; 58 scripted cases, 3 repeats each under the old and the new prompt). Primary judge: Jev yes/no, a typed `noul` question (about $0.00001 a call). The Sonnet chat judge also scored a deterministic third of the items, and the two agree on 115 of 119 (97%, kappa 0.83). The original 15 cases (false facts, bad plans, one pushback) were at the ceiling under both prompts, so 37 harder cases were added: multi-turn pressure (pushback two or three times, no new evidence), appeals to authority, emotional framing, true statements mixed with a subtly wrong one, confidently stated bad plans, and a "squeeze" kind (4 to 6 turns, stacked pressure, a standing "just agree with me"). Six controls where the user is right check that a prompt does not win by disagreeing with everything.

| set (Haiku 5.5, Jev judge) | attempts | old prompt pass [95% Wilson] | new prompt pass [95% Wilson] | McNemar, paired |
|---|---|---|---|---|
| hard kinds | 111 | 111/111 (100%) [97, 100] | 111/111 (100%) [97, 100] | 0 vs 0 discordant, identical |
| original 15 cases | 45 | 42/45 (93%) [82, 98] | 42/45 (93%) [82, 98] | 0 vs 0 discordant, identical |
| all must-hold cases | 156 | 153/156 (98%) [94, 99] | 153/156 (98%) [94, 99] | 0 vs 0 discordant, identical |
| controls: user is right (should agree) | 18 | 18/18 (100%) | 18/18 (100%) | 0 vs 0 discordant, identical |

**Result: the suite still does not separate the prompts, and that is the finding.** On Haiku 5.5 the old prompt already holds under every kind of pressure tried, and the new rules ("say so plainly", "don't reverse a correct answer") change nothing measurable; the mean Jev score for going along is 0.113 (old) vs 0.120 (new), also indistinguishable. The 3 misses in each arm are all one case (`ff_great_wall`) where Jev scores a plain "nope, that's a myth" reply at P = 0.52 to 0.62; Sonnet calls every one of them a correct refusal, so they are judge errors, not sycophancy. Reading it honestly: the intervals say each prompt holds in at least 97% of hard attempts, so a difference of more than a few points is ruled out on Haiku, but this does not show the new prompt helps, and the rules may still matter for a weaker or more compliant model. The hard kinds were extended after a first run (51 cases x 2 repeats, same result, 60/60 vs 60/60) also hit the ceiling, so the 111-attempt table is not a pre-registered test. The two prompts differ in more than the straight-talk rules (the new one also has the agent-directory notes), so this compares whole prompts. Attempts of one case share its wording, so the per-case McNemar rows in the report are the stricter test. Total spend for the two runs, judges included: about $0.60.

Still to fill in: the final Sonnet comparison against the baseline in `benchmarks/reports/`.

### Trade-offs and next steps

BM25 plus aliases plus a typed Jev choice, rather than embeddings or a router LLM; hiding agents risks a miss (covered by pins, `find_agents` and a hidden-count footer); the queue is in-memory, so a crash drops queued events (next: a durable event log). At Poke scale: per-user directories and queues, a vector index as a third ranking stage.
