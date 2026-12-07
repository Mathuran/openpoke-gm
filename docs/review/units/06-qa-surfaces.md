# Unit 06: QA surfaces (activity feed, state drawer, mock Gmail routes)

Reviewer: S6. Tree: b211d81. Files read whole: `server/services/activity.py` (1,081), `server/routes/activity.py` (36),
`server/routes/state.py` (68), `server/services/mock_gmail/routes.py` (387). Also read whole, as callees or consumers:
`server/app.py`, `server/openrouter_client/metering.py`, `server/services/conversation/log.py`,
`server/services/execution/log_store.py`, `server/services/mock_gmail/mailbox.py`, `web/components/qa/{api.ts (201),
useActivity.ts (74), ActivityFeed.tsx (373), StateDrawer.tsx (131), MailView.tsx (504), QaPanel.tsx (69)}`; parts of
`mock_gmail/{service,store,records}.py`, `config.py`, `execution_agent/{runtime,agent}.py`, `trigger/{store,records,utils}.py`.
Tests read: `server/services/test_activity.py` (469), `server/routes/test_activity.py` (85), `server/routes/test_state.py`
(54), `server/services/mock_gmail/test_routes.py` (first 80 lines and the list of 16 tests, not every line). The 35 tests of
these four files pass on this tree. Scratch scripts (not in the repo): `/tmp/claude-0/s/686879498884/scratchpad/review/S6/`.

## Summary

`activity.py` is carefully reasoned and its happy path is well tested (ids include the line index, the cursor survives
clears and rotation, partial JSONL lines wait for the next poll, no path or id from a request is ever used as a file name).
Its weaknesses are all about **time**: the feed is rebuilt from the whole history on every poll, and a row is emitted once
and never corrected, while the fold that makes rows correct runs on data that is still arriving.
The three things that matter most:

1. Every QA endpoint (`/activity`, `/activity/{id}` with the full prompt, `/state`, `/mock-gmail/*`) is readable by any
   origin and, by default, any host on the network (S6-01). The same root cause as `00-static.md` item B, but the leak
   surface and the browser vector are now measured.
2. The live feed shows wrong data: stale duplicate Gmail rows that the final feed no longer contains and whose detail
   returns 404 (S6-02), and Gmail calls paired with the wrong agent call when an agent makes parallel tool calls (S6-03).
   Both reproduced with offline tests.
3. Cost per poll grows with the whole history: about 0.9 s per 1 Hz poll at 20k lines per log, and quadratic in the
   Gmail fold (S6-04).

Findings: 1 critical, 5 medium, 4 low, 2 nit (12). Leads: the B023 closure, the unguarded `.group()` and the `assert`
validation are refuted; the full re-parse, the prompt disclosure and the GET side effect (one, a nit) are confirmed; cursor
stability, turn linkage and the web contract are answered below (each with a finding or a "sound" verdict).

## Findings

### S6-01: QA endpoints expose full prompts, emails, conversation and core memory to any origin and host, no authentication
- Severity: critical
- Confidence: verified-by-running (CORS and the leak through the real `server.app`); the browser-side effect of CORS `*`
  against a localhost server was not tested in a browser (newer Chrome versions add a local-network permission prompt)
- Where: `server/app.py:61-67` (CORS `*`, all methods and headers), `server/config.py:79` (bind `0.0.0.0`) and `:123`
  (`OPENPOKE_CORS_ALLOW_ORIGINS` default `*`), `server/routes/activity.py:14-33`, `server/services/activity.py:1049-1050`
  (the prompt is attached to the detail), `server/routes/state.py:59-65`, `server/services/mock_gmail/routes.py:184-387`
- What is wrong: none of the QA routers has any access control. `GET /api/v1/activity/{llm_row_id}` returns the stored
  request messages of that LLM call (up to 50 KB: system prompt, the conversation, the emails the agent just read, core
  memory), `GET /api/v1/activity` returns a 240-character excerpt of every chat line, `GET /api/v1/state` returns core
  memory and every agent card, and `/mock-gmail/*` returns whole mailboxes and offers `POST /reset`, `/compose` and `/mark`.
  The server binds `0.0.0.0`, and CORS answers `*` (also to preflights), so the browser same-origin protection is off too.
  This is the unit-specific blast radius of `00-static.md` item B (already queued); `llm_prompts.jsonl` also keeps these
  prompts on disk until the history is cleared (50 MB, rotated once).
- Failure scenario: the user runs `scripts/dev.sh`; any machine on the same network (or a web page, in a browser that
  allows public pages to call localhost) runs `GET /api/v1/activity`, picks an `llm` row id and
  `GET /api/v1/activity/<id>`: the email text the agent read and the whole conversation come back. A cross-origin
  `POST /api/v1/mock-gmail/reset` wipes the QA mailbox.
- Evidence: `test_s6_sec.py` (TestClient on the real `server.app`, only the sources redirected to a temp dir, request header
  `Origin: https://evil.example`):
  ```
  CORS header on /activity: * | status 200
  conversation excerpt in the list: ['my SSN is 078-05-1120, remind me to file taxes']
  detail leaks the email body: True | CORS: *
  preflight for cross-origin POST /mock-gmail/reset: 200 *
  ```
- Suggested fix: bind `127.0.0.1` by default (LAN use opt-in), set the CORS allow-list to the web origin only, and put the
  QA routers (`/activity`, `/state`, `/mock-gmail`) behind a bearer token or an `OPENPOKE_QA=1` switch that is off by
  default; stop returning `prompt` in the detail unless that switch is on.
- Fix class: needs-assessment (changes the dev flow, the Next proxy and phone/LAN use)
- Test idea: with default settings, `GET /api/v1/activity` with `Origin: https://evil.example` must not return
  `access-control-allow-origin: *`, and without the token it must return 401/403.

### S6-02: Rows are emitted once and never corrected; the live feed keeps stale Gmail rows that the final feed no longer has
- Severity: medium
- Confidence: verified-by-running
- Where: `server/services/activity.py:653-676` (`_streams` reads the sources one after the other), `:691-775`
  (`_fold_into_actions` sets folded items to `row=None`), `:971-996` (the cursor only emits items past its position),
  `:1038-1048` (`get_detail` skips `row=None`), `web/components/qa/useActivity.ts:23-33` (upsert by id, never delete)
- What is wrong: a Gmail audit entry is a row of its own until the agent's `Calling …` line arrives, which
  `ExecutionAgent.record_tool_execution` (`agent.py:213-221`) writes only after the tool returned. A poll that lands in
  between (and for `search_email`, which fetches for seconds, every poll during the search) emits the audit entries and the
  tool-log lines as rows. The next fold turns them into `row=None` inside the agent row, but the cursor has passed them, so
  nothing tells the client to drop them, and `GET /activity/<id>` on such a row returns 404. The same mechanism freezes
  other late changes: a `Calling` row emitted before its `tool_response` stays `ok` after the response marks it failed
  (two back-to-back appends, so rare), and a `TRIGGER_SET` row keeps the status and next fire time of its first poll.
  Because `_streams` reads the agent logs first and the audit later, the interval during which a call can be seen
  half-written is the whole build time of the poll, not milliseconds, so it grows with the logs (S6-04).
- Failure scenario: a search task fetches twice over 3 s while the panel polls: the client holds two `gmail` audit rows,
  two `search_email` tool-log rows and the final `search_email` row ("2 Gmail call(s)"); a fresh page load shows one row.
- Evidence: `test_s6_repro.py::test_live_poll_keeps_rows_that_later_fold_into_the_agent_call`:
  ```
  full rebuild gmail rows: [('Invoice finder', 'search_email')]
  rows a client upserting by id holds: [('Invoice finder','search_email'), ('gmail','GMAIL_FETCH_EMAILS') x2, ('gmail','search_email') x2]
  ```
  and `test_live_polling_while_agents_work_leaves_stale_gmail_rows` (an agent makes 30 fast Gmail calls while `build_feed`
  runs back to back over a 1,500-line history): `full rebuild: 30 rows; client after live polling: 56 rows, of which 26
  are stale audit rows` (two runs: 26 and 22). At the UI's 1 Hz the share is roughly build time / 1 s per call.
  `test_status_flip_after_emission_is_never_sent`: status `['ok']` on the live page, `['error']` on a full rebuild.
- Suggested fix: do not emit a standalone `gmail`/tool-log row until it is older than a settle time (about 2 s), or read the
  audit before the agent logs so a call and its log line are seen together; additionally let the page carry `retired` ids
  (or re-emit changed rows) so the client can drop or replace.
- Fix class: needs-assessment (changes what the page contains and the web contract)
- Test idea: the two tests above; assert that the union of rows from polling during a tool call equals the final feed.

### S6-03: Gmail calls are attached to the wrong agent call when an agent makes parallel tool calls
- Severity: medium
- Confidence: verified-by-running (mock backend, audit path); the tool-log path (`lines[-1:]`, real Gmail) has the same
  code and was not run
- Where: `server/services/activity.py:428-429` (window ends `ts + 0.05`), `:679-688` (`_fits`), `:731-739`
  (`calls[-1:]` takes the latest candidate)
- What is wrong: a direct Gmail tool call claims "the latest audit entry in its window", and the window runs 50 ms past the
  agent's own log line. `ExecutionAgentRuntime` runs the several tool calls of one LLM message one after another and logs
  each right after it ran, so with the mock (sub-millisecond calls) the next call's audit entry falls inside the previous
  call's slack and is taken instead. Two agents of the same turn calling the same tool close together are swapped the same way.
  The row's `object`, `status`, `ts` and `detail.gmail` come from the wrong audit entry.
- Failure scenario: one LLM message asks for three `GMAIL_FETCH_EMAILS` (alice, bob, carol). The row for the carol call shows
  object `from:alice`.
- Evidence: `dbg2_test.py` (one agent, three sequential calls, `Calling` + `tool_response` logged after each):
  ```
  agent asked {"query": "from:carol"} -> shows audit query from:alice
  agent asked {"query": "from:bob"}   -> shows audit query from:bob
  agent asked {"query": "from:alice"} -> shows audit query from:carol
  ```
  and `test_two_agents_in_one_turn_swap_their_gmail_calls`: `{'Agent B': 'from:alice', 'Agent A': 'from:bob'}`.
  The existing tests never have two same-slug calls inside 50 ms.
- Suggested fix: claim the earliest unclaimed candidate in order (the runtime is sequential), and/or match the audit
  `arguments` against the `args_logged` of the call; drop the 50 ms slack when both sides carry a precise clock.
- Fix class: needs-assessment (changes which rows fold; the `test_activity.py` fixtures encode the current choice)
- Test idea: three `GMAIL_FETCH_EMAILS` with different queries inside one turn, each followed by its `Calling` and
  `tool_response` lines; assert each agent row's `object` equals its own query.

### S6-04: Every poll and every row click rebuilds the feed from the whole history: linear in log size, quadratic in the Gmail fold
- Severity: medium
- Confidence: verified-by-running (times on synthetic logs); the realistic size at which it bites is an estimate
- Where: `server/services/activity.py:239-248` and `:378-382` (whole-file `read_text().splitlines()` plus a parse of every line
  through `iter_records`, in `conversation/log.py:133-148` and `execution/log_store.py:157-170`), `:511-544` (a `Row` per
  trace record on each poll), `:731-737` (nested scan of every action against every audit entry), `:1038-1059`
  (`get_detail` calls `_streams` again), `web/components/qa/useActivity.ts:6,50` (poll every 1 s, mounted even when the tab
  is hidden, `QaPanel.tsx:58-64`); `server/services/mock_gmail/service.py:126,281` (the in-memory audit has no cap: only
  the persisted copy is capped at `AUDIT_CAP = 2000`)
- What is wrong: only the LLM trace is read incrementally (`_JsonlTail`). The conversation log and each agent log are
  append-only forever (never trimmed) and are read and parsed in full each poll; with the mock backend the watcher adds one
  audit entry per poll interval (60 s default), and `_fold_into_actions` compares every agent tool call ever logged
  with every audit entry in memory. The route is a sync `def`, so it runs in a worker thread but holds the GIL.
- Failure scenario: after some weeks of use, one tab with the panel open burns most of a core and slows every other
  request of the process; a second tab doubles it.
- Evidence: `perf.py` (20,000 conversation lines, two agent logs of 20,000 lines, 20,000 trace records; no mock):
  `first build_feed 1.12s; second (trace cached) 1.03s; steady-state poll with cursor, 0 new rows: 0.92s;
  get_detail (one row click): 0.87s` (2,000 lines each: 0.08 s). cProfile: `_agent_stream` 1.1 s and `_chat_stream` 0.6 s of
  2.1 s. `lag.py`: while three builds ran in a worker thread, event-loop wake-up delay went from 0.4 ms to p99 141 ms, max
  194 ms (290 ticks where 784 were expected). `perf_fold.py` (mock audit entries x agent tool calls):
  500x500 0.03 s; 2,000x2,000 0.54 s; 4,000x4,000 1.95 s; 4,300 entries x 1,000 calls 0.62 s (about 3 days of the 60 s
  watcher); 8,640 x 1,000 0.94 s. `mock.audit` after 2,500 calls: 2,500 in memory, 2,000 persisted. Memory is not the problem
  (an empty watcher poll keeps 2.5 KB). `_find_prompt` is cheap (0.11 s for 2 x 50 MB).
- Suggested fix: keep a per-source incremental cache like `_JsonlTail` (byte offset, parsed rows) for the two log kinds;
  index audit entries by time (sorted list, `bisect`) so each action looks only at its window; make `get_detail` look the row
  up from the cached streams or from the id (the id already carries the stream and index); pause polling while the tab is
  hidden; cap the in-memory audit like the persisted one.
- Fix class: needs-assessment
- Test idea: a test that builds a feed over 5,000 synthetic agent calls and 5,000 audit entries and asserts a time or
  `_fits`-call budget; a test that counts file reads per poll.

### S6-05: The detail panel cannot show an agent's request or final response (server and web disagree on the key)
- Severity: medium
- Confidence: verified-by-reading both sides, and by running the server side
- Where: `server/services/activity.py:411` (`detail["instructions"]`) and `:459` (`detail["response"]`),
  `web/components/qa/ActivityFeed.tsx:256-268` (renders `d.text`, `d.tool`, `d.args_logged`, `d.result`, `d.tool_log`,
  `d.gmail_calls` for `kind === 'agent'`), `:260`
- What is wrong: for `kind: "agent"` the page reads `d.text`, which the server only sets for `kind: "chat"`. An agent
  `REQUEST` row (what the interaction agent asked) and a `RESPONSE` row (what the agent answered) carry the full text under
  `instructions` and `response`; the page renders neither, and the `kind` fallback block excludes `agent`. The row line is cut
  at 240 characters, so the full text is not visible anywhere in the UI.
- Failure scenario: a tester expands a `REQUEST` row to read the instructions: an empty block.
- Evidence: `dbg3_test.py`: `REQUEST summary_len=240 detail keys=['agent','attributes','instructions','kind','tag']`,
  `RESPONSE ... ['agent','attributes','kind','response','tag']`; `grep` of `ActivityFeed.tsx` finds no `instructions` or
  `response` use. Other `kind` values were checked and agree (`user|execution|watcher|trigger|heartbeat` match `KIND_CHIP`; the
  `Trigger` type matches `TriggerRecord`, `next_fire_at` is a `Z`-suffixed string or null).
- Suggested fix: render `d.instructions` and `d.response` (labels "instructions" and "response"), and give `ActivityDetail.detail`
  a typed union so the compiler catches the next drift.
- Fix class: low-risk-mechanical (web rendering only; no server change)
- Test idea: a web test (the web has none) that renders `RowDetail` with the server's REQUEST payload and expects the text.

### S6-06: Log entries containing U+2028, form feed or NEL are silently dropped by the three line readers
- Severity: medium (found through the feed's readers; the code is in units S1 and S2)
- Confidence: verified-by-running on the conversation and execution log; the working-memory log has the same call and was not run
- Where: `server/services/conversation/log.py:136`, `server/services/execution/log_store.py:160`,
  `server/services/conversation/summarization/working_memory_log.py:101` (`read_text(...).splitlines()`), consumed by
  `activity.py:242,381`
- What is wrong: the writers encode `\n` and `\r` as `\n` escapes, assuming one entry is one line, but `str.splitlines()` also
  splits on `\x0b`, `\x0c`, `\x1c-\x1e`, `\x85`, U+2028 and U+2029. An entry with such a character is cut in two; neither half
  parses, so the entry disappears from `iter_records`, `iter_entries`, `to_chat_messages` and `load_transcript`: the feed,
  the chat history in the UI and the transcript the model sees.
- Failure scenario: the user pastes text copied from a web page or a PDF (they carry U+2028 or form feeds): the message is
  on disk but absent from the history the interaction agent reads next turn.
- Evidence: `splitlines.py`: conversation records for the messages `plain`, `has line sep`, `form\x0cfeed`, `nel\x85char`,
  `ok again` come back as `['plain', 'ok again']`; the execution log likewise `['plain', 'ok']`.
- Suggested fix: split on `"\n"` only (`text.split("\n")`, dropping a final empty string) in all three readers.
- Fix class: needs-assessment (changes what readers return for existing files; easy to justify)
- Test idea: `record_user_message("a b")` then `iter_entries()` must yield it (parametrise over the three characters and
  the three log kinds).

### S6-07: The trace cache can serve deleted records and lose new ones after a history reset (inode reuse)
- Severity: low
- Confidence: verified-by-running (the mechanism, with inode reuse measured); the full user sequence was not driven end to end
- Where: `server/services/activity.py:211-213` (`inode != stat.st_ino or stat.st_size < offset`), with
  `metering.py:Meter.clear_files` (unlinks the file)
- What is wrong: after `DELETE /chat/history` the trace file is unlinked and recreated, and a new file very often gets the same
  inode (20 of 20 trials on this ext4). The cache then trusts its old offset: while the new file is smaller than the old offset
  it resets (correct), but if no poll ran in between (panel closed or hidden for a while) and the file has grown past the old
  offset, the cache keeps the deleted records and reads the new file from the middle of a line, dropping the lines before it.
- Failure scenario: the panel is closed, the user resets the history, uses the assistant for a while, opens the panel:
  the feed shows LLM calls from before the reset and misses the first calls after it.
- Evidence: `_JsonlTail` on a 3-record file (offset 381), unlink, recreate with 2 larger records (654 bytes, same inode):
  `poll 2: ['old_0', 'old_1', 'old_2']`, neither new record present.
- Suggested fix: keep a fingerprint of the file start (first 64 bytes or the first line's hash) and the mtime, and reset when it
  changes; or have `clear_files` tell the cache.
- Fix class: needs-assessment
- Test idea: write, poll, unlink, recreate a larger file with different content, poll; expect only the new records.

### S6-08: One wrong-shaped line in `llm_trace.jsonl` makes `/activity` fail with 500 until the file rotates
- Severity: low
- Confidence: verified-by-running (the crash); no normal writer produces such a line (only a corrupted or hand-edited file or a
  schema drift)
- Where: `server/services/activity.py:513-517` (`record.get(...)`, `float(...)`, iteration of `tool_calls` with no guard),
  `:202-227` (the cache keeps the bad record)
- What is wrong: `_JsonlTail` skips lines that are not JSON, but a line that is JSON of another shape (`[1,2]`, `"str"`,
  `{"ts": "abc"}`, `{"cost_usd": "n/a"}`, `{"tool_calls": 5}`) is cached and every later `build_feed` raises, so the whole feed
  (chat, agents, Gmail too) returns 500 until the file shrinks or rotates (20 MB).
- Evidence: `test_odd_but_valid_json_trace_lines`: `ValueError: could not convert string to float: 'abc'`
  (`activity.py:515`), `'n/a'` (`:517`), `AttributeError: 'list' object has no attribute 'get'` (`:514`), `TypeError: 'int' object
  is not iterable` (`:516`).
- Suggested fix: in `_JsonlTail.read` keep only `dict` records, and build each trace row inside a `try/except` that skips (and
  logs once) a record it cannot read, as the other streams already do for their sources.
- Fix class: needs-assessment (changes error handling)
- Test idea: the five lines above in a trace file; `build_feed` must return the other rows.

### S6-09: A trigger row is attached to the later of two overlapping turns
- Severity: low
- Confidence: verified-by-running
- Where: `server/services/activity.py:812-844` (`_attach_turns`: "latest-starting window that holds the row wins"), `:616-644`
  (trigger rows are always `by_time`: a trigger carries no turn id)
- What is wrong: lines written now carry the turn id of their context, so agent, chat, LLM and mock-audit rows are tied to a turn
  by id; only `by_time` rows (legacy lines, wire mail without a matching send, and every trigger) are tied by the time windows of the
  turns, and a turn's window includes its agents' work. When turn B starts while turn A's agent is still running, a trigger
  created by A's agent in the overlap goes to B.
- Evidence: `test_overlapping_turns_trigger_row_goes_to_the_later_turn`: `TRIGGER_SET created by Agent A during turn t_A's agent
  run is shown under: t_B`.
- Suggested fix: take the turn from the agent's own `create_trigger` tool-log line (it carries the turn and the trigger id) instead
  of the time windows.
- Fix class: needs-assessment
- Test idea: the test above.

### S6-10: Rows within one second of a coarse log sort by the text of the id; the `Row.sort` comment promises a nudge that does not exist
- Severity: low
- Confidence: verified-by-running
- Where: `server/services/activity.py:61` (comment "nudged within a second for coarse logs"), `:936-937` and `:981`
  (`(r.sort, r.id)`), ids `c{index}-{hash}` (`:106-108`), trigger ids `tr{id}` (`:624`); `web/components/qa/api.ts:201` repeats the tie-break
- What is wrong: lines written before the `at` attribute have one-second resolution, and nothing nudges them, so ties break on the
  id string: `c10` sorts before `c2`. Trigger rows (second resolution) tie the same way (`tr10` before `tr9`).
- Evidence: 12 legacy lines in one second render as `msg 0, msg 1, msg 10, msg 11, msg 2, ... msg 9`.
- Suggested fix: sort by `(sort, stream order, index)` with the index kept as an int on the row (or implement the nudge the comment describes).
- Fix class: needs-assessment (ordering of an existing page; legacy data only)
- Test idea: the 12-line case above.

### S6-11: A cursor that is valid base64 JSON but not an object gives 500 instead of 400
- Severity: nit
- Confidence: verified-by-running
- Where: `server/services/activity.py:855-861` (`data.items()` on a list or number; `AttributeError` is not in the except list)
- Evidence: `after` = base64 of `[]`, `1`, `null`, `"x"` gives `500 {"ok":false,"error":"Internal server error"}`; `{"chat": 5}` gives 400.
  The web client only resets its cursor on 400 (`useActivity.ts:60`), but the server never produces such a cursor itself.
- Suggested fix: `if not isinstance(data, dict): raise CursorError(...)`.
- Fix class: needs-assessment (error handling)
- Test idea: `client.get("/api/v1/activity", params={"after": b64("[]")}).status_code == 400`.

### S6-12: `GET /api/v1/mock-gmail/oauth/consent` changes state, with guessable ids and CORS `*`
- Severity: nit
- Confidence: verified-by-running
- Where: `server/services/mock_gmail/routes.py:49-65` (`mock.activate(connection_id)`), `store.py:183` (`ca_mock{counter:08d}`)
- What is wrong: it is the stand-in for Google's consent page, so a GET is intended, but any web page can fire it
  (`<img src=...>`) and the ids are sequential. Effect: a pending mock connection becomes active. Mock only, trivial.
- Evidence: `consent.py`: `before: ca_mock00000001 INITIATED` then `GET consent: 200 -> after: ACTIVE` (request carried `Origin:
  https://evil.example`). Every other GET handler of the three routers was checked by comparing the mock's snapshot and audit
  length before and after: unchanged.
- Suggested fix: nothing needed beyond S6-01; optionally make the consent page a POST from a button.
- Fix class: needs-assessment
- Test idea: none worth adding.

## Leads checked

1. Full-log re-parse per poll: **confirmed, S6-04**. 0.92 s per poll (0.87 s per row click) with 20,000 lines in each of the
   conversation log and two agent logs plus 20,000 trace records; 0.08 s at 2,000 lines. Rotation at 20/50 MB does not bound it:
   the conversation and agent logs are never rotated or trimmed, and only the trace file is rotated.
2. Cursor stability: **mostly sound, with one real gap (S6-02)**. Ids include the line index, so identical lines do not collide
   (three identical replies: `c0-d5ef98dc, c1-..., c2-...`). Each stream resumes from `(count, last id)`; a cleared, rotated or
   shrunk stream restarts at 0; `has_more` advances each stream only through the prefix that the page returned, so at worst a
   few rows repeat (documented) and nothing is skipped; I could not construct a page that fails to advance (that needs every
   stream's first fresh item to be later than the 500th earliest row; only the LLM stream is out of write order, and a call
   would have to finish first yet start after 500 others). Gaps: rows change after emission (S6-02); legacy ordering (S6-10);
   inode reuse (S6-07); a cursor of the wrong JSON type (S6-11). Timestamp handling: new lines carry an epoch `at`, so
   `_LOG_TS_FORMAT` parsing only applies to legacy lines; there `strptime(...).replace(tzinfo=tz)` picks the first of an
   ambiguous DST hour (up to one hour off for a legacy line written in the repeated hour) and uses the current timezone
   setting for lines written under another one. Real but confined to old logs; not filed separately.
3. Prompt disclosure: **confirmed, S6-01**. No path traversal: `row_id` is only compared with ids (never opened), `_find_prompt`
   reads two fixed paths, the mailbox, folder, thread and message parameters are dictionary lookups (unknown values give 404).
4. GET with side effects: **one, S6-12** (`/oauth/consent`). Mailbox, folders, threads, thread, drafts, audit, wire, `/activity`,
   `/activity/{id}` and `/state` left the mock's state and audit unchanged (snapshot compare in `test_s6_sec.py`); the
   `state` route's reads (`render()`, `all()`, `list_all`) have no side effect.
5. Unguarded `.group()`: **refuted as a crash**. `activity.py:415-417` (`jm.group`) uses the match of the same regex on the same
   string that was just tested truthy in the `elif` condition, so it cannot be `None`; `:981` and `:984` (`Row | None`) are
   filtered by `shown(...)` first. mypy flags them only because it cannot see that; a walrus (`elif ... and (jm := ...)`) and a
   typed filter would silence it without a runtime change.
6. B023 closure in a loop at 651-657: **refuted**. `ruff check --select B023 server benchmarks` passes on this tree, and lines
   651-657 are `_streams`' `try/except` around `agent_names()`, with no closure; the only closure in the module (`shown` in
   `build_feed`) is defined once, outside any loop, and captures the `background` parameter.
7. Turn linkage between agent logs, the LLM trace and the audit: **by id when the line has one, otherwise by time**. Lines
   written now carry the turn id (`utils.turn_context`; the agent request line passes it to the rest of the run), and an audit
   entry and an LLM record carry it too, so those rows are tied by id. Only `by_time` rows are tied by the turn windows (±1 s),
   and with overlapping turns the latest-starting window wins: **S6-09**. Inside a turn, the pairing of an agent's `Calling`
   line to the Gmail audit entry is by time proximity (window since the agent's previous line, plus 50 ms) and is the weak
   point: **S6-03**.
8. `assert` validation at `routes.py:170,294,312`: **refuted**. 294 and 312 follow `is_user(mock, request.frm)`, which is true for
   a missing `from`, so `frm` cannot be `None` there; 170 holds because the user always has a mailbox (`SendResult.sent` is `None`
   only when the sender has none). Fuzzed 56 requests (malformed Gmail queries, bad addresses, unknown mailbox, folder, thread
   and message ids, empty and 2 MB bodies, reply and forward as non-participants, odd `mark` bodies): 0 responses with 5xx.
9. Schema agreement with the web types: **one mismatch (S6-05)**. `ActivityRow`, `TurnRollup`, `ActivityPage`, `StatePart`,
   `AgentCard`, `Trigger` (all fields, `next_fire_at` `Z` string or null), `Mailbox`, `Folder`, `ThreadSummary`, `MailMessage`
   and the `kinds` values agree with the server output.

## Read and found sound

- `_JsonlTail`: a partial last line waits for the next poll (tested: it appears once completed), non-JSON lines are skipped,
  a shrunk or replaced file resets; it parses each byte once (the cost is only `list(records)` and the Row build).
- `_line_id` includes the index, so a 32-bit digest collision cannot merge two rows of one stream; ids are unique across streams.
- `_new_since` and the paging branch of `build_feed`: no skipped rows, no unbounded `has_more` loop; `rollups[t]` can never
  `KeyError` (every touched turn comes from `all_rows`).
- Conversation and agent log readers are lock-protected against the writers in the same process, so a reader never sees half a
  line there; a write error cannot reach the feed.
- `get_detail`/`_find_prompt`: the needle is only a pre-filter, the record is parsed and its `id` compared; worst case 0.11 s for
  two 50 MB files; a missing file is `None`.
- Mock routes: the mailbox, folder, thread and draft readers take `mock.store.lock` (`mark`, `reply` and `forward` look a
  message up before locking, and `mark` scans `thread_messages` unlocked: a dictionary iteration with a very small race window
  against an agent thread, not reproduced, not filed); validation errors are 422; mailbox, folder, thread and message misses
  are 404; the three requests the Mail tab fires every 3 s take 0.1 s at 3,000 messages.
- `routes/state.py`: read-only, each part wrapped, `render()` has no side effect; `routes/activity.py` maps `CursorError` to 400.
- The `iso()` format (`...mmmZ`, always the same width) makes the web `byTime` string compare equal to a time compare.

## Test gaps

1. A live-poll test: poll while a tool call is in flight and assert the union of pages equals the final feed (S6-02); today only
   end states are tested.
2. Same-slug parallel calls in one agent and across two agents of one turn, with the pairing asserted by arguments (S6-03).
3. `_JsonlTail`: rotation by `os.replace`, unlink plus recreate with a larger file, wrong-shaped JSON lines, and a trace file with
   a `.1` neighbour (S6-07, S6-08); `_find_prompt`'s `.1` fallback has no test.
4. A scale test with a budget (5,000 agent calls x 5,000 audit entries, or a count of `_fits` calls) so the fold cannot regress
   to quadratic unnoticed (S6-04).
5. `get_detail` for every row kind (`wire`, `trigger`, `tool_log`, `llm` without a stored prompt) and a contract test that every
   key the web reads (`instructions`, `response`, `text`, `result`, ...) exists in the server payload (S6-05); the web has no tests.
6. `_attach_turns` with overlapping turns and with legacy lines, and ordering of same-second rows (S6-09, S6-10).
7. `decode_cursor` with every JSON type (S6-11) and an `after` cursor whose stream was cleared while `background=True`.
8. Once S6-01 is decided: a test that the QA routers refuse a request without the token and answer no wildcard CORS header.
