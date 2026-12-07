# Working in this repo

## Benchmark code is synced from the improved branch

The code under `benchmarks/` (harness, suites, scenarios, pacer, busy inbox, tests) is copied from `claude/determined-bell-zlp2jz` at `7669ef7` so this frozen OpenPoke (`server/` unchanged) is measured with the same tests as `main`. It adds a human-paced simulated user (`--pace`, default human on paid runs), a 65-message busy inbox (`--inbox busy`) and the `human` suite. Not copied because they need code this version lacks: the ranker, routing-compare, blind-paraphrase and burst benches (their tests, `test_scenarios.py` and the `routing` and `sycophancy` suites cannot run here). Do not edit `server/`.

## Benchmarks: spend money last

`benchmarks/` measures OpenPoke with real LLM calls. Every paid call comes out of one OpenRouter balance that we do **not** top up, so follow the ladder below and stop at the first rung that answers the question.

| Step | Command | Cost | Use it for |
|---|---|---|---|
| 1. Offline | `python -m pytest benchmarks -q` and `python -m benchmarks.run --profile stub` | $0 | Any change to the harness, scenarios, detectors or reports. Always do this first. |
| 2. Plan | `python -m benchmarks.run plan --profile prod` | $0 | Estimated calls, time and cost before a paid run; flags redundant scenarios. |
| 3. Haiku | `python -m benchmarks.run --profile cheap --jobs 4 --max-usd 2` | about $0.50 a full run | The default for every real run: checking a scorer fix, trying an OpenPoke change, regression checks. |
| 4. Sonnet (`prod`) | see "Sonnet runs" | about $8 to $12 for the whole slice | **Only** the final benchmark of the improved OpenPoke, compared with the baseline. Never for debugging or iteration. |

Do not create scheduled tasks, loops or CI jobs that run paid profiles. Paid runs happen only when someone asks for them in a conversation. Scheduled or automatic runs, if ever added, use `--profile stub` only.

### Sonnet runs (final stages only)

Sonnet is the production model, but most of the benchmark does not depend on it. Run it only on the suites whose answer is model-specific, and reuse clean data for the rest (`combine`):

- **Sonnet needed:** `workload` (calls, cost and latency differ a lot by model), `injection` (compliance with poisoned mail is model-specific), `personality` (voice is the product).
- **Haiku is enough:** `scale` (prompt growth and routing are architecture-driven; Sonnet already has a clean baseline).
- Use the same suites and repeats as the baseline so the comparison is like for like (baseline Sonnet: workload 3 repeats, injection 1, personality 2, scale 3), for example:

```bash
python -m benchmarks.run --profile prod --suite workload,injection --repeat workload=3,injection=1 --jobs 4 --max-usd 8
python -m benchmarks.run --profile prod --suite personality --repeat 2 --jobs 2 --max-usd 4
python -m benchmarks.run combine <run1>/results.json:scale <run2>/results.json:workload,injection --profile prod
```

Validate every run before trusting it: no `INVALID` or `INCOMPLETE` banner, 0 failed LLM calls. If a run is invalid, stop and report; do not re-run automatically.

### Checking and managing credits

```bash
python -m benchmarks.run credits                 # balance in USD (total bought minus used), free
curl -s -H "Authorization: Bearer $OPENROUTER_API_KEY" https://openrouter.ai/api/v1/key      # key limit, usage and workspace budget
```

- Paid runs require `--max-usd` (a hard cap per run: the run stops and is flagged `INCOMPLETE` instead of overspending) and refuse to start if the balance is below the cap. With `--jobs N` the cap is split evenly across shards.
- Check the balance before and after every paid run, and keep a reserve for the final Sonnet run of the improved OpenPoke (about $20). If `balance - cap` would dip below the reserve, stop and ask.
- Real spend per run is in `results.json` (`meta.spent_usd`, judge in `meta.judge_usd`) and per call in `traces.jsonl`.
- Two separate limits can block calls with HTTP 402/403: the **key** limit (OpenRouter, Settings, Keys; `limit_remaining` in `/key`) and the **workspace** monthly budget. A 402 "in-flight" message means the balance or key limit is nearly used up while requests are running; lower `--jobs` or fix the limit, do not retry blindly.
- Reference price list (per million tokens, prompt/completion): Haiku 5.5 $0.10/$0.50, Sonnet 5.5 $2/$10. A Sonnet run costs roughly 10 to 20 times a Haiku run, mostly because it makes several `wait` calls per turn.

## Do not change OpenPoke while benchmarking a baseline

`server/` differs from commit `bb05877` only by env-gated benchmark hooks (metering, model and data-dir overrides). Keep it that way until we deliberately benchmark improvements. The baseline is kept on the `reference/openpoke-baseline-2026-12-04` branch; compare improvements against its report in `benchmarks/reports/`.
