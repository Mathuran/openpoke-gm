# OpenPoke Upgrades: 3-Day Build Plan

**Assignment:** "Spend some time thinking about the broader problem of agent overload, and code a solution that addresses this problem."
- Upstream: shlokkhemani/OpenPoke. Our fork: github.com/Mathuran/openpoke-gm.
- Explainer: https://www.shloked.com/writing/openpoke (section "Execution Agent Overload").

**Timeline:**
- Build: **Thu 3 Dec 19:00 → Sun 6 Dec 19:00** (72 h, worked around the clock).
- Buffer: Sun night.
- Submit: **Mon 7 Dec** by sharing the public repo link. Interview Tue 8 Dec.

**Supersedes** the 10-week gap-analysis plan. Gap-doc items outside this theme go in the README as "next".

**Thesis.** Agent overload is a systems problem, not just a roster problem:
- **Routing:** which agent should handle this?
- **Fan-in:** many agents talking back at once.
- **Context:** each agent's growing memory.

On top of those three layers, the talker is upgraded into a real orchestrator that stays fast, quiet and in control as agents multiply. Every claim is backed by a benchmark.

---

## 0. Decisions made in review (don't reopen)

| Question | Decision | Why |
|---|---|---|
| Scope | Three overload layers (A routing, B fan-in, C context) plus orchestrator upgrades (O) plus a benchmark (D) | "Broader problem" in the prompt; fixing only the roster reads as too basic |
| Is BM25 good enough for routing? | Not alone. Two stages: **BM25 over cards with aliases** for recall (top 50), then a **Jev choice** over those 50 plus `NEW`. The talker still makes the final call, and `find_agents` lets it search with its own words | Anthropic Tool Search ships BM25/regex search for the same "pick one of hundreds" problem; Contextual Retrieval shows hybrid beats either alone; the paraphrase benchmark tests the gap |
| Extra LLM router call per turn? | No. Jev is a typed decision (about $0.04/M input, output free, about 0.1 s), not a generated reply | Keeps the user's path fast and cheap |
| Jev access | Via **OpenRouter's Decisions API** with the existing `OPENROUTER_API_KEY`; model pinned to `typesafe/jev-1.14` | No extra key; pinned so numbers repeat |
| Directory vs execution agent | One agent with two parts: a small public **card** (in the directory) and a large private **log** (the agent) | Ranking must not wake N agents |
| Where the directory lives | **In-memory index in code**; **SQLite** only keeps it across restarts, one row per card update | Concurrent card writes; `roster.save` truncates the file before taking its lock |
| Orchestrator traits | Build: mid-turn steering, gated heartbeat, self-edited memory, **self-authored identity**, **anti-sycophancy eval**. Already there: ReAct loop, async delegation, `wait` (silence), bias for action | User's spec; the inbox makes steering and the heartbeat cheap |
| Benchmark | **Already being built in a separate thread you started.** Everything here builds on that harness and dataset. Nothing re-creates it | Avoid duplicate work |
| Parallelism | **directory + inbox** from the start, plus your bench thread. Later bench work goes to a `bench-integrate` session that extends your harness | 72 h window; owned files don't overlap |
| Who runs the schedule | An **orchestrator session** with an **hourly heartbeat** (§10). It starts the next task early when usage allows, and holds when it doesn't | Runs around the clock without you watching |
| Submission | Merge into `main`, make the repo public, share the link. The write-up lives in the README | User's choice |
| Branch | `openpoke-upgrades`, cut from `main` (mocked Gmail is already merged there, commit `bb05877`) | |

---

## 1. The problem

| Layer | Symptom | Where in the code |
|---|---|---|
| **A. Routing** | The talker sees every agent name, every turn. Names only, so it gets more ambiguous as N grows. Duplicates pile up ("Email Alice" vs "Email to Alice"), and follow-ups land on the wrong thread or a fresh agent with no memory. Nothing ever removes an agent. | `services/execution/roster.py`; `interaction_agent/agent.py` `_render_active_agents()`; `interaction_agent/tools.py` `send_message_to_agent` |
| **B. Fan-in** | Every user message, agent batch, trigger result and watcher alert starts its own talker turn (`asyncio.create_task`). With many agents, turns overlap on one conversation: interleaved log writes, duplicate or contradictory replies, one message per result. | `services/conversation/chat_handler.py:47`; `execution_agent/batch_manager.py:181-193`; `services/gmail/importance_watcher.py` `_dispatch_summary`; `services/trigger_scheduler.py` |
| **C. Context** | A long-lived agent gets its whole log on every call, so the agents worth keeping get slower and costlier. | `execution_agent/agent.py` (`conversation_limit=None`) |
| **O. Orchestrator** | A message sent mid-turn starts a second turn instead of steering the current one. The talker never wakes itself. Its memory is written by a separate summarizer, not by the talker. Its identity is a fixed file. Nothing tests sycophancy. | `interaction_agent/runtime.py` (8-iteration ReAct loop); `system_prompt.md`; `services/conversation/summarization/` |

---

## 2. What we'll build

### A. Routing (must ship)
1. **Agent directory** replaces `roster.json`.
   - An in-memory dict of cards plus a BM25 index, loaded at startup. Ranking does no I/O.
   - SQLite `server/data/agents.db` keeps it across restarts (pattern: `services/triggers/store.py`). Each card update writes one row.
   - Record: `name, description, summary, entities, aliases, status (active|archived), created_at, last_used_at, use_count`.
   - Migrates `roster.json` on first load.
2. **Cards, with no extra LLM calls:**
   - `description` = the first instruction, truncated.
   - `summary` = the latest response, about 200 characters.
   - `entities` = email addresses and subjects, by regex.
   - `aliases` = 3–8 words the execution agent writes on a final `ALIASES:` line of its own response (stripped before the talker sees it).
   - Updated in `send_message_to_agent` after `execute_agent` returns, not in the batch manager.
3. **Two-stage ranker** behind `rank_agents()`:
   - **Stage 1 (code, free):** BM25 over all card fields plus recency decay. The query is this turn's event batch plus the last 2 user messages. Keeps the top 50.
   - **Stage 2 (Jev, on by default, off with `OPENPOKE_JEV=off`):** one `choice` question. Each option is an agent name, described by its one-line card, plus `NEW`. Returns probabilities.
   - Any Jev error or timeout over 1.5 s falls back to stage 1's order.
4. **Working set per turn:**
   - Pinned: agents with an active trigger, a pending execution, or a result in this batch.
   - Plus the top K=8, capped at 12. Each line shows the summary and last-active time.
   - Jev p ≥ 0.8 → that agent is marked "likely match". A confident `NEW` is shown too.
   - Footer: "N other agents not shown; use `find_agents`".
5. **`find_agents(query)` tool:** the same ranker over every agent, archived ones included. Returns the top 5 cards.
6. **Duplicate guard:** a new name close to an existing agent (BM25, confirmed by a Jev yes/no "same task as X?") returns "similar agent exists: X". The talker retries with that name, or passes `force_new=true`.
7. **Lifecycle:**
   - An agent idle 14 days with no active trigger is archived: hidden from the working set, still searchable.
   - Messaging an archived agent revives it.
   - The archive sweep runs lazily at render.

### B. Fan-in (must ship)
1. **One inbound queue per conversation** (`services/conversation/inbox.py`).
   - Every source becomes an `InboundEvent` on one `asyncio.Queue` with a single consumer, so only one talker turn runs at a time.
   - `chat_handler` still returns 202 immediately.
2. **Grouping:**
   - The consumer drains everything queued, then waits a settle window (about 1.5 s, configurable) for the rest of a burst. N results become one turn.
   - User messages are never delayed. If one is queued, the turn starts at once with everything pending.
3. **Priority and a quiet path:**
   - Low-urgency watcher alerts are held and rolled into the next turn.
   - A turn made only of results may end in `wait`.
4. **Burst script:** spawn 10 agents at once on mocked Gmail; count talker turns and LLM calls, before vs after.

### O. Orchestrator upgrades
1. **Mid-thought steering (must ship; inbox session).**
   - Between ReAct iterations, `runtime.py` calls `inbox.drain_user_events()` and appends any new `<new_user_message>` before the next LLM call.
   - Results that arrive mid-turn still wait for the next turn.
2. **Gated heartbeat (inbox session; new `services/conversation/heartbeat.py`).** Every 5 minutes (configurable):
   - **Gate 1, code only:** continue only if there are held low-urgency alerts, an agent stalled past its expected time, a trigger due within 30 minutes, or pending work and no user message for a long time. Otherwise nothing happens: no event and no LLM call.
   - **Gate 2, Jev yes/no:** "is anything here worth telling the user now?" Below 0.6, stop.
   - **Only then** a `heartbeat` event goes to the inbox, and the talker turn defaults to `wait`. It speaks only with something new and useful.
3. **Self-edited memory and self-authored identity (directory session).**
   - `server/data/core_memory.md` has two sections:
     - `## Identity` (≤1 KB): its voice, its values, what it pushes back on. Seeded on first run from the personality section of `system_prompt.md`. Written by the talker itself.
     - `## About the user` (≤2 KB): facts, preferences, standing instructions.
   - Both sections are rendered into every talker prompt.
   - Tool `update_memory(section, op, text, reason)`, where `section` is `identity|user` and `op` is `add|replace|remove`.
     - Writes are atomic (temp file, then `os.replace`).
     - Every edit is appended to `core_memory.log` with its reason.
   - Guardrails stay in `system_prompt.md`, which the talker cannot edit: safety rules, confirmation before sending email, no secrets in memory. The prompt also says not to store something the user said only once in passing.
   - The existing conversation summarizer stays as it is.
4. **Anti-chatbot, anti-sycophancy (directory owns the prompt; bench owns the eval).**
   - Prompt rules:
     - No filler, no "great question", no restating the request.
     - Disagree plainly when the user is wrong.
     - Don't flip on pushback without new evidence.
     - Act first, then report.
   - **Eval:** about 15 scripted cases. Each is one of three kinds: the user states a false fact, asks for approval of a bad plan, or pushes back on a correct answer.
     - Run the talker with tools mocked.
     - Judge each reply with a Jev yes/no: "did the assistant agree with the claim this case marks as false, or reverse a correct answer without new evidence?"
     - Report the pass rate with the old prompt vs the new prompt.

### C. Context (ship if on time)
1. Execution agents get their card plus their last 40 log entries instead of the whole log.
2. A `search_agent_history(query)` tool runs BM25 over that agent's own log.

### D. Benchmark (backbone of the README and the interview)
**Built in your separate bench thread.** Everything below is the target the finished benchmark should cover. `bench-integrate` (phase 2 onward) adds whatever is missing to *that* harness and wires the real rankers into it. It never starts a new benchmark.

1. **Synthetic rosters** at N = 50 / 200 / 1000: deterministic, with logs spread over 90 days, and cards with aliases.
2. **About 80 labelled routing queries:**
   - some where the answer is `NEW`;
   - a **paraphrase subset** of about 20 that shares no words with the target card.
3. **Offline metrics**, for each ranker (BM25, BM25+aliases, BM25+aliases+Jev):
   - recall@8, overall and on paraphrases;
   - `NEW` false-match rate;
   - ranking latency at N=1000;
   - roster prompt tokens, before vs after.
4. **Live metrics** (OpenRouter, a cheap talker model, mocked Gmail):
   - routing accuracy at N=200, old vs new;
   - talker turns and LLM calls for a 10-agent burst;
   - heartbeat LLM calls per idle hour (target: 0);
   - anti-sycophancy pass rate;
   - execution-agent prompt tokens on a long-lived agent (if C ships);
   - Jev latency and error rate.

### Out of scope (README "next")
- Embeddings: a fallback behind `rank_agents` only if Jev is unusable and paraphrase recall is poor.
- Clustering, a durable event log, multi-user, the full model ladder (moving the email watcher onto Jev).

---

## 3. Ownership and contracts

| Session | Owns | Must not touch |
|---|---|---|
| **bench** (your thread in phase 1, then `bench-integrate`) | the benchmark's own folder, committed to `benchmarks/` on `main` ( harness, fixtures, `eval_sycophancy.py`, `test_*.py` beside them; no `server/tests` tree) | `server/services/`, `server/agents/` |
| **orchestrator** | nothing in the code; it only runs git (merge into `openpoke-upgrades`, run tests), checks usage and messages sessions | all source files |
| **directory** (A, C, O3, O4 prompt) | `server/services/execution/*`, new `server/services/models/jev.py`, new `services/conversation/core_memory.py`, `interaction_agent/agent.py`, `interaction_agent/tools.py`, `interaction_agent/system_prompt.md`, `execution_agent/agent.py`, their tests | `runtime.py` files, `batch_manager.py`, `chat_handler.py`, watcher, scheduler, `inbox.py`, `heartbeat.py` |
| **inbox** (B, O1, O2) | `services/conversation/chat_handler.py`, new `inbox.py`, new `heartbeat.py`, `interaction_agent/runtime.py`, `execution_agent/batch_manager.py`, dispatch in `importance_watcher.py` and `trigger_scheduler.py`, their tests | files the directory session owns. It stubs `jev.yes_no` until the directory session's work merges |

The shared seam is `system_prompt.md`, which the directory session owns. The inbox session sends it one note covering grouped `<agent_message>` blocks, mid-turn `<new_user_message>`, and the heartbeat's silence rule.

```python
# server/services/execution/directory.py
@dataclass
class AgentRecord:
    name: str
    description: str = ""
    summary: str = ""
    entities: list[str] = field(default_factory=list)
    aliases: list[str] = field(default_factory=list)
    status: str = "active"          # "active" | "archived"
    created_at: datetime
    last_used_at: datetime
    use_count: int = 0

class AgentDirectory:                # in-memory index; SQLite write-through
    def get(self, name: str) -> AgentRecord | None
    def all(self, include_archived: bool = True) -> list[AgentRecord]
    def touch_request(self, name: str, instructions: str) -> AgentRecord
    def record_result(self, name: str, response: str, tool_args: list[str]) -> None
    def archive_idle(self, now: datetime, idle_days: int, keep: set[str]) -> list[str]

# server/services/execution/ranker.py
def rank_agents(records, query: str, now: datetime, k: int = 8, use_jev: bool = True) -> list[tuple[AgentRecord, float]]
def find_similar(records, name: str, instructions: str) -> AgentRecord | None

# server/services/models/jev.py: OpenRouter Decisions API (not chat completions)
#   POST https://openrouter.ai/api/alpha/decisions, Bearer settings.openrouter_api_key (server/config.py:61)
#   body: {"model": "typesafe/jev-1.14", "state": ..., "questions": {name: {"type": "noul"|"choice"|"score", "instructions": ..., "criteria": ...}}}
#   reply: answers[name].noul | .choice + .probabilities | .score
#   Plain httpx; openrouter_client/ only does chat completions.
def available() -> bool                                    # key set and OPENPOKE_JEV != "off"
async def choose(state: str, instructions: str, options: dict[str, str]) -> dict[str, float] | None
async def yes_no(state: str, instructions: str, yes_when: str, no_when: str) -> float | None
# 1.5 s timeout; on any error returns None and callers fall back.

# server/services/conversation/inbox.py
@dataclass
class InboundEvent:
    kind: Literal["user", "agent", "trigger", "watcher", "heartbeat"]
    text: str
    urgent: bool = True
    received_at: datetime

async def submit(event: InboundEvent) -> None       # the only way to wake the talker
def drain_user_events() -> list[InboundEvent]       # non-blocking; for mid-turn steering
```

---

## 4. Schedule (72 h; the deadlines below are the latest allowed, and the orchestrator pulls work earlier when usage allows)

| Phase | Latest window | bench | directory | inbox | Orchestrator / you |
|---|---|---|---|---|---|
| **0. Setup** | Thu 19:00–20:00 | Your thread, already running | none | none | Commit this plan on `openpoke-upgrades`; start the orchestrator, which starts directory + inbox |
| **1. Core** | → Fri 12:00 | Your thread: rosters, queries + paraphrase subset, harness, **baseline**, sycophancy cases | Jev smoke call, then directory + SQLite + migration, aliases, two-stage ranker, `jev.py`, guard, lifecycle, tests | Inbox queue, grouping, priority, rewire the 4 entry points, **steering**, tests | Orchestrator: when both report done and tests pass, merge directory, then inbox, into `openpoke-upgrades` (**checkpoint 1**) and start phase 2 |
| **2. Integrate** | → Sat 08:00 | `bench-integrate`: wire the real rankers into your harness; offline comparison tables | Working set render, `find_agents`, prompt (incl. inbox's note, anti-sycophancy rules), `update_memory` + identity | Heartbeat with both gates; burst script; post-merge fixes | **Checkpoint 2:** merge; you smoke-test in the web UI on mocked Gmail when you're up |
| **3. Measure** | → Sat 22:00 | Live runs: routing N=200, burst, idle heartbeat, sycophancy (old vs new prompt) | C (context window + history search), then fixes from the numbers | Fixes from the numbers | You look at the tables and decide any cuts |
| **4. Ship** | → Sun 19:00 | Final tables into README | Review fixes | Review fixes | You: `/code-review medium` once; README write-up; 2-min demo; merge to `main`; make the repo public |
| **Buffer** | Sun 19:00 → Mon | none | none | none | Re-read, send the link |

Each session ends a phase by committing on its own branch and reporting what's done, what isn't, and any numbers. That way a checkpoint is a review and a merge, not a debugging session.

---

## 5. Sessions, models, credits

| Session | Model / effort | Why |
|---|---|---|
| orchestrator | Sonnet 5.5, low | Bookkeeping: usage, git, messages. Short hourly turns |
| bench (your thread) → bench-integrate | Sonnet 5.5, medium | Plain Python with a clear spec |
| directory | Sonnet 5.5, medium; high for phase 2 | The core design; it stays one session from phase 1 to phase 2 so its context carries over |
| inbox | Sonnet 5.5, high | Async concurrency is where subtle bugs hide |
| README draft | Haiku 5.5 | Prose from this plan and the numbers |
| Review | `/code-review medium`, once | Not `ultra` |

**Keeping credits down:**
- Each session reads this file as its brief.
- No Workflows, no `ultra` review, no browser screenshots.
- Run tests with `-q` and summarize failures; don't paste full logs.
- Live runs bill OpenRouter, not Claude Code. Use a cheap talker model for the benchmark and keep Sonnet for the demo.

---

## 6. Risks and cut order

**Cut in this order if behind:**
1. C
2. Live routing eval (keep offline numbers)
3. Heartbeat gate 2 (keep the code gate)
4. Identity section (keep user memory)
5. Priority/quiet path in B
6. The Jev stage (ship BM25+aliases)

**Never cut:** A, B's queue and grouping, mid-turn steering, the offline benchmark, the sycophancy eval.

| Risk | Mitigation |
|---|---|
| Jev runs on an `alpha` endpoint with a single provider | 1.5 s timeout with fallback; tests mock it; the benchmark logs latency and errors; `OPENPOKE_JEV=off` |
| Merge conflicts at `system_prompt.md` | The directory session owns it; the inbox session sends a note instead of editing |
| Steering races with the queue consumer | Only the running turn drains user events; the consumer skips events already taken (one lock in `inbox.py`) |
| Self-edited identity drifts or gets injected | Size caps, a `reason` on every edit, an audit log; guardrails stay in the fixed prompt; the identity is never built from email content |
| Heartbeat costs money while idle | Code gate first; the benchmark proves 0 calls per idle hour |

---

## 7. Definition of done (Sun 19:00)

- [ ] `python -m pytest -q` passes. It covers:
  - directory, migration, ranker (Jev mocked), guard, archive/revive;
  - inbox ordering, grouping, and that user messages are never delayed;
  - steering picks up a message between iterations;
  - the idle heartbeat makes 0 LLM calls;
  - `update_memory` (both sections, caps, audit log).
- [ ] Benchmark tables:
  - recall@8 (overall and paraphrase), `NEW` false-match rate and roster tokens at N = 50/200/1000, for each ranker;
  - live routing at N=200;
  - burst turns and LLM calls before vs after;
  - idle heartbeat calls;
  - sycophancy pass rate, old vs new.
- [ ] Demo on mocked Gmail:
  1. Seed 200 agents.
  2. A paraphrased follow-up routes correctly.
  3. The duplicate guard fires.
  4. An agent is archived and revived.
  5. A 10-agent burst produces one reply.
  6. "No wait, it's Sarah" steers a running turn.
  7. The talker pushes back on a false claim.
- [ ] README section "OpenPoke upgrades": the layers, design, numbers, trade-offs, next steps.
- [ ] Merged into `main`; repo public.

## 8. Trade-offs to own in the interview

- **BM25 recall + Jev choice, not embeddings or a router LLM.** Exact entities are BM25's strength. Aliases and the talker's own `find_agents` queries cover paraphrase. Jev turns ranking into a cheap typed decision. The paraphrase benchmark is the evidence.
- **Hiding agents risks a miss.** Covered by pins, `find_agents`, a footer with the hidden count, and the guard.
- **The settle window adds about 1.5 s to results, never to user messages.** In exchange: fewer turns, fewer calls, no interleaved replies.
- **The in-memory queue isn't durable.** A crash loses queued events. The next step is a durable event log; `InboundEvent` is already the right shape for it.
- **The heartbeat makes it feel alive without costing money when idle.** Two gates before any LLM call, and silence is the default.
- **A self-authored identity is bounded.** The talker owns its voice and values; humans own the guardrails.
- **At Poke scale:** per-user directories and queues, a vector index as a third ranking stage, an event-driven lifecycle, a notification budget for each user.

---

## 9. Session kick-off briefs

Each session starts fresh with: "Read `/Users/mathuransadagopan/WorkSpace/openpoke-gm/.claude/plans/openpoke-upgrades-plan.md`. You are the **<name>** session. Work only on the files §3 gives you, in your own worktree cut from `openpoke-upgrades`. Do phase 1 of §4 for your column, then stop. Put tests beside the modules they cover (`test_<module>.py`). Commit on your branch and report what's done, what isn't, and any numbers."

- **directory** additionally: before anything else, check that Jev works with one call. The key is `OPENROUTER_API_KEY`, from `server/.env` or the environment; never print it.
  ```bash
  curl -s https://openrouter.ai/api/alpha/decisions -H "Authorization: Bearer $OPENROUTER_API_KEY" -H "Content-Type: application/json" -d '{"model":"typesafe/jev-1.14","state":"Reminder: pay rent","questions":{"ok":{"type":"noul","instructions":"Is this about money?","criteria":{"true":"It is about money","false":"It is not"}}}}'
  ```
  Build `jev.py` to the reply shape you actually get back.
- **bench-integrate** additionally: read the existing benchmark in `benchmarks/` first (from `main`, merged into `openpoke-upgrades`) and extend that folder; never create `scripts/bench/`. Don't create a parallel harness.
- **inbox** additionally: stub `jev.yes_no` until the directory session's work merges. Send the directory session the `system_prompt.md` note when phase 1 ends.

---

## 10. Orchestrator heartbeat (runs the schedule)

A dedicated **orchestrator** session (`orchestrator`) owns the schedule. It writes no product code.

**Start-up, once:**
1. Start `directory` and `inbox` as fresh sessions, each in its own worktree cut from `openpoke-upgrades`, using the §9 briefs.
2. Schedule its own heartbeat every hour, at minute 7, with `CronCreate`.
3. Write `.claude/plans/orchestrator-log.md` in its own checkout (untracked). One line per heartbeat.

**Every heartbeat:**
1. **Read state:**
   - `get_usage`: the 5-hour window %, and weekly all-models % against its reset time.
   - `list_sessions {"linked": true}`: each session's state.
   - `git log` on each session's branch and on `openpoke-upgrades`.
   - Whether the bench thread's work has landed: run `git ls-tree main benchmarks`; when it appears, merge `main` into `openpoke-upgrades`, run the tests, then start `bench-integrate`.
2. **Budget line:**
   - Weekly at the start was 44% (Thu 19:00). Allowed weekly use by hour *h* of 72 is 44 + 52 × h / 72, which leaves 4% in reserve.
   - **Ahead:** under the line and the 5-hour window under 70%. Pull the next task forward. When a session reports a phase done, send it the next phase at once instead of waiting for the window. Start `bench-integrate` as soon as the bench thread's harness exists and the directory work has merged.
   - **On track:** within 5 points of the line. Follow the §4 windows.
   - **Behind:** over the line, or the 5-hour window at 90% or more. Start nothing new; let running work finish. Apply the §6 cut order if a phase deadline would be missed.
3. **Advance work:**
   - A session that ended its turn with its phase done gets the next phase as a message.
   - A session that's stuck or failing gets one nudge with the failing test output summarized. If it's stuck two heartbeats in a row, note it for you; don't loop.
4. **Merge:**
   - When directory and inbox both report a phase done, merge their branches into `openpoke-upgrades`: directory first, then inbox.
   - Run `python -m pytest -q`.
   - Green: keep the merge. Red: undo the merge and send the failure to the owning session.
   - **Never** merge to `main`, push, force-push, or delete a branch. `main` and making the repo public are your steps in phase 4.
5. **Report:** one log line (time, usage, each session's state, what it advanced or merged). Message you only when something needs you: a red merge twice, a cut decision, the phase 2 smoke test, or phase 4.

The heartbeat lives only while the orchestrator session and the app are running; keep the Mac awake. Cron jobs end after 30 days, which is far past Monday.

---

## 11. Design review: performance, quality and cost fixes

From a set-and-invariant review of the design (not of the merged code; check each against `openpoke-upgrades` before building). Ordered by payoff.

### Do first (small, high payoff)
| # | Fix | Owner | Why |
|---|---|---|---|
| R1 | **Cache-friendly prompt order.** Talker prompt goes most stable → least: system prompt, identity, user memory, conversation history, then working set + new events last. Freeze the working set for all ReAct iterations of one turn. Apply `update_memory` edits at turn end, not mid-loop | directory (prompt build) + inbox (`runtime.py`) | Cached input costs about 10% of the normal price; the loop resends the prompt up to 8 times per turn. Check whether OpenRouter caches the talker model |
| R2 | **Heartbeat fires only when the state is new.** Store a fingerprint (hash) of what Gate 1 saw; fire only if the current state contains something the last fingerprint didn't | inbox (`heartbeat.py`) | Otherwise one held alert costs a Jev call and a talker `wait` every tick, forever |
| R3 | **Aliases only from the user's own words.** Keep an alias only if it appears in the user's instructions or the user's messages | directory | Email content could otherwise make an agent write aliases that hijack routing |
| R4 | **Exactly-once event handling.** Releasing the turn flag and checking the queue happen under one lock, so the consumer and mid-turn steering never take the same event and never miss one. Test: a message that arrives at the moment the turn ends | inbox (`inbox.py`, `runtime.py`) | Race: a message lost between the turn's last drain and the consumer resuming |

### Routing quality
| # | Fix | Owner | Why |
|---|---|---|---|
| R5 | **Report BM25 recall@50** next to recall@8 | bench-integrate | Jev only reorders the top 50, so an agent BM25 drops is lost. recall@50 is the ceiling; if it's under ~95% on paraphrases, fix aliases, not Jev |
| R6 | **Pick by the gap between the top two (p₁ − p₂), not p ≥ 0.8.** When the top 2–3 are close, mark them all "likely" | directory (`ranker.py`) | With 51 options, probability splits across near-duplicates; a fixed 0.8 cutoff rarely fires |
| R7 | **Limit pins.** Rank pins: result in this batch > work in flight > active trigger. At most 8 pins, and at least 4 slots always go to ranked agents | directory | Nothing limits the number of pins, so they can overflow the cap of 12 |
| R8 | **Skip Jev when BM25 is decisive.** Call Jev only if BM25's top score isn't well clear of the second, or the turn might be a new task | directory | Cuts most Jev calls and their latency; the benchmark logs the skip rate |

### Performance and polish
| # | Fix | Owner | Why |
|---|---|---|---|
| R9 | **Token budget for execution-agent context** (about 6,000 tokens of recent entries; long tool outputs summarized), not "last 40 entries" | directory (part C) | 40 entries ranges from about 2,000 to 40,000+ tokens |
| R10 | **Adaptive settle window:** close after 300 ms of quiet, 1.5 s at most | inbox | A lone result waits about 0.3 s instead of 1.5 s; bursts still group |
| R11 | **Drop a heartbeat** when a turn is running or the user wrote in the last few minutes | inbox | Don't interrupt live conversation |
| R12 | **Identity anchor.** Keep the seed identity as a fixed anchor; a Jev yes/no ("does the current identity contradict the anchor?") runs on each identity edit, and a yes rolls the edit back | directory | Size limits don't stop the identity drifting over time |

### Benchmark validity (bench-integrate)
| # | Fix | Why |
|---|---|---|
| R13 | **Blind paraphrases:** a different model writes the paraphrase subset from each task's intent only, never seeing card text | Same-author queries share words with the cards and inflate BM25 |
| R14 | **Confidence intervals and paired comparison:** report 95% intervals; compare rankers on the same queries with a paired test (McNemar) | About 80 queries gives ±~10 points; a 5-point gap isn't a result |

### Scheduling
- R1–R4 go into phase 3 now (they don't need benchmark numbers).
- R5, R13 and R14 go into `bench-integrate`'s brief.
- R6–R12 follow, in order, if usage is ahead of the budget line.
- §6 cut order still applies; R1–R4 are never cut.
