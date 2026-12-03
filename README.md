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
uv pip install -r server/requirements.txt
npm install --prefix web
uv run python -m server.server --reload   # terminal 1
npm run dev --prefix web              # terminal 2
```

## Project Layout
- `scripts/` – `setup.sh` (one-shot install) and `dev.sh` (run both servers)
- `server/` – FastAPI application and agents
- `web/` – Next.js app
- `server/data/` – runtime data (ignored by git)

## License
MIT — see [LICENSE](LICENSE).
