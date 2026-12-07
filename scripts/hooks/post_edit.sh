#!/usr/bin/env bash
# Claude Code PostToolUse hook (Edit|Write): keep every file an agent touches formatted and lint-clean.
# Python: ruff safe-fix + format, then fail (exit 2, message goes back to the agent) if violations remain.
# TypeScript: prettier only (eslint with type information is too slow per edit; scripts/lint.sh runs it).
# Never blocks on anything else. Reads the hook JSON on stdin.
set -uo pipefail

ROOT="${CLAUDE_PROJECT_DIR:-$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)}"
FILE="$(python3 -c 'import json,sys; print(json.load(sys.stdin).get("tool_input",{}).get("file_path",""))' 2>/dev/null || true)"
[ -n "$FILE" ] && [ -f "$FILE" ] || exit 0
case "$FILE" in "$ROOT"/*) ;; *) exit 0 ;; esac

RUFF="$ROOT/.venv/bin/ruff"
[ -x "$RUFF" ] || RUFF="$(command -v ruff || true)"

case "$FILE" in
  *.py)
    [ -n "$RUFF" ] || exit 0
    cd "$ROOT" || exit 0
    "$RUFF" check --fix --quiet "$FILE" >/dev/null 2>&1
    "$RUFF" format --quiet "$FILE" >/dev/null 2>&1
    if ! out="$("$RUFF" check --output-format concise "$FILE" 2>&1)"; then
      printf 'ruff: violations remain in %s (fix them; do not silence with noqa or per-file-ignores):\n%s\n' "${FILE#"$ROOT"/}" "$out" >&2
      exit 2
    fi
    ;;
  "$ROOT"/web/*.ts | "$ROOT"/web/*.tsx)
    PRETTIER="$ROOT/web/node_modules/.bin/prettier"
    [ -x "$PRETTIER" ] || exit 0
    "$PRETTIER" --write --log-level silent "$FILE" >/dev/null 2>&1
    ;;
esac
exit 0
