#!/usr/bin/env bash
# One-shot, idempotent setup for OpenPoke: Python venv + backend deps,
# frontend deps, and a .env file. Safe to re-run at any time.
#
#   ./scripts/setup.sh
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"

log() { printf '\033[1;34m==>\033[0m %s\n' "$*"; }
die() { printf '\033[1;31merror:\033[0m %s\n' "$*" >&2; exit 1; }

# --- Prerequisites -----------------------------------------------------------
command -v node >/dev/null || die "Node.js 18+ is required (https://nodejs.org)"
command -v npm  >/dev/null || die "npm 9+ is required"
NODE_MAJOR="$(node -p 'process.versions.node.split(".")[0]')"
[ "$NODE_MAJOR" -ge 18 ] || die "Node.js 18+ required (found $(node --version))"

# uv manages the Python interpreter, the virtualenv and all Python packages.
if ! command -v uv >/dev/null 2>&1; then
  log "Installing uv (https://docs.astral.sh/uv/)"
  curl -LsSf https://astral.sh/uv/install.sh | sh
  export PATH="$HOME/.local/bin:$HOME/.cargo/bin:$PATH"
  command -v uv >/dev/null 2>&1 || die "uv install failed; see https://docs.astral.sh/uv/getting-started/installation/"
fi

# --- Backend -----------------------------------------------------------------
if [ ! -x .venv/bin/python ]; then
  # uv finds a local Python 3.12+ or downloads one if none is available (3.12 is the floor: PEP 701 f-strings).
  log "Creating virtualenv (.venv) with Python >=3.12"
  uv venv --quiet --python ">=3.12" .venv
fi

log "Installing backend dependencies"
uv pip install --quiet --python .venv/bin/python -r server/requirements-dev.txt
# Composio is optional here: it can fail to build in sandboxes/CI (pysher).
# Mock Gmail, the tests and the benchmarks work without it.
if ! uv pip install --quiet --python .venv/bin/python -r server/requirements-composio.txt; then
  printf '\033[1;33mnote:\033[0m composio failed to install; continuing (real Gmail needs it, mocks/tests/benchmarks do not)\n'
fi

# --- Frontend ----------------------------------------------------------------
log "Installing frontend dependencies"
if [ -f web/package-lock.json ]; then
  npm ci --prefix web --no-audit --no-fund --loglevel=error
else
  npm install --prefix web --no-audit --no-fund --loglevel=error
fi

# --- Environment file --------------------------------------------------------
if [ ! -f .env ]; then
  cp .env.example .env
  log "Created .env from .env.example"
  # Prefill any keys already exported in the shell (e.g. cloud environments).
  for key in OPENROUTER_API_KEY COMPOSIO_API_KEY COMPOSIO_GMAIL_AUTH_CONFIG_ID; do
    value="${!key:-}"
    if [ -n "$value" ]; then
      # Use a temp file instead of sed -i so values with special chars/BSD sed are safe.
      awk -v k="$key" -v v="$value" 'BEGIN{FS=OFS="="} $1==k{print k"="v; next} {print}' .env > .env.tmp && mv .env.tmp .env
      log "  filled $key from environment"
    fi
  done
fi

missing=()
for key in OPENROUTER_API_KEY COMPOSIO_API_KEY COMPOSIO_GMAIL_AUTH_CONFIG_ID; do
  value="${!key:-$(grep -E "^${key}=" .env 2>/dev/null | head -1 | cut -d= -f2- || true)}"
  case "$value" in ""|your_*_here) missing+=("$key");; esac
done

# --- Test and benchmark infrastructure --------------------------------------
# Make `python`, `pytest` and `python -m benchmarks.run` resolve to .venv in later shells of a
# cloud/CI container (agents otherwise fall back to the system Python and reinstall everything).
# Only done where nobody has a personal shell to protect: cloud sessions and CI.
if [ -n "${CLAUDE_CODE_REMOTE:-}${CI:-}" ]; then
  hook='export PATH="'"$ROOT"'/.venv/bin:$PATH"  # openpoke-gm venv'
  for rc in "$HOME/.bashrc" "$HOME/.profile"; do
    grep -qF "# openpoke-gm venv" "$rc" 2>/dev/null || printf '%s\n' "$hook" >> "$rc"
  done
fi
mkdir -p benchmarks/results  # gitignored; paid runs write here

# Fail now, not an hour later: the tests must import and be collectable, and the benchmark CLI must start.
log "Verifying test and benchmark infrastructure"
# Importing the server builds its stores and runs the start-up migration, so do it against a throwaway data
# directory, never the real server/data (which may hold reminders or mail state).
verify_dir="$(mktemp -d)"
trap 'rm -rf "$verify_dir"' EXIT
OPENPOKE_DATA_DIR="$verify_dir" .venv/bin/python -m pytest --collect-only -q >/dev/null || die "test collection failed (run: .venv/bin/python -m pytest --collect-only -q)"
OPENPOKE_DATA_DIR="$verify_dir" .venv/bin/python -m benchmarks.run plan >/dev/null || die "benchmarks.run plan failed"

log "Setup complete."
if [ "${#missing[@]}" -gt 0 ]; then
  printf '\033[1;33mnote:\033[0m add these to .env (or export them) before chatting: %s\n' "${missing[*]}"
fi
echo "Run the app with:  ./scripts/dev.sh"
echo "Offline checks:     ./scripts/check.sh   (tests + stub benchmark, free; --full for the default-size stub run)"
