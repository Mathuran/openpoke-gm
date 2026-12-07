# Unit 07: Mock Gmail

Reviewer: S7. Tree: b211d81 (`git diff b211d81 HEAD` shows no change in this unit; venv Python 3.13.18, CLAUDE.md floor is 3.12).

Files read whole (lines): `server/services/mock_gmail/` `__init__.py` 77, `clock.py` 72, `compose.py` 107, `mailbox.py` 284, `mime.py` 274,
`mock_composio.py` 134, `query.py` 505, `records.py` 217, `service.py` 634, `store.py` 385, `tools.py` 575.
Read as callers or ground truth: `server/agents/execution_agent/tools/gmail.py` 629 (the tool list and argument names the agent uses),
`scripts/snapshot_composio_schemas.py` 93, `benchmarks/mailbox.py` 319 (the busy mailbox), the 13 Composio snapshots in
`mock_gmail/schemas/` (every input schema; the descriptions of `GMAIL_FETCH_EMAILS.query`, `CREATE_EMAIL_DRAFT`, `REPLY_TO_THREAD`, `SEND_DRAFT`; the output shapes of `LIST_DRAFTS`, `GET_DRAFT`, `UPDATE_DRAFT`),
`server/services/gmail/client.py` (`execute_gmail_tool`, `prepare_gmail_backend`), `benchmarks/harness.py` (how it drives the mock).
Tests read: `conftest.py` 60, `test_tools.py` 311, `test_contract.py` 103, `test_query.py` 111, `test_gmail_integration.py` 210, `test_connections.py` 74
(`test_routes.py` belongs to S6 and was not re-read). Reports cross-checked: S2, S3, S6.

After the first pass the coordinator narrowed the scope: no exotic inputs, no state-growth or race findings, focus on whether the mock is faithful
on the normal paths the execution agent uses, on structure, and on test meaning. Edge-case results I had already measured are listed under
"Leads checked" as not filed, with the numbers, so nobody has to redo them.

## Summary

The mock is well built for its job. Responsibilities are split cleanly (`records` data, `store` threading and delivery, `query` search, `mime` wire shapes,
`compose` reply and forward bodies, `tools` Composio handlers, `service` facade). Every tool call is validated against a snapshot of Composio's input
schema, strict mode catches argument-name drift in tests, and the output of every handler is validated against the snapshotted output schema.
All 13 slugs OpenPoke calls (agent tools, the search helper, the watcher, the profile read) have a handler with Composio's argument names and defaults.
Draft, send, reply, forward, labels (`SENT` only on the sender's copy; `INBOX`, `UNREAD`, `CATEGORY_PERSONAL` on inbound; `DRAFT` on drafts), spam and
trash hiding, bcc stripping and thread joining by References plus subject behave as the docs describe. Two concurrent sends of one draft gave exactly one send in 300 of 300 trials.

What matters most:

1. The contract ground truth is thinner than it looks for the two draft slugs the update flow depends on: `GMAIL_GET_DRAFT` and `GMAIL_UPDATE_DRAFT` are not in the snapshot script, are not in its `--check`, and their snapshots accept almost any answer (S7-01).
2. A few normal-path answers differ from what the real tools give: the thread id of a sent new draft (S7-02), any `s3key` accepted (S7-03), and every Composio user id sharing one mailbox, which hides S2-02 (S7-04).
3. The search engine's OR precedence is probably not Gmail's (S7-05, unverified offline).

Findings: 0 critical, 0 high, 1 medium, 5 low, 0 nit.

## Findings

### S7-01: `GMAIL_GET_DRAFT` and `GMAIL_UPDATE_DRAFT` have no verified Composio contract: they are not snapshotted by the script, and their snapshots let any answer pass
- Severity: medium
- Confidence: verified-by-reading (the script, the files, the schemas) and verified-by-running (the file listing and key orders). What I cannot check offline: the real shape of those two answers.
- Where: `scripts/snapshot_composio_schemas.py:26-38` (`SLUGS` has 11 entries, no `GMAIL_GET_DRAFT`, no `GMAIL_UPDATE_DRAFT`); `mock_gmail/schemas/GMAIL_GET_DRAFT.json`, `GMAIL_UPDATE_DRAFT.json`; `mock_gmail/test_contract.py:12-19,39-71`; `mock_gmail/tools.py:290-314`.
- What is wrong: the script says "Mock Gmail validates every call OpenPoke makes against these snapshots, so drift ... shows up", but the two slugs behind `gmail_update_draft` are outside it, so `--check` can never report drift for them. Their files do not look script-written: `GMAIL_GET_DRAFT.json` has its keys in the order `slug, version, input_schema, output_schema` (the script writes `sort_keys=True`), `GMAIL_UPDATE_DRAFT.json` is 2.8 KB against 14 KB for `CREATE_EMAIL_DRAFT` (no descriptions or titles), and both carry version `20261206_00` while the other 11 carry `20261125_00`. The output schemas are also loose: `UpdateDraftResponse.message` is `{"type": "object", "additionalProperties": true}` and `GetDraftResponse.message` (`DraftMessage`) has no required field, so `test_contract.py` passes for any message body. Yet the agent depends on the exact shape: `gmail_update_draft` reads `data.message.threadId`, `messageId`/`id` and `payload` from `GMAIL_GET_DRAFT` (`tools/gmail.py:431-444`) and, per S3 (section "Real Gmail path vs mock path", c), takes its fail-safe "Could not read the draft" branch if the real shape differs.
- Failure scenario: Composio changes or already differs in `GET_DRAFT`'s answer (for example `threadId` absent or `payload` shaped differently). The mock, the snapshot, the contract test, the integration tests and every benchmark run stay green because the mock was written to the hand-made snapshot; in production every draft edit fails with "Could not read the draft" or silently loses the quoted original.
- Evidence: `SLUGS` printed from the script (11 slugs; the schemas directory has 13 files). Output schemas read with a small script: `UpdateDraftResponse.message = {additionalProperties: true, type: object}`; `DraftMessage` has no `required`. `test_every_handler_has_a_contract_case` only compares `CALLS` with `HANDLERS`, not with the snapshot list.
- Suggested fix: add both slugs to `SLUGS` and re-snapshot with a real key (a person step), commit the real files, and tighten the output assertions for the fields the agent reads (`message.threadId`, `message.messageId`, `message.payload` for `GET_DRAFT`; `id` and `message.id` for `UPDATE_DRAFT`). Add a test that every key of `HANDLERS` is in `SLUGS`.
- Fix class: needs-assessment (re-snapshotting changes the files the contract test reads)
- Test idea: `test_every_handler_slug_is_snapshotted`: parse `SLUGS` from the script (with `ast`) and assert `set(HANDLERS) <= set(SLUGS)`. Fails today for the two draft slugs.

### S7-02: Sending a brand-new draft returns a different `threadId` than the draft had
- Severity: low
- Confidence: verified-by-running for the mock. That real Gmail keeps the draft's thread id is from the Gmail API's documented behaviour (`drafts.send` returns the message in the draft's thread); I could not compare against Composio.
- Where: `mock_gmail/store.py:312-355` (`send`, with `replace_message_id`) and `:234-249` (`_thread_for`); `tools.py:317-329` (`send_draft`).
- What is wrong: `send()` pops the draft message first, then inserts the sent message with `thread_hint=<the draft's thread id>`. For a reply draft the thread still holds the earlier messages, so the hint resolves. For a new conversation the draft was alone in its thread (thread id = the draft's own message id), the hint now matches nothing, and `_thread_for` falls through to `return message.id`, so the sent message starts a new thread with a new id.
- Failure scenario: "draft a note to Bob" then, after confirmation, `gmail_send_draft`. The create response says `threadId` T1; the send response says T2. An agent (or the user's follow-up "reply on that thread") that kept T1 and calls `gmail_reply_to_thread(thread_id=T1)` gets "Thread not found" on the mock; on Gmail the thread id is unchanged. The existing test `test_draft_send_delivers_to_correspondent_and_threads` only covers a reply draft in an existing thread, so it cannot see this.
- Evidence: offline script on a fresh `MockGmail` (frozen clock): `draft: r7000000000000000004 msg 1a25060060000003 thread 1a25060060000003` then `sent: msg 1a25060060000006 thread 1a25060060000006 labels ['SENT']`.
- Suggested fix: in `send()`, when `replace_message_id` is given, remember the replaced draft's `thread_id` and, if `_thread_for` finds no earlier message in that thread, give the sent message that thread id instead of its own id.
- Fix class: needs-assessment (changes ids the agent sees on the main send path)
- Test idea: create a draft without `thread_id`, send it, assert `sent["threadId"] == draft["message"]["threadId"]`; then `GMAIL_REPLY_TO_THREAD` on that id succeeds.

### S7-03: The mock accepts any `attachment.s3key` and fabricates an empty attachment, so a path that cannot work in production succeeds in the mock
- Severity: low
- Confidence: verified-by-reading. Composio's handling of an unknown key is from its schema text ("references an existing file ... in S3"); I could not call it.
- Where: `mock_gmail/tools.py:129-139` (`_attachments`: `s3key=item.get("s3key")`, no data, `size` 0), `:239,306,388` (callers); `agents/execution_agent/tools/gmail.py:58-66,157-166` (both tools expose `attachment`).
- What is wrong: schema validation only checks that `s3key`, `name` and `mimetype` are strings. The handler then creates an attachment with that key, no content and size 0, and the message is created, sent and delivered. S3-03(e) already notes that nothing in OpenPoke uploads to Composio, so every `s3key` a model supplies is invented; a real call with an invented key cannot resolve a file.
- Failure scenario: a benchmark scenario or QA session asks "attach the lease notice to my reply". The model fills `attachment` with a made-up key. The mock reports success and the benchmark scores the task done; in production the call errors or sends nothing useful.
- Evidence: reading the handler path (`create_email_draft` -> `_attachments` -> `Attachment(s3key=...)`, no lookup anywhere); `test_forward_copies_attachments_and_leaves_system` is the only attachment test and it uses the forward path (copied data), not `attachment`.
- Suggested fix: reject an `s3key` the mock did not issue (for example only keys that start with a prefix the mock hands out for attachments it holds), with Composio-style error text, or at least add a warning to the call's audit (`ctx.warnings`) so reports can count it.
- Fix class: needs-assessment
- Test idea: `GMAIL_CREATE_EMAIL_DRAFT` with `attachment={"s3key": "made/up", "name": "a.pdf", "mimetype": "application/pdf"}` returns `successful: false` (or records a warning), and no message with an empty attachment exists.

### S7-04: Every Composio user id gets the same mailbox, and the backend restores the active id itself, so the mock cannot show S2-02 or any wrong-user bug
- Severity: low
- Confidence: verified-by-reading (`client.py`, `service.py`); the mock-side behaviour is also asserted by `test_auto_connect_any_user_until_disconnected`.
- Where: `server/services/gmail/client.py:94-103` (`prepare_gmail_backend` sets `MOCK_DEFAULT_USER_ID` when no id is stored); `mock_gmail/service.py:232-247` (`_auto_connection`, `mailbox_for_user`), `:209-220` (`connections` creates one per listed user id); `benchmarks/harness.py:39-40` (`AUTO_CONNECT=1`).
- What is wrong: with auto-connect on (the default and the benchmark setting), any non-empty `user_id` that was not disconnected is linked on first use to the one user mailbox, and listing connected accounts for a user id creates the connection. On start-up the mock path also fills in the active user id. The real path does neither: S2-02 shows that after a restart the real backend has no active user id and the watcher silently does nothing. A benchmark or QA run on the mock therefore always has a working id, and a call made with a wrong or stale user id still works.
- Failure scenario: the server restarts. On the mock, `prepare_gmail_backend` restores `mock-user` and the watcher polls; on Composio the watcher is idle until the Settings modal is opened. QA sessions never reveal it.
- Evidence: reading the two functions above; S2-02's description of the real path.
- Suggested fix: keep auto-connect for the demo, but give the harness and QA a strict mode (`AUTO_CONNECT=0` plus an explicit connect step) and add one test that starts the watcher in that mode, so the restart behaviour is exercised.
- Fix class: needs-assessment
- Test idea: with `auto_connect=False` and no stored active id, `watcher._poll_once()` does nothing and says why; after a `connect` it polls. Also assert `FakeConnectedAccounts.list(user_ids=["x"])` creates no connection when auto-connect is off.

### S7-05: `a b OR c` is parsed as `(a AND b) OR c`; Gmail probably binds `OR` tighter, so common LLM queries over-match
- Severity: low
- Confidence: verified-by-running for the mock. What Gmail does is unverified: I recall that Gmail evaluates `OR` before the implicit AND (`from:x invoice OR receipt` = `from:x AND (invoice OR receipt)`), but I could not check offline and the Composio schema text does not say.
- Where: `mock_gmail/query.py:162-181` (`parse_or` / `parse_and`), grammar in the module docstring (lines 3-10); `agents/execution_agent/tasks/search_email/gmail_internal.py:22-27` (the helper is told "same syntax as Gmail UI" and writes the query itself).
- What is wrong: the mock uses ordinary boolean precedence. The search helper's LLM writes queries such as `from:amazon subject:order OR subject:receipt`.
- Failure scenario: on the busy mailbox, `from:alice invoice OR receipt` returns Bob's "Receipt 99" because it matches `receipt` alone. If Gmail groups the OR first, the real answer is Alice's mail only. The search quality the benchmark scores would then depend on an engine rule that may differ from production.
- Evidence: offline script, four messages (two from Alice, two from Bob): `from:alice invoice OR receipt -> ['alice/invoice', 'alice/lunch+receipt', 'bob/receipt']`, while `from:alice (invoice OR receipt)` gives only Alice's two. The existing table in `test_query.py` has `lunch OR contract` but no OR next to another term.
- Suggested fix: decide from a real Gmail check (one manual query), then either keep and document the rule or make `OR` bind its two neighbours first. Any change moves search results, so it needs the baseline comparison in mind (the frozen baseline ran on the same engine).
- Fix class: needs-assessment (changes search results, so comparability with the frozen baseline)
- Test idea: `test_query` case `from:alice invoice OR receipt` with the expected set that matches the verified Gmail rule.

### S7-06: A handler exception other than `ToolError` escapes `execute()`, so the call is missing from the audit and the agent gets a `RuntimeError` instead of an envelope
- Severity: low (the inputs that trigger it are unusual; the structure is the finding)
- Confidence: verified-by-running
- Where: `mock_gmail/service.py:252-283` (`except ToolError` only; the `AuditEntry` is appended after the `try`); `tools.py:328,392,413` (the three `assert`s); consumers `benchmarks/harness.py:521,556` (`mock.audit` slice per turn).
- What is wrong: Composio reports a failed tool as `{"successful": false, "error": ...}`; the mock does that for `ToolError`, but any other exception propagates through `FakeTools.execute` to `execute_gmail_tool`, which wraps it in `RuntimeError("<slug> invocation failed: ...")`. Because the audit entry is only appended after the `try` block, that call does not appear in `mock.audit`, in the persisted audit or in the QA feed, so call counts per turn undercount exactly the calls that failed.
- On the `assert`-for-validation lead: the three asserts check `result.sent is not None`. `SendResult.sent` is `None` only when the sender has no mock mailbox, and the sender is always the connected mailbox's own `from_header`, so no ordinary or malformed model argument reaches them (they are store invariants, not argument checks). The exceptions I could reach were unusual: an epoch in milliseconds in `after:` (`ValueError: year 55840 is out of range`), a very large `newer_than:` number (`OverflowError`), and a CR or LF in a draft subject (the draft is created, then `GMAIL_GET_DRAFT`, verbose `GMAIL_LIST_DRAFTS` and `GMAIL_FETCH_EMAILS` with payload raise `ValueError` for it).
- Failure scenario: the search helper writes `after:1700000000000`; the helper sees "GMAIL_FETCH_EMAILS invocation failed: year 55840 is out of range" (Gmail would just return nothing), retries with another query, and the failed call is invisible in the turn's audit.
- Evidence: 12 fetch calls with odd queries: 5 raised (`ValueError`, 3 x `OverflowError`, `RecursionError`) and `len(mock.audit)` was 7 afterwards (the other 7 calls). Draft with subject `"Plans\nBcc: x"`: create succeeded, then `GMAIL_LIST_DRAFTS verbose=True` and `GMAIL_GET_DRAFT` raised `ValueError: Header values may not contain linefeed or carriage return characters`.
- Suggested fix: in `execute()`, `except Exception` after `except ToolError`: record the audit entry with the error, log with the traceback, and return the same failure envelope (message "Internal error ..."). Optionally bound the numeric arguments in `_parse_date` and `_parse_relative`.
- Fix class: needs-assessment (changes the error shape an agent sees)
- Test idea: monkeypatch one handler to raise `ValueError`; assert `execute(...)` returns `successful: False`, `mock.calls(slug)` has the entry with `error` set, and `execute_gmail_tool` does not raise.

## Leads checked

Prompt leads 1 to 5, then the other focus items.

1. **Asserts used as validation reachable from LLM arguments:** refuted for the three asserts (see S7-06: store invariants, unreachable with any argument that passes schema validation). What the agent sees for other non-`ToolError` exceptions is a `RuntimeError` from `execute_gmail_tool`, caught in `search_email._perform_search` and in `ExecutionAgentRuntime`; S7-06.
2. **Every tool the agent can call is implemented with the same argument names:** confirmed. Agent tools map to `GMAIL_CREATE_EMAIL_DRAFT`, `SEND_DRAFT`, `GET_DRAFT` plus `UPDATE_DRAFT`, `DELETE_DRAFT`, `FORWARD_MESSAGE` (`recipients` list, wrapper maps it), `REPLY_TO_THREAD`, `GET_CONTACTS`, `GET_PEOPLE`, `LIST_DRAFTS`, `SEARCH_PEOPLE`; the search helper and the watcher use `GMAIL_FETCH_EMAILS`, the profile read uses `GMAIL_GET_PROFILE`. All 13 are in `HANDLERS`, checked by strict-mode tests. The one weak part is the provenance of two snapshots (S7-01).
3. **Mock returns what the real API cannot, or omits what it always returns:** S7-02 (thread id after sending a new draft), S7-03 (any `s3key`), S7-04 (any user id, one mailbox). The mock never fails transiently or slowly (no fault injection, no latency), so S3-01 and S3-02 cannot show in any benchmark; that is a test gap, not a defect. Message resources lack `historyId`, `internalDate`, `snippet`, `sizeEstimate`, but those are optional in the snapshotted schema.
4. **Concurrent mutation (two sends):** refuted. `send_draft` runs inside `store.mutate()` (an `RLock`), 300 trials of two threads sending the same draft gave `{('False', 'True'): 300}` and 300 sent messages; the loser gets "Requested entity was not found.", as for a consumed real draft. Measured but not filed (out of scope after the steer): tool handlers read `mailbox.messages` without the lock, and a delivery from another thread during a `GMAIL_FETCH_EMAILS` gave `RuntimeError: dictionary changed size during iteration` 547 times in 6 s with a 520-message mailbox. The benchmark delivers on the same event loop (`harness.py:485`), so only a QA-UI compose route (sync route, thread pool) overlapping an agent search can hit it.
5. **State size and reload for the busy mailbox:** the busy mailbox (65 messages) is 186 KB, `save()` 1.5 ms, reload 3.6 ms, and benchmarks run with `STATE_PATH=memory` (no file at all). Measured but not filed: with persistence on, the persisted audit (2,000 records, each preview up to 4,000 characters) grows the file to 9.5 MB, after which a `save()` takes 48 ms, one `deliver` 109 ms and a reload 184 ms; also an unreadable state file (one invalid record, truncation) is replaced by an empty state on the next start with only a warning, and `StoreState` has no `version` field.
6. **Search operator matcher (`_match_term`, complexity 36):** the common operators behave as intended on the normal paths (`from:`, `to:`, `subject:`, `label:` with names and ids, `is:`, `has:attachment`, `filename:`, `category:`, `in:`, `after:`/`before:` with `YYYY/MM/DD` and epoch seconds, `newer_than`/`older_than` with `d`, `m` (months), `y`, quotes, parentheses, braces, `-`, `NOT`, `OR`, case-insensitive operators). `after:`/`before:` in UTC with `before:` exclusive matches the real tool's own description ("evaluate whole calendar days in UTC; before: is exclusive"). Gaps: precedence (S7-05). Unsupported operators (`has:drive`, `is:snoozed`, an unparseable date) match nothing silently, and the warning goes only to the audit, not to the agent; I did not file it because the benchmark mailbox has no such mail. Also observed, not filed: text after a stray `)` is dropped.
7. **`FrozenClock`** (the class is `FrozenClock`, there is no `MockClock`): correct; `advance` has no caller, tests use `set`; `parse_duration`'s `m` = minutes against Gmail's months in `newer_than` is documented in both places and tested (`newer_than:10m`). The benchmark uses `SystemClock`.
8. **`service.py`:** `mark` (complexity 21) is a flat list of independent label rules with no wrong branch; `spam=False` does not move the mail back to INBOX, `trash` does not remove INBOX, both only reachable from the QA UI. Draft lifecycle (create, update by replace, send, delete) is consistent; sending twice is not idempotent for reply and forward, as in Composio (S3-01).
9. **`mime.py`:** shapes follow the stdlib `email` package; non-ASCII bodies round-trip; CR or LF in a header value raises (S7-06). **`tools.py:182`** SHA-1 is a pagination-token key (static report: add `usedforsecurity=False`).
10. **`records.py`:** pydantic defaults ignore extra fields on load; `Message`, `Mailbox` and `StoreState` validate types only. No finding.
11. **Seed data:** `seed_demo` and `seed_busy` are deterministic, use `.test` domains and relative offsets from the clock; the correspondent concept (a mailbox for an outside sender) is used consistently.
12. **Cross-user isolation and `user_id`:** one mailbox for all Composio user ids by design (S7-04); the Gmail `user_id` argument must be `me` or the mailbox address (`check_user_id`), else "Delegation denied".

## Read and found sound

- Argument names, defaults, bounds and `required` come from the snapshots through `jsonschema`; unknown arguments are dropped with a warning (strict mode in tests makes them errors); `forward_message` rejects the old `recipient_email` name (tested).
- Pagination: opaque offset token bound to the query (`_key`), a mismatched token gives a clean error; `LIST_DRAFTS` uses `next_page_token` as in Composio's output schema; `FETCH_EMAILS` uses `nextPageToken` and `resultSizeEstimate`.
- Draft rules: reply draft keeps its thread only when the subject still matches; an edit without `thread_id` leaves the conversation, as the code comment says real Gmail does; sending a draft without recipients is refused; the second `send_draft` of one draft fails.
- Bcc: stored on the sender's copy and the draft, removed from every recipient copy; mail to yourself lands once in INBOX.
- `_valid_address`, `split_addresses`: recipient strings with a newline or a semicolon are rejected on Python 3.13 (`parseaddr` is strict there; older 3.12 patch levels parse more loosely, so this check depends on the interpreter).
- Persistence: temp file plus `os.replace` under an `RLock`; `save_soon` debounces audit writes; the unreadable-file path logs and continues.
- `quote_block`'s `tz_label` prints the UTC clock time under the given label, but OpenPoke never passes `timezone`, so the output is "UTC" with UTC time, which is what the tool documents.
- `mailbox.py` read side (folders, threads, details) and its user-side compose helpers agree with the facade; S6 covers the routes on top.

## Test gaps

1. A recorded-response contract test: real `GMAIL_GET_DRAFT`, `UPDATE_DRAFT`, `CREATE_EMAIL_DRAFT`, `SEND_DRAFT` and `FETCH_EMAILS` answers (from one manual capture) replayed through `gmail_update_draft` and the search parser, so the mock is compared with something other than its own snapshot (S7-01). `test_contract.py` also needs a negative control: feed a wrong body and assert the validator rejects it, otherwise the loose output schemas make it vacuous.
2. New draft, send, same `threadId` (S7-02): fails today.
3. A search table with LLM-style queries that mix an implicit AND with `OR` (S7-05), and one asserting what an unsupported operator or unparseable date returns and whether the agent is told.
4. Fault injection on the mock (a handler that raises, a send whose outcome the agent does not see): audit entry and error envelope (S7-06); it is also the hook S3-01 and S3-02 need.
5. Attachment with an unknown `s3key` (S7-03): whatever behaviour is chosen, pin it.
6. A start-up test with `auto_connect=False` for the watcher and the active-user-id restore (S7-04).
7. A test that `HANDLERS`, `CALLS` in `test_contract.py` and the script's `SLUGS` are the same set (S7-01).
8. `test_tools._wait_for` polls a debounced timer with a 3 s limit (`test_audit_survives_a_restart`); a fake timer or an explicit `flush` would remove the timing dependence.
