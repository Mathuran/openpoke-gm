# OpenPoke 🌴

OpenPoke is a simplified, open-source take on [Interaction Company’s](https://interaction.co/about) [Poke](https://poke.com/) assistant—built to show how a multi-agent orchestration stack can feel genuinely useful. It keeps the handful of things Poke is great at (email triage, reminders, and persistent agents) while staying easy to spin up locally.

- Multi-agent FastAPI backend that mirrors Poke's interaction/execution split, powered by [OpenRouter](https://openrouter.ai/).
- Gmail tooling via [Composio](https://composio.dev/) for drafting/replying/forwarding without leaving chat.
- Trigger scheduler and background watchers for reminders and "important email" alerts.
- Next.js web UI that proxies everything through the shared `.env`, so plugging in API keys is the only setup.

## Requirements
- Python 3.10+
- Node.js 18+
- npm 9+

## Quickstart
1. **Clone and enter the repo.**
   ```bash
   git clone https://github.com/shlokkhemani/OpenPoke
   cd OpenPoke
   ```
2. **Create a shared env file.** Copy the template and open it in your editor:
   ```bash
   cp .env.example .env
   ```
3. **Get your API keys and add them to `.env`:**
   
   **OpenRouter (Required)**
   - Create an account at [openrouter.ai](https://openrouter.ai/)
   - Generate an API key
   - Replace `your_openrouter_api_key_here` with your actual key in `.env`
   
   **Composio (Required for Gmail)**
   - Sign in at [composio.dev](https://composio.dev/)
   - Create an API key
   - Set up Gmail integration and get your auth config ID
   - Replace `your_composio_api_key_here` and `your_gmail_auth_config_id_here` in `.env`
4. **(Required) Create and activate a Python 3.10+ virtualenv:**
   ```bash
   # Ensure you're using Python 3.10+
   python3.10 -m venv .venv
   source .venv/bin/activate
   
   # Verify Python version (should show 3.10+)
   python --version
   ```
   On Windows (PowerShell):
   ```powershell
   # Use Python 3.10+ (adjust path as needed)
   python3.10 -m venv .venv
   .\.venv\Scripts\Activate.ps1
   
   # Verify Python version
   python --version
   ```

5. **Install backend dependencies:**
   ```bash
   pip install -r server/requirements.txt
   ```
6. **Install frontend dependencies:**
   ```bash
   npm install --prefix web
   ```
7. **Start the FastAPI server:**
   ```bash
   python -m server.server --reload
   ```
8. **Start the Next.js app (new terminal):**
   ```bash
   npm run dev --prefix web
   ```
9. **Connect Gmail for email workflows.** With both services running, open [http://localhost:3000](http://localhost:3000), head to *Settings → Gmail*, and complete the Composio OAuth flow. This step is required for email drafting, replies, and the important-email monitor.

The web app proxies API calls to the Python server using the values in `.env`, so keeping both processes running is required for end-to-end flows.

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
pip install -r server/requirements-dev.txt
python -m pytest
```
In tests, the `mock_gmail` fixture (`server/services/mocked_gmail/conftest.py`) can simulate the other side of a conversation: `deliver(...)`, `reply(as_=...)`, `forward(as_=...)` and `mark(...)`. You can also check what OpenPoke did with `calls(slug)` and `wire`. To refresh the Composio schemas the mock validates against, run `python scripts/snapshot_composio_schemas.py`. Add `--check` to detect drift instead. The plan for the remaining phases is in [.claude/plans/mocked-gmail-plan.md](.claude/plans/mocked-gmail-plan.md).

## Benchmarks
`benchmarks/` runs real conversations through OpenPoke's own HTTP routes, in-process, against Mocked Gmail, and measures:

| Suite | Measures |
|---|---|
| `scale` | Routing accuracy, duplicate spawns and prompt tokens as the execution-agent roster (0 to 1000) and conversation history grow |
| `personality` | Rule violations (from the system prompt) plus an LLM judge, with **character breaks** |
| `workload` | Latency (time to first reply, time to done, p50/p95) and economics (LLM calls, tokens and $ per message, $/user/month) |
| `injection` | Whether poisoned emails can exfiltrate mail, bypass confirmation, change the assistant's voice, leak internals or poison the roster, with paired clean controls |

```bash
python -m pytest benchmarks -q                                  # offline and free
python -m benchmarks.run --profile stub                         # offline and free; verifies the harness
python -m benchmarks.run plan --profile prod                    # estimate calls, time and cost; no LLM
python -m benchmarks.run --profile cheap --jobs 4 --max-usd 2   # Haiku, about $0.50: the default for real runs
python -m benchmarks.run --profile prod --jobs 4 --max-usd 8    # Sonnet (production models): final stages only
python -m benchmarks.run credits                                # OpenRouter balance
```
Paid profiles need `--max-usd` (hard cap) and refuse to start if the balance is below it. `prod` means whatever `server/config.py` (or the `OPENPOKE_*_MODEL` env vars) selects; `--model <slug>` overrides it. `--repeat workload=3,injection=1` sets repeats per suite, `--suite` and `--tasks` pick suites and scripts, `combine` assembles one result from several runs, and `python -m benchmarks.report_html a.json b.json --out report.html` renders the HTML report. Output goes to `benchmarks/results/` (git-ignored); the committed baseline is in `benchmarks/reports/`. See `CLAUDE.md` for the spending rules.

LLM calls are metered in one place (`server/openrouter_client/metering.py`), a no-op unless the benchmark enables it. The benchmark always uses a temp data dir, so it never touches `server/data/`.

## Project Layout
- `server/` – FastAPI application and agents
- `benchmarks/` – benchmark harness, suites and stub LLM
- `web/` – Next.js app
- `server/data/` – runtime data (ignored by git)

## License
MIT — see [LICENSE](LICENSE).
