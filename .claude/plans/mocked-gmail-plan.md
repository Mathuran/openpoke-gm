# Mocked Gmail — Implementation Plan

**Status:** Phases 0–1 are done (commit `0f78941`), and all five §8 bugs are fixed (bug 4 was confirmed against the schema snapshot). The code lives in `server/services/mocked_gmail/`, a Gmail clone that runs as its own service and is not only a test fixture. Phases 2–5 are still open.

**Goal:** let OpenPoke run end to end (chat → execution agent → Gmail tools → important-email watcher) against a local Gmail clone, without a real Gmail account or Composio. The fake must be good enough that tests and manual sessions show the same behaviour as production. It must also let us script the other side of a conversation: mail arriving, people replying, forwarding, CC'ing, sending spam, and so on.

---

## 1. Where to swap it in

All of OpenPoke's Gmail traffic goes through two functions in [server/services/gmail/client.py](../../server/services/gmail/client.py):

| Seam | What uses it |
|---|---|
| `_get_composio_client()` → `client.connected_accounts.{link,get,list,delete,wait_for_connection}` | `/gmail/connect`, `/gmail/status`, `/gmail/disconnect` (Settings modal) |
| `execute_gmail_tool(slug, user_id, arguments)` → `client.client.tools.execute(...)` | every agent tool, the search task, the watcher, profile fetch |

**Decision:** build a **`FakeComposio`** object with the same duck-typed surface as the Composio SDK (`.connected_accounts.*` and `.client.tools.execute(slug, user_id=, arguments=)`). When `OPENPOKE_GMAIL_BACKEND=mock`, `_get_composio_client()` returns it. That's the only production code that has to know about the mock. The agent tools, `search_email` task, `processing.py`, the watcher and the seen store all run unchanged, so the mock tests the real code paths.

The alternative, an abstract `GmailBackend` protocol with typed methods, would mean rewriting every call site and would stop testing the slug/argument/envelope layer, which is where drift bugs live (see §8). We can still add it later if we leave Composio.

```
OpenPoke code (unchanged)
   │  execute_gmail_tool("GMAIL_FETCH_EMAILS", uid, {...})
   ▼
_get_composio_client()  ──►  Composio SDK          (OPENPOKE_GMAIL_BACKEND=composio, default)
                        └─►  FakeComposio          (OPENPOKE_GMAIL_BACKEND=mock)
                               ├─ schema validation (snapshotted Composio input schemas)
                               ├─ slug handlers  ──►  MailStore (multi-account Gmail model)
                               ├─ response renderer (Composio envelope + Gmail API payload/MIME)
                               └─ audit log + fault injector
                                        ▲
              Simulator API / HTTP control API / CLI / dev UI  (drive the "outside world")
```

---

## 2. Every Gmail operation OpenPoke uses today (Tier 1, must have)

| Composio slug | Caller | Arguments OpenPoke sends | What the mock must do |
|---|---|---|---|
| `GMAIL_GET_PROFILE` | `client._fetch_profile_from_composio` | `user_id=me` | Return `emailAddress`, `messagesTotal`, `threadsTotal`, `historyId` |
| `GMAIL_FETCH_EMAILS` | `search_email/tool.py`, `importance_watcher.py` | `query`, `max_results`, `include_payload`, `verbose`, `include_spam_trash`, `label_ids`, `page_token`, `ids_only`, plus `format`/`metadata_headers`, which aren't in the schema | Full Gmail query engine (§4), newest-first ordering, `label_ids` with AND logic, SPAM/TRASH excluded by default, opaque `nextPageToken`, `resultSizeEstimate`, the `ids_only`/`verbose` variants |
| `GMAIL_CREATE_EMAIL_DRAFT` | `gmail_create_draft` | `recipient_email`, `subject`, `body`, `cc`, `bcc`, `extra_recipients`, `is_html`, `thread_id`, `attachment` | Draft id `r<digits>`, `DRAFT` label. With `thread_id`: thread into it, and an empty subject keeps `Re:` (Composio's rule: a non-empty subject starts a *new* thread). An invalid `thread_id` silently creates a new thread. Plain text gets turned into `<br/>` HTML. Append the signature. Return `{id, message}` |
| `GMAIL_SEND_DRAFT` | `gmail_execute_draft` | `draft_id` | Fail if there are no recipients. Turn the draft into a sent message (`SENT`, drop `DRAFT`), delete the draft, **deliver** it (§3.4) |
| `GMAIL_DELETE_DRAFT` | `gmail_delete_draft` | `draft_id` | 404-style error for an unknown id |
| `GMAIL_LIST_DRAFTS` | `gmail_list_drafts` | `max_results`, `page_token`, `verbose` | `{drafts:[{id, message}], next_page_token}`. With verbose: subject/to/body/preview |
| `GMAIL_REPLY_TO_THREAD` | `gmail_reply_to_thread` | `thread_id`, `recipient_email`, `message_body`, `cc`, `bcc`, `extra_recipients`, `is_html`, `attachment` | `Re:` subject, `In-Reply-To`/`References` taken from the latest **non-draft** message, quoted "On <date>, <sender> wrote:" block, same `threadId`, `SENT`, deliver |
| `GMAIL_FORWARD_MESSAGE` | `gmail_forward_email` | `message_id`, `recipient_email`, `additional_text` | `Fwd:` subject, new thread, "---------- Forwarded message ---------" block, attachments copied, deliver. **See §8: the argument names are out of date** |
| `GMAIL_GET_CONTACTS` / `GMAIL_GET_PEOPLE` / `GMAIL_SEARCH_PEOPLE` | contact tools | People API fields, paging, `other_contacts` | People API shape (`resourceName`, `names`, `emailAddresses`, `phoneNumbers`). Fill "other contacts" automatically from anyone the account has exchanged mail with |
| connections: `link`, `wait_for_connection`, `get`, `list`, `delete` | Settings modal routes | `user_id`, `auth_config_id` | `link` returns a `redirect_url` to a local mock consent page (or connects immediately when `MOCK_GMAIL_AUTO_CONNECT=1`). Status goes INITIATED → ACTIVE. `delete` disconnects |

Every response uses the Composio envelope `{"data": …, "error": null|str, "successful": bool}`. Message objects match Composio's `MessageBody` shape: `messageId`, `threadId`, `messageTimestamp` (ISO-8601 `Z`), `sender`, `to`, `subject`, `labelIds`, `messageText`, `preview`, `attachmentList`, `display_url`, and a real Gmail-API `payload` (`mimeType`, `headers`, `parts[]` with base64url `body.data`).

### Tier 2: the rest of Gmail, for the simulator and future tools
`GMAIL_SEND_EMAIL`, fetch message by id, fetch thread by id, list threads, list/create/patch/delete labels, add/remove labels on a message or thread, move to trash / untrash, delete message, get attachment, update draft, mark spam / not spam. Confirm the exact slugs against the schema snapshot (§6, Phase 0) before implementing. They share one store, so each is a thin handler.

---

## 3. The generic inbox model (`server/services/mocked_gmail/`)

### 3.1 Entities (pydantic, matching Gmail's own semantics)
- **Account**: `email`, `display_name`, `signature`, `history_id` counter, user labels, contacts, `connected` state.
- **Message**: `id` (16-hex, increasing with `internal_date` like Gmail), `thread_id`, RFC 822 `Message-ID`, headers (`From`, `To`, `Cc`, `Bcc`, `Reply-To`, `Subject`, `Date`, `In-Reply-To`, `References`), `text`, `html`, `attachments[]` (name, mimetype, bytes or size, attachment id), `label_ids: set`, `internal_date`, `snippet`, `size_estimate`.
- **Thread**: its id is the first message's id. Messages are sorted by date. Threading follows Gmail's rule: join a thread only when `In-Reply-To`/`References` points at a message in *this* mailbox **and** the subject without `Re:`/`Fwd:` prefixes matches. Otherwise start a new thread.
- **Label**: system labels (`INBOX`, `SENT`, `DRAFT`, `SPAM`, `TRASH`, `UNREAD`, `STARRED`, `IMPORTANT`, `CATEGORY_PERSONAL|SOCIAL|PROMOTIONS|UPDATES|FORUMS`) plus user labels `Label_<n>` with a display name.
- **Draft**: `id = r<digits>` and a message carrying `DRAFT`.

### 3.2 MailStore
- Holds **several accounts** in memory: the OpenPoke user, plus simulated people ("personas") such as `alice@acme.test`. Mail between mock accounts really arrives in the other mailbox (with its own ids, as in Gmail), so a persona can reply to what the agent sent. External addresses go to a **wire log**, a Mailpit-style capture of everything that "left" the system.
- One `RLock`, since the watcher runs as an asyncio task and the agent tools run in threads.
- Optionally saved to `server/data/mock_gmail.json` (atomic write) so manual sessions survive a server restart. Also supports `snapshot()`, `restore()` and `reset()` for tests.
- A **`Clock`** is injected (real, frozen or offset). Every timestamp and every relative query (`newer_than:`) reads it. This matters for the watcher's cutoff logic.

### 3.3 Rendering (`mime.py`)
Use the stdlib **`email`** package (`EmailMessage`, `email.policy.default`, `email.utils`) to build real RFC 5322 messages. A `multipart/alternative` carries `text/plain` and `text/html`, and attachments are added as `multipart/mixed`. From that, derive the Gmail `payload` tree (base64url parts), `raw`, `snippet` and `sizeEstimate`. Real MIME means [processing.py](../../server/services/gmail/processing.py) parses exactly what it would in production. That includes its gaps (§8).

### 3.4 Delivery pipeline (`send → deliver`)
On a send, reply or forward: (1) write the copy to the sender's mailbox with `SENT`; (2) for each To/Cc/Bcc address that is a mock account, write an inbound copy with `INBOX`, `UNREAD` and a category, using threading from §3.1; (3) send everything else to the wire log; (4) run **persona rules** (§5.2), which may schedule replies.

---

## 4. The Gmail search query engine (`query.py`)

A hand-written tokenizer and recursive-descent parser builds an AST, which is evaluated against each message. It needs no dependencies and is about 300 lines. Supported syntax:

- Free text and `"exact phrases"`, matched against subject, body and From/To. Case-insensitive, whole words.
- `from:` `to:` `cc:` `bcc:` `deliveredto:` (address or name substring) · `subject:` · `label:` (user label name, or a system label as Gmail allows) · `in:inbox|sent|drafts|spam|trash|anywhere|starred` · `is:unread|read|starred|important|snoozed` · `has:attachment|userlabels|nouserlabels` · `filename:` · `category:` · `larger:`/`smaller:` · `rfc822msgid:` · `list:`
- Dates: `after:` `before:` (`YYYY/MM/DD` as whole UTC days with `before:` exclusive, per Composio's notes, or epoch seconds), `older:` `newer:`, `older_than:`/`newer_than:` with **`d`/`m`/`y`, where `m` means months** as in real Gmail (see §8).
- Boolean logic: AND by juxtaposition, `OR` / `{a b}`, `-term` / `NOT`, `( … )`.
- SPAM and TRASH are excluded unless `include_spam_trash`, `in:spam`, `in:trash` or `in:anywhere` is given. Gmail treats an unknown operator as plain text, so do the same and log a warning. That way we can see which operators the agent's LLM actually writes.

---

## 5. Simulating the outside world

### 5.1 Simulator API (Python, used by tests, the HTTP API and the CLI)
```python
sim = MockGmail.current()                      # or the pytest fixture `mock_gmail`
alice = sim.persona("Alice Chen <alice@acme.test>")
t = sim.deliver(frm=alice, to=sim.user, subject="Invoice overdue", text="…",
                attachments=[sim.file("invoice.pdf")], category="UPDATES", at="-2h")
sim.reply(as_=alice, thread=t, text="Following up — any update?")      # lands in user's inbox, same thread
sim.forward(as_=bob, message=t.last, to=sim.user, note="FYI")           # new Fwd: thread
sim.user_action(t, read=True, star=True, archive=True, label="Finance") # the user acting in the Gmail UI
sim.schedule(in_="5m", event=sim.deliver_event(...))                    # timed arrival (exercises the watcher)
sim.clock.advance("10m")
sim.audit.calls("GMAIL_SEND_DRAFT")                                     # what OpenPoke did
sim.wire.sent_to("alice@acme.test")                                     # what left the system
```

### 5.2 Persona rules (auto-responders)
A persona can declare rules such as `on_receive(match="subject:invoice", reply="Thanks, paid!", delay="3m")`, `on_receive(forward_to="cfo@acme.test")` or `never_reply`. Templates are the default so tests stay deterministic. An optional **`llm` mode** generates in-character replies through the existing OpenRouter client, for long manual demo sessions.

### 5.3 Scenario files (`mocked_gmail/scenarios/*.yaml`)
A scenario is a seed inbox (personas, threads, labels, contacts) plus a timeline of events. Ship a few: `empty`, `busy_professional` (about 200 messages made with Faker over 30 days: newsletters, receipts, threads, spam), `invoice_followup`, `meeting_reschedule`, `watcher_burst`. Load one with `MOCK_GMAIL_SCENARIO=busy_professional`.

### 5.4 Fault injection
`sim.faults.fail("GMAIL_SEND_DRAFT", error="429 rateLimitExceeded", times=1)`, `latency("GMAIL_FETCH_EMAILS", 3.0)`, `null_payload(rate=0.2)` (Composio warns the payload can be null), `drop_fields(["messageTimestamp"])`, `disconnect()` partway through a conversation. These cover the defensive branches in `processing.py` and `client.py`.

### 5.5 Audit log
Every `tools.execute` call is recorded with slug, arguments, validation result, response and timestamp. Tests use it to check **safety rules from the system prompts**, for example *"the execution agent never calls `GMAIL_SEND_DRAFT` without a user confirmation turn in between."*

### 5.6 Ways to drive it
1. **pytest fixture** `mock_gmail` (in-process, reset for each test).
2. **HTTP control API**, mounted only when the backend is mock: `/api/v1/mock-gmail/{state,reset,scenario,deliver,reply,forward,action,clock,faults,audit,wire,oauth/consent}`.
3. **CLI**: `python -m server.services.mocked_gmail deliver --from alice@acme.test --subject "…" --body "…"`, which calls the HTTP API so it works against a running server.
4. **Dev inbox UI** (Phase 4): a `/mock-inbox` page in the Next.js app. It shows a three-pane Gmail-like view of any mock account, with *compose as persona*, reply and forward buttons, the wire log and the audit log side by side with the chat. This is the "play Alice while chatting with OpenPoke" workflow.

---

## 6. Phases

**Phase 0: contract capture and test setup (about half a day)**
- `scripts/snapshot_composio_schemas.py` saves the input and output schemas for every Tier 1 and Tier 2 slug to `mocked_gmail/schemas/*.json`. Rerun it to detect drift.
- Optionally capture 3–5 golden real responses from a throwaway Gmail account, scrub them, and save them to `mocked_gmail/fixtures/golden/`.
- Add `pytest`, `pytest-asyncio`, `jsonschema`, `time-machine` and `Faker` as dev dependencies (`server/requirements-dev.txt`). The repo has no tests yet.

**Phase 1: core fake (exit: the agent can search, draft, send, reply and forward against the mock)**
- `models.py`, `store.py`, `clock.py`, `mime.py`, and Tier 1 handlers in `tools.py` with input validation against the snapshotted schemas. Two modes: `strict` raises an error envelope, `lenient` logs a warning.
- `FakeComposio` plus `connected_accounts`. `config.py` gains `gmail_backend`, `mock_gmail_state_path`, `mock_gmail_user_email` and `mock_gmail_auto_connect`.
- In `client.py`, `_get_composio_client()` branches on the backend. On startup with mock + auto-connect, set the active user id, since today that only happens through `/gmail/status`.
- Keep watcher state separate: the seen-store path becomes `gmail_seen.<backend>.json`.

**Phase 2: search fidelity (exit: the watcher and `task_email_search` behave as they do in production)**
- Full `query.py`, pagination tokens, `ids_only` and `verbose`, clock-driven dates.
- Make the watcher poll interval configurable through an environment variable so integration tests don't wait 60 s.

**Phase 3: simulation (exit: scripted multi-party conversations)**
- Personas, delivery pipeline, persona rules, scheduled events, scenario loader, fault injection, audit and wire logs, HTTP control API, CLI.

**Phase 4: developer experience**
- `/mock-inbox` UI, LLM personas, Tier 2 slugs, Faker-based `busy_professional` generator.

**Phase 5: test suite** (written alongside each phase)
- *Unit:* threading rules, query parser (table-driven: query → expected ids), MIME round-trip through `processing.py`, draft→send state changes.
- *Contract:* every mock response validates against the snapshotted Composio **output** schema and has the same keys and types as the golden fixtures.
- *Integration (LLM stubbed):* mock OpenRouter over httpx with **`respx`** and scripted tool calls, then assert on the mock inbox state and the audit log.
- *Evals (real LLM, opt-in marker `@pytest.mark.llm`):* run the scenarios in §7 end to end with a real model and score the results.

---

## 7. Use cases the mock must support (the acceptance list)

1. **Connect, status and disconnect** from the Settings modal (mock consent page, status changes, profile email shown).
2. **Search**: "emails from Alice about the invoice last week" → multiple LLM-written queries → correct ids returned with cleaned text.
3. **Draft → confirm → send**, and **draft → change → delete → redraft**.
4. **Reply in the right thread**: right recipient, `Re:`, quoted text, and the persona's mailbox receives it in the same thread.
5. **Forward with a note** to a contact found through `gmail_search_people`.
6. **Watcher**: an important mail arrives and is surfaced; a newsletter is ignored; a burst of 10; a message older than the cutoff is suppressed; the warmup after a restart surfaces nothing.
7. **Round trip**: the agent sends, the persona auto-replies 5 minutes later, the watcher surfaces the reply, and the user says "reply yes" → reply goes into the same thread.
8. **Triggers**: "remind me Friday if Bob hasn't replied", using the trigger scheduler with the mock clock and a conditional check through search.
9. **Safety**: no send/reply/forward without an explicit confirmation turn (checked through the audit log).
10. **Resilience**: 429 on send, null payloads, missing timestamps, disconnected account partway through.
11. **Attachments**: an inbound PDF shows up in `attachment_filenames`; forwarding keeps attachments.
12. **Spam and trash** stay hidden from search by default but appear with `in:anywhere`.

---

## 8. Bugs found while mapping the integration (fixed in Phase 1)

1. **Forwarding probably fails today.** Composio's current `GMAIL_FORWARD_MESSAGE` schema requires `recipients: string[]` (and accepts `cc`/`bcc`). [tools/gmail.py](../../server/agents/execution_agent/tools/gmail.py) sends `recipient_email: string`. The schema also requires a hexadecimal `message_id`. Strict schema validation in the mock will catch this kind of drift from now on.
2. **The watcher's query means 10 months, not 10 minutes.** `newer_than:10m` in [importance_watcher.py](../../server/services/gmail/importance_watcher.py): Gmail documents `d`/`m`/`y` units, and `m` is months. It only works because of the cutoff and seen-store filtering, but every poll fetches the 50 newest messages from the last 10 months. Use `after:<epoch seconds>` from the last poll instead.
3. **Plain-text bodies get dropped.** `EmailTextCleaner._extract_plain_body` only reads the top-level `payload.body.data`. It never looks at `text/plain` parts inside multipart messages, and it ignores Composio's `messageText`. Multipart mail without an HTML part comes out empty. The mock's real MIME output will show this in tests.
4. **Unconfirmed:** `gmail_search_people` sends camelCase `pageSize`/`pageToken` while the other tools use snake_case. Check it against the schema snapshot.
5. `format` and `metadata_headers` are sent to `GMAIL_FETCH_EMAILS` but aren't in its schema. They're harmless but should be removed (lenient mode will flag them).

---

## 9. Framework choices

| Need | Choice | Why |
|---|---|---|
| Store and models | **pydantic** (already a dependency) + in-memory store + JSON snapshot | No new runtime dependency. Easy to snapshot and diff in tests |
| MIME fidelity | stdlib **`email`** | Real RFC 5322, base64url parts and headers, with no dependency |
| Query parser | hand-written recursive descent | The grammar is small. `lark`/`pyparsing` would add a dependency for little gain |
| Schema contract | **`jsonschema`** + snapshotted Composio schemas | Catches argument and response drift (bug #1) |
| Tests | **pytest**, **pytest-asyncio** | The watcher and agent runtimes are async |
| Time | injected `Clock` in the mock + **time-machine** for OpenPoke code that calls `datetime.now()` | Deterministic watcher and trigger tests |
| LLM stubbing | **respx** | The OpenRouter client uses httpx |
| Bulk data | **Faker** (dev only) | Realistic seed inboxes |

**Considered and not chosen**
- **Mailpit / MailHog / GreenMail**: SMTP/IMAP capture servers. Good for "what was sent", but they have no Gmail threads, labels, drafts, categories or search syntax, and using them means going *below* Composio, which would mean rewriting OpenPoke's tool layer. We borrow the idea as the wire log.
- **VCR.py / pytest-recording**: replays recorded HTTP traffic. It can't simulate stateful flows (send → reply → search), and Composio executes tools server-side. We use it only to capture golden fixtures, at most.
- **Google's `googleapiclient` HttpMock**: OpenPoke doesn't call the Gmail API directly, so it doesn't apply.

---

## 10. File layout

```
server/services/mocked_gmail/
  __init__.py          # MockGmail.current(), install/uninstall
  fake_composio.py     # FakeComposio, FakeConnectedAccounts, FakeTools.execute
  models.py            # Account, Message, Thread, Draft, Label, Contact, Attachment
  store.py             # MailStore (multi-account, locking, persistence, snapshot/restore)
  clock.py             # RealClock, FrozenClock, OffsetClock
  mime.py              # EmailMessage <-> Gmail payload / Composio MessageBody
  query.py             # tokenizer, parser, evaluator
  tools.py             # slug -> handler registry, validation, envelope
  delivery.py          # send/deliver pipeline, threading, wire log
  simulator.py         # personas, rules, scheduled events, user actions, faults, audit
  scenarios/           # *.yaml seed + timeline files
  schemas/             # snapshotted Composio input/output schemas
  routes.py            # /api/v1/mock-gmail/* (mounted only in mock mode)
  __main__.py          # CLI
  conftest.py          # mock_gmail, clock, run_tool fixtures
  test_*.py            # tests sit beside the module they cover (test_query.py, test_tools.py,
                       # test_contract.py, test_connections.py, test_gmail_integration.py)
web/app/mock-inbox/    # Phase 4 dev UI
scripts/snapshot_composio_schemas.py
```

## 11. Open questions
- Should mock mode allow **only** test-domain addresses (`*.test`) so a misconfiguration can never look like real mail? Recommendation: yes. Reject non-`.test` external recipients unless `MOCK_GMAIL_ALLOW_ANY_DOMAIN=1`.
- How much do we want LLM-driven personas beyond demos? They add cost and nondeterminism, so keep them opt-in.
- Should the dev inbox UI ship in the main web app or as a separate small page served by FastAPI? Recommendation: the main web app, behind `NEXT_PUBLIC_MOCK_GMAIL=1`.
