#!/usr/bin/env bash
# Static checks. Costs $0, needs no API key or network.
#
#   ./scripts/lint.sh          ruff (lint + format check), mypy, the vocabulary and naming checks, then the web checks
#                              (eslint, tsc, prettier)
#   ./scripts/lint.sh --py     Python only (what the Claude Code Stop hook runs)
#   ./scripts/lint.sh --fix    first apply ruff's safe fixes, ruff format and prettier, then check
#
# check.sh runs this before the tests. Tool versions are pinned (server/requirements-dev.txt, web/package.json).
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"

PY_ONLY=0
FIX=0
for arg in "$@"; do
  case "$arg" in
    --py) PY_ONLY=1 ;;
    --fix) FIX=1 ;;
    *) echo "usage: scripts/lint.sh [--py] [--fix]" >&2; exit 2 ;;
  esac
done

BIN=.venv/bin
if [ ! -x "$BIN/ruff" ] || [ ! -x "$BIN/mypy" ]; then
  echo "==> dev environment missing or incomplete; running scripts/setup.sh" >&2
  ./scripts/setup.sh >&2
fi

step() { printf '\033[1;34m==>\033[0m %s\n' "$*" >&2; }

if [ "$FIX" = 1 ]; then
  step "ruff check --fix, ruff format"
  "$BIN/ruff" check --fix --quiet . || true   # the check below reports what is left
  "$BIN/ruff" format --quiet .
fi

step "ruff check"
"$BIN/ruff" check .
step "ruff format --check"
"$BIN/ruff" format --check .
step "mypy"
"$BIN/mypy"
step "vocabulary (docs/NAMING.md section B)"
"$BIN/python" scripts/check_vocab.py
step "naming (docs/NAMING.md section A)"
"$BIN/python" scripts/check_naming.py

if [ "$PY_ONLY" = 1 ]; then exit 0; fi

if [ ! -d web/node_modules ]; then
  echo "==> web/node_modules missing; running scripts/setup.sh" >&2
  ./scripts/setup.sh >&2
fi
cd web
if [ "$FIX" = 1 ]; then
  step "prettier --write"
  npx --no-install prettier --write --log-level warn .
fi
step "eslint"
npm run --silent lint
step "tsc"
npm run --silent typecheck
step "prettier --check"
npx --no-install prettier --check --log-level warn .
