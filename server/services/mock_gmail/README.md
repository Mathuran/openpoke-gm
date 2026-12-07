# Mock Gmail (local Gmail clone)
Set `OPENPOKE_GMAIL_BACKEND=mock` to swap Composio for Mock Gmail, a local Gmail clone in `server/services/mock_gmail/`. No Composio key or Gmail account is needed, and no real email is sent. Everything above the Composio client runs unchanged: the agent tools, email search and the important-email watcher. On an empty mailbox the mock loads a small demo mailbox. Mail addressed to anyone outside the mock is captured instead of sent.

| Variable | Default | Purpose |
|---|---|---|
| `OPENPOKE_GMAIL_BACKEND` | `composio` | `mock` turns on the mock mailbox |
| `OPENPOKE_MOCK_GMAIL_USER_EMAIL` / `OPENPOKE_MOCK_GMAIL_USER_NAME` | `me@openpoke.test` / `OpenPoke Tester` | Identity of the connected mailbox |
| `OPENPOKE_MOCK_GMAIL_STATE_PATH` | `server/data/mock_gmail.json` | Where the mailbox persists; `memory` keeps it in memory only |
| `OPENPOKE_MOCK_GMAIL_AUTO_CONNECT` | `1` | Treat Gmail as already connected; `0` uses the Settings → Gmail flow with a mock consent page |
| `OPENPOKE_MOCK_GMAIL_SEED` | `demo` | Seed for an empty mailbox (`demo` or `none`) |
| `OPENPOKE_MOCK_GMAIL_STRICT` | `0` | `1` rejects arguments that aren't in Composio's schema |

## Testing against it

In tests, the `mock_gmail` fixture (`server/services/mock_gmail/conftest.py`) can simulate the other side of a conversation: `deliver(...)`, `reply(as_=...)`, `forward(as_=...)` and `mark(...)`. You can also check what OpenPoke did with `calls(slug)` and `wire`. To refresh the Composio schemas the mock validates against, run `uv run --no-sync python scripts/snapshot_composio_schemas.py`. Add `--check` to detect drift instead. The plan for the remaining phases is in [.claude/plans/mocked-gmail-plan.md](../../../.claude/plans/mocked-gmail-plan.md).
