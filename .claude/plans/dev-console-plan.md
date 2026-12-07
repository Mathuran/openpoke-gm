# QA panel: mock inbox + activity feed + runtime settings

Written Fri 4 Dec (revision 2). Goal: test OpenPoke end to end from one screen. Chat with it, drive the mocked Gmail inbox, and see what happened behind the scenes. Nothing is hidden behind a dev flag; this is a dev project.

Revision 2 changes: settings toggles instead of env flags, read stored data instead of adding hooks, and a minimal UI derived with set cover.

## 1. Settings page: Gmail backend and poll rate

Two new controls in [SettingsModal.tsx](../../web/components/SettingsModal.tsx):

- **Gmail: Real | Mock** (segmented toggle). Switching takes effect without a restart.
- **Check inbox every [N] s** (number, min 5, default 60). This replaces the "Poll now" button: set it to 5 s for a demo.

Server side:

- `server/services/runtime_settings.py`: a small JSON store at `data_dir() / "settings.json"` with `gmail_backend` and `watcher_poll_seconds`. **Precedence: the stored value, else the env var, else the default.** The benchmark harness uses a fresh `OPENPOKE_DATA_DIR` and sets `OPENPOKE_GMAIL_BACKEND=mock`, so it never sees a stored value and behaves as today.
- `GET/PUT /api/v1/settings` in a new `server/routes/settings.py`.
- `Settings.gmail_is_mock` reads the runtime store instead of the cached env value (it's used in 5 places: [config.py](../../server/config.py), [app.py](../../server/app.py), [client.py](../../server/services/gmail/client.py), [importance_watcher.py](../../server/services/gmail/importance_watcher.py)).
- Switching backend (`gmail.switch_backend(kind)` in [client.py](../../server/services/gmail/client.py)):
  1. Drop the cached `_CLIENT` singleton.
  2. Keep one active Gmail user id per backend, so switching back to Real restores the real connection. Run `prepare_gmail_backend()` for Mock.
  3. Point the watcher at the right seen-store file (`gmail_seen.json` or `gmail_seen.mock.json`); both exist already.
- Mount the mock Gmail routes always, not only when the env says mock. They're harmless when the backend is Real.
- Watcher poll rate: the loop reads `watcher_poll_seconds` every iteration and sleeps on an `asyncio.Event` with a timeout. A PUT sets the event, so a new rate applies at once rather than after the current 60 s sleep.

## 2. Read the stored data, don't add hooks

Most of what we need is already on disk under `data_dir()`. Here is the audit:

| Store | File | Holds | Gap |
|---|---|---|---|
| Conversation log | `conversation/poke_conversation.log` | user messages, inbound events, replies, waits (second timestamps) | every non-user event is `agent_message`: watcher, trigger, heartbeat and agent results look the same |
| Execution agent logs | `execution_agents/<agent>.log` | request (the talker's instructions), each tool call + args, tool result, final response | args cut to 200 chars. Leave it: these logs feed the agent's own prompt, and longer entries change benchmark cost. The full args are in the LLM trace |
| Roster / directory | `execution_agents/roster.json`, directory | agents, aliases, active/archived | none |
| Triggers | `triggers.db` | schedules, last fired, errors | none |
| Mock mailbox | `mock_gmail.json` | mailboxes, threads, labels, drafts, delivery ("wire") log | the Gmail **tool-call audit** is in memory only |
| LLM calls | `traces.jsonl` via `METER` ([metering.py](../../server/openrouter_client/metering.py)) | purpose, model, tokens, cost, latency, the reply, tool calls + args | only written when `OPENPOKE_LLM_TRACE` is set; no wall-clock time; no turn id; no prompt |

So three small storage fixes give a complete record, instead of ~15 new hooks:

1. **Tag inbound events with their source.** `record_agent_message(text, source=kind)` writes `<agent_message source="watcher" …>`. The log parser already reads tag attributes, and the prompt rendering stays the same.
2. **Always keep the LLM trace.** When `OPENPOKE_LLM_TRACE` is unset, default to `data_dir() / "llm_trace.jsonl"`. Add a wall-clock `ts` and a `turn` id. The turn id comes from one `contextvar` that the inbox consumer sets per turn; execution agents spawned in a turn inherit it automatically, because asyncio tasks copy the context. Full request messages go to a separate `llm_prompts.jsonl` (capped at 50 KB per call), so the benchmark's `traces.jsonl` format is unchanged. Cap `METER.calls` in memory so a long-running server doesn't grow without bound.
3. **Persist the mock Gmail audit** in the mock store's state next to the wire log, capped at the last 2,000 calls.

What we still can't see after this: watcher verdicts on mail it judged *unimportant*. Those are visible as classifier LLM calls (the reply is the verdict), so no extra store is needed.

**Activity reader** (`server/services/activity.py`): it reads the stores above and merges them into one time-ordered list of normalised rows:

```
{id, ts, turn, source: chat|agent|gmail|llm|trigger, actor, verb, object, status: ok|error, detail_ref}
```

- `GET /api/v1/activity?after=<cursor>&limit=300` returns rows.
- `GET /api/v1/activity/{id}` returns the full detail of one row (args, result, prompt).

The files are append-only and small at demo scale, so re-reading tails each poll is fine. The UI polls every second, the same pattern the chat page uses.

## 3. The minimal QA UI, by set cover

### 3.1 The universe: what a tester asks

Let U be the questions asked during a QA pass, each with a weight: how often it comes up.

| | Question | Weight |
|---|---|---|
| q1 | What did OpenPoke say to me? | every test |
| q2 | What did it do in Gmail (read, send, draft)? | every email test |
| q3 | Is the mailbox in the right state (arrived, threaded, sent)? | every email test |
| q4 | Which agent handled it, new or reused? | most tests |
| q5 | What woke it: me, an agent result, the watcher, a trigger, the heartbeat? | most tests |
| q6 | Did anything fail, and where? | when red |
| q7 | Did a burst become one turn; did a mid-turn message steer it? | batching tests |
| q8 | How slow / how many calls / what cost? | sometimes |
| q9 | What exactly did the model see and answer? | debugging only |
| q10 | What does it remember now (memory, triggers, agent list)? | rarely |

The tester also has to **act**. Call those inputs I: i1 chat, i2 send mail from an outside sender, i3 reply to or act on mail as the user.

### 3.2 Candidate elements and what each covers

| Element | Covers |
|---|---|
| **Chat** (exists) | q1, i1 |
| **Inbox** (folders + threads + composer with an editable From) | q3, q2 (Sent, Drafts), i2, i3 |
| **Activity feed** (merged rows, grouped by turn) | q2, q4, q5, q6, q7, q8 (one line), q9 (expanded) |
| **State drawer** (memory, triggers, agents) | q10 |
| Span tree with waterfall bars | q4, q6, q7, q8 (same as the feed; a different projection of the same set) |
| Turn list sidebar | q5, q7 (⊂ feed) |
| Raw event log | ⊂ feed unfiltered |
| Stats header (calls, tokens, cost) | q8 (⊂ feed turn rows) |
| Persona mailbox switcher | q3 (⊂ Inbox: Sent shows what Alice got) |
| Quick scenario buttons, export, agent badges in the inbox | no new question covered |

**Minimal cover:** {Chat, Inbox, Activity} ∪ {State} = U ∪ I. Chat, Inbox and Activity cover every question except q10. q10 has the lowest weight, so State is the one element not shown by default. Every other element in the first draft is a subset of these, so they're cut: the span tree, waterfall, turn list, raw log, stats header, mailbox switcher, scenarios, export, badges and the in-flight panel.

One composer covers i2 and i3: replying fills From with the user and To with the sender. Change From to play the other side.

### 3.3 Layering: most-asked first, detail deeper

Each layer shows only the facts its questions need. Higher-weight questions are answered with fewer clicks.

| Layer | How you get there | What's shown | Answers |
|---|---|---|---|
| **L0** | nothing to click | Chat on the left. On the right, the Activity feed: one line per row (`10:42:03  Alice-invoices · GMAIL_REPLY_TO_THREAD · "Re: Q4 invoice" ✓`), errors in red, and a thin divider per turn with chips for what woke it (`watcher` `user`) and `3 calls · 1.9 s · $0.004` | q1, q2, q4, q5, q6, q7, q8 |
| **L1** | click a row, or open the Inbox tab | Row expands in place to args, result, duration, tokens. Inbox: folders → thread → messages + composer | q2 and q6 detail, q3, i2, i3 |
| **L2** | "Show prompt" in an expanded LLM row; the State drawer button | the full message list the model saw; memory, triggers, agent directory | q9, q10 |

### 3.4 Layout

The main page becomes two panes. The side panel collapses for plain chatting.

```
┌ OpenPoke 🌴                                         Gmail: Mock ●   [Settings] [Clear] ┐
├───────────────────────────────┬───────────────────────────────────────────────────────┤
│ CHAT (unchanged)              │ [Activity] [Inbox]                          [State ▸] │
│                               │ ── turn 14 · watcher, user · 3 calls · 1.9 s ───────── │
│ you: did Alice reply?         │ 10:42:01 watcher · new mail "Q4 invoice" (urgent)      │
│ poke: Yes, she says…          │ 10:42:01 talker  · send_message_to_agent Alice-invoices│
│                               │ 10:42:02 Alice-invoices · GMAIL_FETCH_EMAILS ✓        ▸│
│                               │ 10:42:03 Alice-invoices · GMAIL_REPLY_TO_THREAD ✗     ▸│
│                               │ 10:42:04 talker  · reply "Yes, she says…"              │
│ [type a message…]             │ ── turn 13 · user · 1 call · 0.6 s ─────────────────── │
└───────────────────────────────┴───────────────────────────────────────────────────────┘
```

- **Cross-links:** clicking a Gmail row's message id opens that thread in the Inbox tab.
- **Real Gmail mode:** the Inbox tab shows "Inbox view needs Gmail: Mock" with a button that flips the setting. Activity still works there, since its data comes from the agent logs and the LLM trace.

## 4. Phases and branches

Each phase is one `feat/<slug>` branch, squash-merged after `./scripts/check.sh`. No paid runs are needed.

| # | Branch | Work | Done when |
|---|---|---|---|
| 1 | `feat/runtime-settings` | §1: settings store, routes, live backend switch, watcher rate, always-mounted mock routes, two controls in Settings | Tests: precedence (stored > env > default); switch Mock → Real → Mock restores each connection; a rate change wakes the sleeping watcher. A benchmark stub run is unchanged |
| 2 | `feat/activity-store` | §2: the three storage fixes, `activity.py` reader, `/api/v1/activity` | Tests: a stub turn with one execution agent produces the expected rows with matching turn ids; source tags parse; old logs without the attribute still parse |
| 3 | `feat/mock-gmail-api` | Inbox JSON routes on [mocked_gmail/routes.py](../../server/services/mocked_gmail/routes.py): folders with counts, threads by folder/query, one thread, compose/reply/forward with From, mark read/star/archive | `TestClient` tests: outside sender composes → in INBOX; reply stays in the thread; archive removes INBOX |
| 4 | `feat/qa-panel-ui` | §3.4: two-pane page, Activity (L0/L1/L2), Inbox tab, State drawer | `npm run build` passes; manual pass in the browser pane: Alice emails → feed shows watcher → talker → agent → reply in chat |

Phases 1, 2 and 3 touch separate files and can run in parallel. Phase 4 needs all three.

## 5. Constraints

- **Freeze.** Phases 1–3 change `server/`, so they merge before the Sun 14:00 freeze and ideally before the Sun noon `/code-review` ([remaining-work.md](remaining-work.md) #15–16). Phase 4 is web-only and can continue after.
- **Benchmarks.** No new code runs in the benchmark's paths except the always-on LLM trace. With the benchmark's env set, that is today's behaviour. Re-run `./scripts/check.sh --full` after phases 1 and 2, since they touch the inbox, watcher and LLM client.
- **Never break a turn.** Storage writes in the trace path swallow their own errors.
- **Real mail on disk.** With Gmail: Real, the LLM prompt file holds real email text. It sits in `data_dir()` next to the conversation log, which already does. "Clear" in the header also clears the trace files.
