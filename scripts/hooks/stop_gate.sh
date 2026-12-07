#!/usr/bin/env bash
# Claude Code Stop hook: do not let an agent finish a turn that left Python lint, format, type, vocabulary or naming errors.
# Exits 0 when the stop hook already blocked once this turn (stop_hook_active), otherwise a failing check would
# loop forever, and when no Python, TypeScript or Markdown files changed (nothing to gate).
set -uo pipefail

ROOT="${CLAUDE_PROJECT_DIR:-$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)}"
ACTIVE="$(python3 -c 'import json,sys; print(json.load(sys.stdin).get("stop_hook_active", False))' 2>/dev/null || echo False)"
[ "$ACTIVE" = "True" ] && exit 0

cd "$ROOT" || exit 0
[ -x .venv/bin/ruff ] && [ -x .venv/bin/mypy ] || exit 0
[ -n "$(git status --porcelain -- '*.py' '*.ts' '*.tsx' '*.md' pyproject.toml 2>/dev/null)" ] || exit 0

if ! out="$(./scripts/lint.sh --py 2>&1)"; then
  printf 'scripts/lint.sh --py failed; fix these before finishing:\n%s\n' "$out" | tail -60 >&2
  exit 2
fi
exit 0
