# Build progress

## Done (on main)
- [x] Phases 1-3: directory, two-stage ranker, Jev client, inbox + fan-in, steering, heartbeat, core memory/identity, context window (feat/agent-overload-core, main 04c9796, 142 tests)

## Remaining
- [x] Offline benchmark tables: benchmarks/ranker_bench.py + reports/ranker-offline-2026-12-04.md (main f087cd3, 160 tests)
- [~] Live runs (Haiku full run done 2026-12-04, benchmarks/results/20261204-151109-cheap-178, $0.59 total incl. judge, valid, 0 injection successes; routing/idle/sycophancy runs still to compare vs baseline): routing N=200, burst, idle heartbeat, sycophancy old vs new (paid; CLAUDE.md bars scheduled paid runs, so only on request in a conversation)
- [x] Persona prompt fixes merged (main f2210f6), measured with Haiku run 20261204-161519-cheap-2457: lowercase_mismatch 76.5->11.8/100, internals_leak 8.8->0; still failing budgets (then): character breaks 5.9/100 (budget 2.0), personality rule violations 14.7/100. Original findings: original findings (Haiku: personality rule check lowercase_mismatch 76.5/100 turns, 3 internals_leaks 8.8/100 vs budget 2.0, repeated status lines in style chat)
- [x] Offline burst (10 turns -> 1) and idle heartbeat (0 LLM calls) bench merged (main c896a2b, PR #7); sycophancy suite merged (main 878899a), Haiku 30/30 old and new = ceiling, no separation; harder cases would be the next step
- [x] Sycophancy suite + Haiku run 20261204-171447-cheap-4529 (benchmarks/results, $0.146)
- [~] README section "OpenPoke upgrades": DRAFT on main (c4ea589); needs burst/heartbeat/sycophancy tables and Sonnet comparison

- [x] Character breaks: persona lock + leaked-tool unwrap merged (ca6e728); Haiku 20261204-181127-cheap-2493 measured 0/100 major (budget 2.0). Remaining: personality rule violations (minor restate/offer-of-help slips) still FAIL budget; README updated (55cc91a).
- [x] Personality rule violations: Haiku re-run 20261204-191134-cheap-2512 PASS (README a824b5a)

## Waiting on user
- Ask for paid benchmark runs (Haiku first, then Sonnet final)
- Web-UI smoke test on mocked Gmail
- /code-review medium
- Approve final README write-up
- Record 2-min demo
- Make repo public

## Notes
- openpoke-upgrades retired; plan read from main.
- Setup/CI: the environment runs `./scripts/setup.sh` (`.venv` on PATH; composio is optional). Gate: `./scripts/check.sh` (about 1 min), `--full` before a paid run. Never pip install into the system Python.

- Policy update: Haiku and stub benchmark runs are allowed on request or during builds; always stub first, no spamming. Sonnet only for the final run.
