# Build progress

## Done (on main)
- [x] Phases 1-3: directory, two-stage ranker, Jev client, inbox + fan-in, steering, heartbeat, core memory/identity, context window (feat/agent-overload-core, main 04c9796, 142 tests)

## Remaining
- [ ] Offline benchmark tables (needs benchmarks/ on main, user builds it)
- [ ] Live runs: routing N=200, burst, idle heartbeat, sycophancy old vs new (needs benchmarks/)
- [ ] Fixes from the numbers
- [ ] README section "OpenPoke upgrades" (needs final tables; draft after benchmarks land)

## Waiting on user
- benchmarks/ pushed to main
- Web-UI smoke test on mocked Gmail
- /code-review medium
- Approve final README write-up
- Record 2-min demo
- Make repo public

## Notes
- openpoke-upgrades retired; plan read from main.
- CI note: composio can't build in cloud (pysher); tests need `pip install pytest pytest-asyncio jsonschema` plus requirements minus composio.
RUNNING since 2026-12-04T08:08:06Z
