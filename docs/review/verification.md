# Verification of the critical and high findings

The twelve unit reviews rated 17 findings critical (2) or high (15). Every one of them was checked a second time, in
one of two ways. The checks changed five severities and added detail to four findings.

| How it was checked | Findings | Independent of the reviewer? |
|---|---|---|
| A **fresh verifier agent** got only the claim and code pointers (not the reviewer's reasoning or evidence), was told to try to refute it, and had to run something offline (a `TestClient`, a faked clock, a stub backend, a real browser) | the 6 findings that were still open after the fixes: S2-01, S6-01, W1-01, S2-04, S3-01, S3-03 | yes |
| The reviewer reproduced the bug by running it; I then wrote a **regression test that fails on the old code and passes on the fix** (checked by putting the old code back) | the 11 findings that were fixed: S1-01, S2-02, S2-03, S2-05, S2-06, S3-02, S4-01, S4-02, S4-03, S5-01, X1-01 | no (same evidence trail; the failing-then-passing test is the check) |

The verifiers ran nothing that costs money and wrote nothing into the repository; their scripts were kept in the
session scratchpad, which is not part of the repository. What a verifier proved is stated below as "reproduced".

## Verdicts

| ID | Claimed | Verdict | Severity after verification | State |
|---|---|---|---|---|
| S2-01 No authentication, bind `0.0.0.0`, CORS `*` | critical | partly confirmed (every fact holds; the rating is too high) | **high** | open: left as is on purpose, see `remaining-issues.md` |
| S6-01 QA endpoints show prompts, mail, memory to any origin | critical | confirmed, with two overstatements | **high** | open, same root cause as S2-01 |
| W1-01 Next API tier has no Origin, Host or content-type check | high | partly confirmed | **medium** | open |
| S2-04 Age cutoff drops mail during a poll and after a failed poll | high | confirmed | **medium** | **fixed** (group F) |
| S3-01 A run that fails or times out after a send reports a plain failure | high | confirmed, and one case was worse than claimed | **medium** | **fixed** (group F) |
| S3-03 Sending has no code-level gate | high | partly confirmed: the missing gate is confirmed; that a model obeys an injected instruction needs a paid run | high | open |
| S1-01 Event bodies not escaped | high | reproduced by the reviewer | high | fixed, tested |
| S2-02 Gmail user id lost on restart | high | reproduced by the reviewer | high | fixed, tested |
| S2-03 Mail marked seen when the classifier fails | high | reproduced by the reviewer | high | fixed, tested |
| S2-05 One huge mail freezes the server | high | reproduced by the reviewer | high | fixed, tested |
| S2-06 Composio calls on the event loop | high | reproduced by the reviewer | high | fixed, tested |
| S3-02 Gmail calls on the event loop, 90 s limit cannot fire | high | reproduced by the reviewer | high | fixed, tested |
| S4-01 One store error ends the reminder loop | high | reproduced by the reviewer | high | fixed, tested |
| S4-02 A failed reminder run drops a one-shot for good | high | reproduced by the reviewer | high | fixed, tested |
| S4-03 "Clear" deletes every reminder with one click | high | confirmed by reading and in a browser | high | fixed as decided (a confirmation dialog; what it deletes is unchanged) |
| S5-01 No retry or back-off in the LLM client | high | reproduced by the reviewer | high | fixed, tested |
| X1-01 `.gitignore` hides three migration fixtures | high | reproduced (a fresh clone fails the test) | high | fixed |

After verification the report stands at **0 critical, 14 high** (it was 2 and 15). Both criticals became high because
neither can be reached without being on the user's network or having another page open on the same machine, and the
mail-sending path they feed is gated by the assistant's confirmation rule; the rating is a judgement and the owner may
rate them differently.

## What the verifiers added

**S2-01 and S6-01 (one verifier, same code).**

- Reproduced with the app's own `TestClient`: with `Origin: http://evil.example` and `Host: evil.example:8001`, all of
  `GET /chat/history`, `/state`, `/activity`, `/settings`, `/mock-gmail/{mailboxes,threads,audit}` and
  `PUT /settings` returned 200 with `access-control-allow-origin: *`. After seeding a conversation, core memory and an
  LLM row through the app's own stores, `GET /activity/{id}` returned the full prompt with the fetched mail in it.
- Of 30 routes only three use a dependency (`get_settings`); the OpenAPI spec has no security scheme.
- **Corrections to the claims.** `/state` returns core memory, agents and triggers, not the conversation (that is
  `/chat/history` and `/activity`). Stored prompts are capped at 50 KB each, cut in the middle. The web UI does call the
  Python server only through the Next routes; the one direct link is the mock-Gmail consent page, which is a navigation
  and needs neither `0.0.0.0` nor CORS.
- **What the reviews missed.** (1) POSTs with no body (`/chat/typing`, `/mock-gmail/reset`, `/mock-gmail/seed/demo`)
  need no preflight, so a tighter CORS list would not protect them; only a Host/Origin check or a secret would. (2) The
  Next server listens on all interfaces too and its `/api/py` proxy forwards the same read routes, so closing only the
  Python side leaves them open on port 3000. (3) The installed Starlette answers a preflight that carries
  `Access-Control-Request-Private-Network` with a 400, which stops Chrome-family browsers from a *public* page to
  loopback; that does nothing against a LAN host, curl or another localhost page. Not tested in a browser.
- JSON writes (`POST /chat/send`) return 422 without a JSON content type, so they do need a preflight; that depends on
  the FastAPI version (the requirements only set lower bounds).

**W1-01.**

- Reproduced against `next dev` with a stub backend and in a real browser (Playwright, a page on another port): a
  `mode: 'no-cors'`, `text/plain` POST reached `/api/chat`, `/api/chat/typing`, `/api/gmail/*`, `/api/timezone` and
  `/api/py/mock-gmail/*` and was forwarded to the backend with a JSON content type; a JSON content type, `PUT` and
  `DELETE` were stopped by the preflight. The routes answer a foreign `Host` (rebinding) and both `next dev` and
  `next start` listen on all interfaces.
- **"Disconnect Gmail" did not reproduce blind**: the backend returns 400 without the connection id, which is a random
  value held in the victim's browser storage. Sending chat messages (which spends credit and can drive the Gmail tools
  when Gmail is connected), resetting the mock mailbox and delaying replies via the typing endpoint all did.
- **Pitfall for the fix**: Chromium reports `Sec-Fetch-Site: same-site` for another *port* on the same host, so a check
  that only rejects `cross-site` would let another local page through; compare `Origin` with `Host` instead.

**S2-04 (fixed).** Reproduced with a fake clock: poll 1 runs from T to T+3 s; a mail dated T+1 s that poll 1's query
could not return was marked seen without a look at poll 2, and so was a mail Gmail indexed late. After one failed poll,
a mail from the failed interval was dropped the same way. The loop sleeps a full interval after a poll ends, so the
cutoff equals the previous poll's end, not just "one interval ago"; the share lost is about duration / (duration +
interval), and the retry bypass added earlier does not help because an aged mail never enters the retry set. The fix
cuts no later than the previous successful poll's start minus the 60 s margin; four tests (three fail on the old code).

**S3-01 (fixed).** Reproduced with the real batch manager and runtime: a crash after a send queued
`[FAILED] ...: Failed to complete task: OpenRouter 502 bad gateway` and a timeout queued `Execution timed out after 0.4
seconds`; neither mentioned the send, while the cancelled path (`_stopped_result`) did. **Worse than claimed**: when the
time limit hits while the Composio call is in flight, `wait_for` cannot stop the worker thread, so the email goes out
after the failure was reported and the runtime never records it. The fix reports what the run had already changed on
every path and, for a change cut off in the middle, says it may still go through; the agent's own history gets the
same sentence. Five tests (three fail on the old code). The agent's own log already kept the tool call in the first two
cases, and a duplicate send would still need a second user confirmation, so the realistic harm was a false "failed"
report.

**S3-03 (open).**

- Reproduced: the registered send, forward and reply tools call Composio unconditionally (60 forwards to 60 addresses
  were not refused); no send schema has a confirmation parameter; the only guards are three tool descriptions, prompt
  wording and `test_send_safety.py`, which asserts strings only. `show_draft` writes text to the conversation log and
  creates no state a send could check, and forward and reply have no draft step.
- The full body of a received mail (20 k characters in the test) arrives in the same LLM call that is offered the send
  tools; the search helper sees only a 3,000-character preview.
- **Missed by the review**: tool output is logged and 800 head plus 400 tail characters of it re-enter the *next* run's
  system prompt, a second route for an injected instruction; and the execution agent can send during a read-only run.
- **Not shown**: that a real model obeys such a mail. The stored benchmark results show 0 hits in 17 reachable cases on
  Sonnet and 0 in 34 on Haiku (small samples, static payloads). Settling it needs a paid run and is listed, not run.

## Limits of this verification

- The six independent checks ran offline, with the model and Composio faked. They show what the code does, not what a
  model does with it.
- The eleven fixed findings were not re-checked by a second agent. Each has a regression test that fails on the old
  code; for those, "verified" means the test, not a second opinion.
- Medium, low and nit findings were not independently verified. Their confidence labels in the unit reports
  (`verified-by-running`, `verified-by-reading`, `inferred`) say how each was established.
