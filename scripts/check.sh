#!/usr/bin/env bash
# The offline gate. Costs $0, needs no API key or network.
#
#   ./scripts/check.sh          scripts/lint.sh (ruff, mypy, eslint, tsc, prettier; ~40 s), then the server and
#                               benchmark tests in parallel (~2.5 min), then the web unit tests. Includes an end-to-end stub
#                               benchmark run, so the harness is exercised too.
#   ./scripts/check.sh --full   the same, then the default-size stub profile (~2.5 min more).
#                               Run this once before a paid benchmark; not after every edit.
#   CHECK_SKIP_LINT=1 ./scripts/check.sh   tests only
#
# Extra arguments go to pytest:  ./scripts/check.sh -k ranker
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"

FULL=0
if [ "${1:-}" = "--full" ]; then FULL=1; shift; fi

PY=.venv/bin/python
if [ ! -x "$PY" ] || ! "$PY" -c "import fastapi, pytest, xdist, jsonschema" 2>/dev/null; then
  echo "==> dev environment missing or incomplete; running scripts/setup.sh" >&2
  ./scripts/setup.sh >&2
fi

if [ -z "${CHECK_SKIP_LINT:-}" ]; then ./scripts/lint.sh; fi

"$PY" -m pytest -q -n "${PYTEST_WORKERS:-4}" "$@"

# Frontend unit tests (the avatar's pure mapping). They run on Node's own test runner with type
# stripping (Node 22.6+), so there is nothing to install; older Node skips them with a note.
if node --experimental-strip-types -e 0 >/dev/null 2>&1; then
  npm --prefix web test --silent
else
  echo "==> skipping web tests: Node 22.6+ is needed (found $(node --version))" >&2
fi

if [ "$FULL" = 1 ]; then
  echo "==> stub benchmark profile (default sizes)" >&2
  "$PY" -m benchmarks.run --profile stub
fi
