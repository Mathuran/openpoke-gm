# Build progress

## Done (on main)
- [x] Phases 1-3: directory, two-stage ranker, Jev client, inbox + fan-in, steering, heartbeat, core memory/identity, context window (feat/agent-overload-core, main 04c9796, 142 tests)

RUNNING since 2026-12-04 16:09 UTC

## Remaining
- [x] Offline benchmark tables: benchmarks/ranker_bench.py + reports/ranker-offline-2026-12-04.md (main f087cd3, 160 tests)
- [~] Live runs (Haiku full run done 2026-12-04, benchmarks/results/20261204-151109-cheap-178, $0.59 total incl. judge, valid, 0 injection successes; routing/idle/sycophancy runs still to compare vs baseline): routing N=200, burst, idle heartbeat, sycophancy old vs new (paid; CLAUDE.md bars scheduled paid runs, so only on request in a conversation)
- [~] Fixes from the numbers: prompt edit on feat/persona-prompt-fixes (pushed, unmerged, unmeasured; 160 passed); original findings (Haiku: personality rule check lowercase_mismatch 76.5/100 turns, 3 internals_leaks 8.8/100 vs budget 2.0, repeated status lines in style chat)
- [ ] README section "OpenPoke upgrades" (needs final tables; draft after benchmarks land)

## Waiting on user
- Ask for paid benchmark runs (Haiku first, then Sonnet final)
- Web-UI smoke test on mocked Gmail
- /code-review medium
- Approve final README write-up
- Record 2-min demo
- Make repo public

## Notes
- openpoke-upgrades retired; plan read from main.
- CI note: composio can't build in cloud (pysher); tests need `pip install pytest pytest-asyncio jsonschema` plus requirements minus composio.

- Policy update: Haiku and stub benchmark runs are allowed on request or during builds; always stub first, no spamming. Sonnet only for the final run.

