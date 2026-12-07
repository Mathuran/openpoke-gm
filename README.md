# OpenPoke 🌴

A chat assistant for your email and reminders. You talk to one assistant, and it hands the real work to background agents. It is a simplified, open-source take on [Interaction Company’s](https://interaction.co/about) [Poke](https://poke.com/).

This fork of [OpenPoke](https://github.com/shlokkhemani/OpenPoke) tackles **agent overload**: staying useful as background work and history pile up.

[Design](DESIGN.md) · [Benchmarks](BENCHMARK.md)

## Demo

![Sending a saved draft: the chat, the avatar acting out the work, and the test panel logging each step](docs/avatar/avatar-demo.gif)

| The chat, the avatar and the test panel | It saves a draft and asks before sending |
|---|---|
| <img src="docs/avatar/banner-desktop.png" alt="The OpenPoke app searching a mailbox" width="520"> | <img src="docs/avatar/draft-confirmation.png" alt="A saved draft to Bob and the question whether to send it" width="300"> |

## Features

- **Email by chat:** search, summarise, draft, edit drafts, and send once you confirm.
- **Reminders and important-email alerts** that reach you without being asked.
- **One reply at a time:** messages sent close together are answered together.
- **Change your mind mid-task:** "make it Friday instead" stops the work and redoes it.
- **Picks up past work:** it finds the agent that handled a matter before, even from a small detail.
- **Remembers** the facts and preferences you tell it.
- **An animated avatar** shows what it is doing in the background.
- **Try it safely:** a mock Gmail with a demo mailbox, and a panel showing what happened in each turn.

## Quick start

You need Node.js 18+, npm 9+ and an [OpenRouter](https://openrouter.ai/) API key. The setup script installs [uv](https://docs.astral.sh/uv/) and Python 3.12+ if you don't have them. No Gmail account is needed to try it.

```bash
git clone https://github.com/Mathuran/openpoke-gm
cd openpoke-gm
./scripts/setup.sh   # backend and frontend dependencies, and a .env file
```

Set these two values in `.env`:

```
OPENROUTER_API_KEY=your-key
OPENPOKE_GMAIL_BACKEND=mock
```

Start both servers (Ctrl+C stops them):

```bash
./scripts/dev.sh     # backend on :8001, frontend on :3000
```

Open [http://localhost:3000](http://localhost:3000) and ask: *Do I have an email from Alice about an invoice?*

## Getting started

### Use your real Gmail

1. Sign in at [composio.dev](https://composio.dev/), create an API key and set up a Gmail integration.
2. In `.env`, set `COMPOSIO_API_KEY` and `COMPOSIO_GMAIL_AUTH_CONFIG_ID`, and remove the `OPENPOKE_GMAIL_BACKEND=mock` line.
3. Start the app, open *Settings → Gmail* and complete the sign-in.

### Before you run it

- The server has no sign-in and listens on all network interfaces, so run it only on a trusted machine.
- Each model call and its messages, which can contain email text, are logged in `server/data/`.

### Manual setup

```bash
cp .env.example .env
uv venv --python ">=3.12" .venv
uv pip install -r server/requirements-dev.txt -r server/requirements-composio.txt
npm install --prefix web
uv run --no-sync python -m server.server --reload   # terminal 1
npm run dev --prefix web                            # terminal 2
```

### Run the checks

```bash
./scripts/check.sh   # lint, types, tests and a stub benchmark; offline and free, about 3 minutes
```

## Documentation

- [Design](DESIGN.md): the problem, the architecture and the decisions behind it
- [Benchmarks](BENCHMARK.md): results, and how to run them
- [Mock Gmail](server/services/mock_gmail/README.md) and [avatar](web/avatar-src/README.md): notes for developers
- [Naming rules](docs/NAMING.md) and [code review](docs/review/README.md)

## License

MIT — see [LICENSE](LICENSE).
