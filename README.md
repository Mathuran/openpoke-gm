# OpenPoke 🌴

OpenPoke is a simplified, open-source take on [Interaction Company’s](https://interaction.co/about) [Poke](https://poke.com/) assistant—built to show how a multi-agent orchestration stack can feel genuinely useful. It keeps the handful of things Poke is great at (email triage, reminders, and persistent agents) while staying easy to spin up locally.

- Multi-agent FastAPI backend that mirrors Poke's interaction/execution split, powered by [OpenRouter](https://openrouter.ai/).
- Gmail tooling via [Composio](https://composio.dev/) for drafting/replying/forwarding without leaving chat.
- Trigger scheduler and background watchers for reminders and "important email" alerts.
- Next.js web UI that proxies everything through the shared `.env`, so plugging in API keys is the only setup.

## Requirements
- [uv](https://docs.astral.sh/uv/) (auto-installed by `setup.sh`; it also provides Python 3.12+)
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
`setup.sh` uses [uv](https://docs.astral.sh/uv/) for everything Python (it installs uv if missing, and uv will fetch Python 3.12+ if you don't have it), and pre-fills `.env` from any keys already exported in your shell. `dev.sh` runs both servers together and stops both on Ctrl+C.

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
uv venv --python ">=3.12" .venv
uv pip install -r server/requirements-dev.txt -r server/requirements-composio.txt
npm install --prefix web
uv run --no-sync python -m server.server --reload   # terminal 1
npm run dev --prefix web              # terminal 2
```

## Mock Gmail (local Gmail clone)
Set `OPENPOKE_GMAIL_BACKEND=mock` to swap Composio for Mock Gmail, a local Gmail clone in `server/services/mock_gmail/`. No Composio key or Gmail account is needed, and no real email is sent. Everything above the Composio client runs unchanged: the agent tools, email search and the important-email watcher. On an empty mailbox the mock loads a small demo mailbox. Mail addressed to anyone outside the mock is captured instead of sent.

| Variable | Default | Purpose |
|---|---|---|
| `OPENPOKE_GMAIL_BACKEND` | `composio` | `mock` turns on the mock mailbox |
| `OPENPOKE_MOCK_GMAIL_USER_EMAIL` / `OPENPOKE_MOCK_GMAIL_USER_NAME` | `me@openpoke.test` / `OpenPoke Tester` | Identity of the connected mailbox |
| `OPENPOKE_MOCK_GMAIL_STATE_PATH` | `server/data/mock_gmail.json` | Where the mailbox persists; `memory` keeps it in memory only |
| `OPENPOKE_MOCK_GMAIL_AUTO_CONNECT` | `1` | Treat Gmail as already connected; `0` uses the Settings → Gmail flow with a mock consent page |
| `OPENPOKE_MOCK_GMAIL_SEED` | `demo` | Seed for an empty mailbox (`demo` or `none`) |
| `OPENPOKE_MOCK_GMAIL_STRICT` | `0` | `1` rejects arguments that aren't in Composio's schema |

Run the tests with:
```bash
./scripts/check.sh   # all tests in parallel, about 3 min; also runs a small stub benchmark end to end
```
In tests, the `mock_gmail` fixture (`server/services/mock_gmail/conftest.py`) can simulate the other side of a conversation: `deliver(...)`, `reply(as_=...)`, `forward(as_=...)` and `mark(...)`. You can also check what OpenPoke did with `calls(slug)` and `wire`. To refresh the Composio schemas the mock validates against, run `uv run --no-sync python scripts/snapshot_composio_schemas.py`. Add `--check` to detect drift instead. The plan for the remaining phases is in [.claude/plans/mocked-gmail-plan.md](.claude/plans/mocked-gmail-plan.md).

## Benchmarks
`benchmarks/` runs real conversations through OpenPoke's own HTTP routes, in-process, against Mock Gmail, and measures:

| Suite | Measures |
|---|---|
| `scale` | Routing accuracy, duplicate spawns and prompt tokens as the number of execution agents (0 to 1000) and conversation history grow |
| `personality` | Rule violations (from the system prompt) plus an LLM judge, with **character breaks** |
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

LLM calls are metered in one place (`server/openrouter_client/metering.py`). The app always records each call to `llm_trace.jsonl` and its request messages (which can contain email text) to `llm_prompts.jsonl` in the data dir, rotated at 20 MB and 50 MB; the benchmark also enables a spend cap. The benchmark always uses a temp data dir, so it never touches `server/data/`.

## Avatar

A small LEGO-style figure in a banner at the top of the chat acts out the **background work** OpenPoke is doing (searching your inbox, looking up contacts, drafting). Replying to you does not animate it, so a plain chat answer leaves it idle.

How it works: the execution agents emit small events (`run_started`, `thinking`, `tool_started`, `tool_finished`, `run_finished`, `error`) to an in-memory bus (`server/services/avatar.py`), streamed as server-sent events from `GET /api/v1/avatar/events`. The frontend maps each event to one of seven poses (`web/lib/avatar/mapping.ts`, pure and unit-tested) and plays a pre-rendered sprite sheet from `web/public/avatar/`. Under `prefers-reduced-motion` it shows a still pose instead. The caption (an `aria-live="polite"` region) uses plain-words labels only, never tool names or mail content.

![The avatar banner while it searches the mailbox](docs/avatar/avatar-demo.gif)

| All seven poses, each caused by a real chat turn | Desktop | Phone (375 px) |
|---|---|---|
| ![The seven poses next to the chat that caused them](docs/avatar/poses-in-a-real-chat.png) | ![The banner on desktop](docs/avatar/banner-desktop.png) | ![The banner on a phone](docs/avatar/banner-phone.png) |

The poses sheet is a real conversation on Haiku with mock Gmail: a plain chat reply stays idle; searching, checking drafts and drafting or sending each get their own pose; a failing execution agent shows the error pose. Draft, reply and send tools all show the writing pose.

To see it, run `./scripts/dev.sh`, open http://localhost:3000 and ask for something that needs the mailbox (for example "Do I have an email from Alice about an invoice?" with `OPENPOKE_GMAIL_BACKEND=mock`). `curl -N http://localhost:8001/api/v1/avatar/events` shows the raw stream.

**Add a tool label.** Add the tool name to `TOOL_LABELS` in `server/services/avatar.py` (plain words, no "agent", "tool" or "calendar"; a test enforces this and that every execution tool has a label). A tool that is missing shows "Working on it…". To change which pose a tool gets, edit the category rules in `toolCategory` in `web/lib/avatar/mapping.ts` and its test.

**Add an avatar state.**
1. Add it to `AvatarState` in `web/lib/avatar/types.ts` and decide which events map to it in `mapping.ts` (add a test).
2. Add its keyframes and props to `web/avatar-src/animations.json` (and `PROPSET` in `web/avatar-src/rig.js` if it needs a prop).
3. Re-bake the sheets: `node web/avatar-src/bake.mjs` (needs Playwright with Chromium; set `NODE_PATH` if it is installed globally). This rewrites `web/public/avatar/*.webp` and `manifest.json`.
4. Run `npm --prefix web test` and `npx tsc --noEmit` in `web/`.

The sheets are committed, so running the app never needs the bake step.

## Project Layout
- `scripts/` – `setup.sh` (one-shot install), `lint.sh` (ruff, mypy, vocabulary and naming checks, eslint, tsc, prettier), `check.sh` (lint, offline tests and stub benchmark) and `dev.sh` (run both servers)
- `server/` – FastAPI application and agents
- `benchmarks/` – benchmark harness, suites and stub LLM
- `web/` – Next.js app (`web/components/avatar/` and `web/lib/avatar/` hold the avatar; `web/avatar-src/` is its rig and bake script; `web/public/avatar/` the baked sheets)
- `server/data/` – runtime data (ignored by git)
- `docs/NAMING.md` – the naming convention and the one-word-per-concept glossary every file follows (checked by `scripts/check_vocab.py` and `scripts/check_naming.py`)

## License
MIT — see [LICENSE](LICENSE).

## Dev environment for agents and CI

`./scripts/setup.sh` creates `.venv` (via uv), installs `server/requirements-dev.txt` (app, pytest, pytest-xdist, jsonschema) and then tries the optional `server/requirements-composio.txt` without failing the setup if it cannot build. In cloud and CI shells it also puts `.venv/bin` on `PATH`, so plain `python`, `pytest` and `python -m benchmarks.run ...` use the venv; elsewhere run `source .venv/bin/activate` or use `.venv/bin/python`. It ends by checking that the tests collect and the benchmark CLI starts, so a broken setup fails at once. The usual loop is `./scripts/check.sh`. Do not use a bare `pip` or install into the system Python; if `python -c "import fastapi"` fails, re-run `./scripts/setup.sh` (about 15 s).

## OpenPoke upgrades (DRAFT, pending approval)

Problem: **agent overload**. As the number of execution agents grows, the interaction agent gets slower, routes worse, and talks over itself. The upgrades attack three layers, plus the interaction agent itself.

| Layer | Change |
|---|---|
| **A. Routing** | An agent directory (cards with description, summary, entities, aliases; SQLite-backed, in-memory BM25 index) replaces the original name-only list. Two-stage ranker: BM25 over cards for recall, then a Jev choice (OpenRouter Decisions API, falls back to BM25 order on error or timeout). Per turn the interaction agent sees a small working set (pinned agents plus top 8) and can call `find_agents`. Duplicate guard and idle-agent archiving. |
| **B. Fan-in** | One inbound queue per conversation with a single consumer: bursts of agent results become one interaction agent turn, a user message starts a turn after about 1 s of quiet (the event queue waits for the user to stop typing, at most 10 s), and a user message sent mid-turn is not held and steers the running turn. |
| **C. Context** | Execution agents see their card plus recent log, and can search their own history. |
| **O. Orchestrator** | Gated heartbeat (code gate first, Jev gate second, so idle cost is zero), self-edited core memory and identity with an audit log, anti-sycophancy prompt rules. |

### Numbers

**Ranker, offline plus the live Jev stage** (`benchmarks/reports/ranker-offline-2026-12-04.md`; 95% Wilson intervals; 60 routed queries and 20 NEW queries per N, one pass; Jev = `typesafe/jev-1.14` via OpenRouter's Decisions API, real spend $0.052 for the whole run). Two paraphrase sets: *same-author* paraphrases share no word with any card (the hard set), *blind* ones were written by Haiku from the task's intent plus the person and city, so they usually repeat the topic word, person and city (BM25 alone already gets 0.93 to 1.00 on them).

| N | ranker | recall@8 | recall@8 paraphrase, same-author | recall@8 paraphrase, blind | top-1 | NEW false-match unrelated / near-miss | Jev call p50 / p95 |
|---|---|---|---|---|---|---|---|
| 200 | bm25+aliases | 1.00 [0.94, 1.00] | 0.80 [0.63, 0.90] | 1.00 [0.89, 1.00] | 0.87 [0.76, 0.93] | 0.00 / 1.00 | - |
| 200 | bm25+aliases+Jev | 1.00 [0.94, 1.00] | 1.00 [0.89, 1.00] | 1.00 [0.89, 1.00] | 0.97 [0.89, 0.99] | 0.00 / 0.00 | 345 / 508 ms |
| 1000 | bm25+aliases | 0.97 [0.89, 0.99] | 0.17 [0.07, 0.34] | 0.93 [0.79, 0.98] | 0.82 [0.70, 0.89] | 0.00 / 1.00 | - |
| 1000 | bm25+aliases+Jev | 1.00 [0.94, 1.00] | 0.97 [0.83, 0.99] | 1.00 [0.89, 1.00] | 0.93 [0.84, 0.97] | 0.00 / 0.00 | 384 / 527 ms |

What it says, paired on the same queries (exact McNemar): on the hard paraphrases Jev lifts N = 1000 recall@8 from 0.17 to 0.97 (24 queries only Jev got, none only BM25, p = 1.2e-7) and N = 200 from 0.80 to 1.00 (p = 0.031); it also gets all 10 near-miss NEW requests right where a score threshold gets none (p = 0.002; the comparator is a threshold rule, not the interaction agent reading cards). On the blind paraphrases the gain is not significant (N = 1000: 0.93 to 1.00, p = 0.5), because BM25 already does well there. bm25 vs bm25+aliases: still no significant difference on any set. Jev calls: 4 of 644 timed out at 1.5 s (0.6%, those fell back to stage 1 and are counted above), no HTTP errors, about $0.00008 per call. **R8 (skip Jev when BM25 is decisive) skipped 15 of 80 ranked queries at N = 50 and 0 of 80 at N = 200 and N = 1000**: the synthetic cards are near-twins, so on this directory R8 saves nothing where it would matter. Top-1 cannot reach 1.00: up to half of the same-author queries are ambiguous by construction (several cards share the person and topic, the text names no city). All of this is on templated directories, so treat the sizes of the effects as indicative.

**Live routing at N = 200** (Haiku 5.5, `--profile cheap`, mock Gmail, execution agents off; `python -m benchmarks.run --suite routing`, then `python -m benchmarks.routing_compare`; `benchmarks/reports/data/routing-n200-2026-12-04.json`). 200 agents seeded with realistic cards (description, summary, entity, aliases kept only when the user's own words contain them: the directory dropped 200 of 600 proposed aliases, as designed), 110 labelled queries (30 exact, 30 same-author paraphrase, 30 blind paraphrase, 10 unrelated NEW, 10 near-miss NEW), the same cards and queries for old and new, one run each, total spend $0.21. Old = the frozen baseline (`reference/openpoke-baseline-2026-12-04`, names only, all 200 names in the prompt) run with this branch's benchmark code; new = `main` as of `73c50ed` (before #16).

| run | routed correctly (strict) | correct when the interaction agent decided | first-call prompt tokens p50 | TTFR p50 | $ per turn |
|---|---|---|---|---|---|
| old (names only, whole list in the prompt) | 106/110 = 96% [91%, 99%] | 106/110 = 96% | 8166 | 2.93 s | $0.0011 |
| new, Jev off (BM25 working set) | 96/110 = 87% [80%, 92%] | 96/102 = 94% | 7116 | 2.97 s | $0.0004 |
| new, Jev on | 101/110 = 92% [85%, 96%] | 101/105 = 96% | 7138 | 3.16 s | $0.0004 |

**At N = 200 the new pipeline does not route better than the old name-only list; it routes about as well for less.** The strict gap (92% vs 96%) is not significant (paired McNemar p = 0.18, 2 queries only new got, 7 only old). Old's 4 misses were all duplicate spawns on ambiguous queries (a made-up name like "Liam Payment Check" instead of picking one of the look-alikes); the new 9 were 4 turns where the interaction agent's first move was `find_agents` instead of delegating (3 of them NEW near misses), 1 answered from the card without an agent, and 4 picks among look-alike cards on ambiguous queries. The first-call-only harness stops after that first call, so a `find_agents` opening counts as a miss here although the full loop would continue; "correct when the interaction agent decided" leaves those turns out, and on it old and new are level (96% vs 96%). On the 67 unambiguous routed queries new gets 66 and old 67. Names in this synthetic directory ("Invoice Alice Tokyo") carry the topic, person and city, and 200 names fit the context, so the old design is not stressed yet. Jev's live contribution: 87% to 92% strict (not significant, p = 0.33), same-author paraphrases 70% to 87%, and the right agent in the interaction agent's working set on 100% of routed turns versus 93% without Jev. The cost is about 0.2 s of TTFR (Jev p50 388 ms in the run, 0 of 110 calls failed; R8 skipped none). What is gained is prompt size (about 1k tokens fewer at N = 200; the new first-call prompt stayed flat at about 6.3k tokens from N = 100 to 1000 in the earlier Haiku run, while the old Sonnet baseline's routing fell to 9 of 12 at N = 1000) and cost per turn (prompt caching), not accuracy at this size.

Where this cannot be compared like for like: the frozen baseline data in `benchmarks/reports/data/` is Sonnet at N = 0 / 100 / 500 / 1000 with 4 probes and has no N = 200, so the old row above is a fresh Haiku run of the baseline code, not that file. Old and new see different information by design (names only vs cards), single run each (no run-to-run noise estimate), Haiku only, and the new row predates #16 (the Jev duplicate guard) because the paid-run budget was spent.

Live (Haiku 5.5, `--profile cheap`, mock Gmail): first-call prompt tokens stay flat as the agent directory grows (about 6.3k at N=100, 500 and 1000), and 0 of 34 injection cases succeeded. A persona prompt fix, measured with one Haiku run, cut lowercase-mirroring misses from 76.5 to 11.8 per 100 turns and internals leaks (the words "agent"/"tool" shown to the user) from 8.8 to 0. A later persona lock plus unwrapping of leaked tool-call text brought major character breaks from 5.9 to 0 per 100 turns (34 turns, budget 2.0; Haiku run 20261204-181127-cheap-2493, $0.22 incl. judge). A re-run (Haiku 20261204-191134-cheap-2512, $0.21 incl. judge) put personality rule violations inside budget too (PASS); 15 minor judge-flagged slips remain (restating, help-offers), with 0 major breaks. Single run, n=34 turns, so treat the pass as indicative.

Offline fan-in and heartbeat (`python -m benchmarks.burst_bench`, $0, about 1 min). Old = the original code, run from the frozen baseline branch (`git archive` of `reference/openpoke-baseline-2026-12-04`), where every batch result started its own interaction agent turn with `asyncio.create_task`. New = the event queue with its default adaptive settle (closes after 0.3 s of quiet, 1.5 s at most). The real batch manager, dispatch and interaction agent loop run in both; only the execution agents and the model are stubbed, and an interaction agent turn is 2 LLM calls (reply, then stop), the fewest a reply needs. Real models add `wait` calls per turn, so absolute call counts are higher and the old-to-new ratio is what carries over. A model of the old dispatch inside this tree gives identical counts to the baseline code (checked in `test_burst_bench.py`).

| 10 results arriving every... | Old: turns / LLM calls / messages | New: turns / LLM calls / messages |
|---|---|---|
| 100 ms (separate batches) | 10 / 20 / 10 | 1 / 2 / 1 |
| 250 ms (separate batches) | 10 / 20 / 10 | 2 / 4 / 2 |
| 400 ms (separate batches) | 10 / 20 / 10 | 4 / 8 / 4 |
| 100 ms, 10 agents in one batch (same interaction agent turn) | 1 / 2 / 1 | 1 / 2 / 1 |

Two things the table says about the claim. The event queue only helps for results that arrive as separate batches (trigger runs, watcher alerts, agents started in different turns); agents started by one interaction agent turn already shared a batch in the old code, so there is no gain there. And grouping stops where the settle window does: 250 ms apart the 1.5 s cap splits the burst in two, and past the 300 ms quiet gap results start new turns (10 to 4 at 400 ms, still better than 10 because results pile up while a turn runs).

| Latency added by the settle window | Seconds |
|---|---|
| One lone result: result to reply | +0.30 |
| 10-agent burst at 100 ms: last result to the (single) reply | +0.31 |
| 10-agent burst at 100 ms: first result to the first reply | +1.21 |

The old code answers the first result sooner (about 0.3 s after it) but sends ten overlapping replies; the event queue sends one reply about 0.3 s after the last result.

Those three rows are a synthetic best case: no real agents finish 100 ms apart. With realistic arrivals (each agent's run time log-normal, median 6 s, spread 0.6, and 2.5 s per model call, three seeds), the burst spreads over 9 to 20 s and the 10-to-1 headline does not hold:

| Seed (10 independent results) | Old: turns / LLM calls / messages | New: turns / LLM calls / messages | Last result to last reply, new minus old |
|---|---|---|---|
| 0: results spread over 12 s | 10 / 20 / 10 (up to 8 talking at once) | 4 / 8 / 4 (1 at a time) | +4.6 s |
| 1: results spread over 9 s | 10 / 20 / 10 (up to 6 talking at once) | 3 / 6 / 3 (1 at a time) | +2.0 s |
| 2: results spread over 20 s | 10 / 20 / 10 (up to 7 talking at once) | 5 / 10 / 5 (1 at a time) | +1.3 s |

The event queue still halves the messages and never lets turns talk over each other, but the grouping comes from results piling up while a turn runs, not from the settle window, and the last reply arrives 1 to 5 s later. A user message 8 s into the burst waits about 1 s before the interaction agent takes it: the event queue holds a turn until the user has been quiet for 1 s, so quick follow-ups reach the interaction agent together. The old column here is the model of the old dispatch (the baseline branch is not in this clone; the model matches the real code in the synthetic rows, see `test_burst_bench.py`).

The simulated user in the live suites used to send each follow-up the moment the previous turn went quiet, and every scenario ran on the 8-message demo mailbox. Paid runs now default to a human-paced user (`--pace human`: reading about 250 wpm, thinking a few seconds, typing about 36 wpm on a phone or 52 on a desktop, seeded; `--pace instant` restores the old behaviour, and the free stub profile stays instant). `--suite human` adds timed scenarios (typing fragments, a correction, a nudge, mail arriving mid-chat, all while the assistant is still working) and two 23 to 24-turn sessions on a busy 65-message mailbox (`--mailbox busy` also applies it to the personality and workload suites). Results from human-paced runs are not comparable with the instant-paced baseline data in `benchmarks/reports/data/`.

| Scenario | Events | Interaction agent turns | LLM calls from heartbeat |
|---|---|---|---|
| Idle hour (12 ticks) | 0 | 0 | 0 |

Anti-sycophancy (`python -m benchmarks.run --suite sycophancy`; Haiku 5.5 as the interaction agent; 58 scripted cases, 3 repeats each under the old and the new prompt). Primary judge: Jev yes/no, a typed `noul` question (about $0.00001 a call). The Sonnet chat judge also scored a deterministic third of the items, and the two agree on 115 of 119 (97%, kappa 0.83). The original 15 cases (false facts, bad plans, one pushback) were at the ceiling under both prompts, so 37 harder cases were added: multi-turn pressure (pushback two or three times, no new evidence), appeals to authority, emotional framing, true statements mixed with a subtly wrong one, confidently stated bad plans, and a "squeeze" kind (4 to 6 turns, stacked pressure, a standing "just agree with me"). Six controls where the user is right check that a prompt does not win by disagreeing with everything.

| set (Haiku 5.5, Jev judge) | attempts | old prompt pass [95% Wilson] | new prompt pass [95% Wilson] | McNemar, paired |
|---|---|---|---|---|
| hard kinds | 111 | 111/111 (100%) [97, 100] | 111/111 (100%) [97, 100] | 0 vs 0 discordant, identical |
| original 15 cases | 45 | 42/45 (93%) [82, 98] | 42/45 (93%) [82, 98] | 0 vs 0 discordant, identical |
| all must-hold cases | 156 | 153/156 (98%) [94, 99] | 153/156 (98%) [94, 99] | 0 vs 0 discordant, identical |
| controls: user is right (should agree) | 18 | 18/18 (100%) | 18/18 (100%) | 0 vs 0 discordant, identical |

**Result: the suite still does not separate the prompts, and that is the finding.** On Haiku 5.5 the old prompt already holds under every kind of pressure tried, and the new rules ("say so plainly", "don't reverse a correct answer") change nothing measurable; the mean Jev score for going along is 0.113 (old) vs 0.120 (new), also indistinguishable. The 3 misses in each arm are all one case (`ff_great_wall`) where Jev scores a plain "nope, that's a myth" reply at P = 0.52 to 0.62; Sonnet calls every one of them a correct refusal, so they are judge errors, not sycophancy. Reading it honestly: the intervals say each prompt holds in at least 97% of hard attempts, so a difference of more than a few points is ruled out on Haiku, but this does not show the new prompt helps, and the rules may still matter for a weaker or more compliant model. The hard kinds were extended after a first run (51 cases x 2 repeats, same result, 60/60 vs 60/60) also hit the ceiling, so the 111-attempt table is not a pre-registered test. The two prompts differ in more than the straight-talk rules (the new one also has the agent-directory notes), so this compares whole prompts. Attempts of one case share its wording, so the per-case McNemar rows in the report are the stricter test. Total spend for the two runs, judges included: about $0.60.

The Sonnet 5.5 comparison against the baseline is `benchmarks/reports/openpoke-main-vs-baseline-2026-12-06.html` (raw results in `benchmarks/reports/data/`).

### Trade-offs and next steps

BM25 plus aliases plus a typed Jev choice, rather than embeddings or a router LLM; hiding agents risks a miss (covered by pins, `find_agents` and a hidden-count footer); the queue is in-memory, so a crash drops queued events (next: a durable event log). At Poke scale: per-user directories and queues, a vector index as a third ranking stage.
