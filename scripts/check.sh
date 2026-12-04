#!/usr/bin/env bash
# The offline gate. Costs $0, needs no API key or network.
#
#   ./scripts/check.sh          server + benchmark tests, in parallel (~1 min). Includes an
#                               end-to-end stub benchmark run, so the harness is exercised too.
#   ./scripts/check.sh --full   the same, then the default-size stub profile (~2.5 min more).
#                               Run this once before a paid benchmark; not after every edit.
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

"$PY" -m pytest -c server/pytest.ini -q -n "${PYTEST_WORKERS:-4}" server benchmarks "$@"

if [ "$FULL" = 1 ]; then
  echo "==> stub benchmark profile (default sizes)" >&2
  "$PY" -m benchmarks.run --profile stub
fi
