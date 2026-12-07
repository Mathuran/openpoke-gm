#!/usr/bin/env bash
# Start the FastAPI backend (:8001) and Next.js frontend (:3000) together.
# Runs setup first if dependencies are missing. Ctrl+C stops both.
#
#   ./scripts/dev.sh
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"

if [ ! -x .venv/bin/python ] || [ ! -d web/node_modules ]; then
  "$ROOT/scripts/setup.sh"
fi

# Honor ports from .env / environment.
set -a; [ -f .env ] && . ./.env; set +a
PORT="${OPENPOKE_PORT:-8001}"
# The web app's API routes proxy to this URL (their default is :8001): follow the backend's port.
export PY_SERVER_URL="${PY_SERVER_URL:-http://localhost:${PORT}}"

pids=()
cleanup() {
  trap - INT TERM EXIT
  for pid in "${pids[@]:-}"; do [ -n "$pid" ] && kill "$pid" 2>/dev/null || true; done
  wait 2>/dev/null || true
}
trap cleanup INT TERM EXIT

echo "==> Backend:  http://localhost:${PORT}  (docs at /docs)"
uv run --no-sync python -m server.server --reload --port "$PORT" &
pids+=($!)

echo "==> Frontend: http://localhost:3000"
npm run dev --prefix web &
pids+=($!)

# Exit as soon as either process dies.
wait -n
