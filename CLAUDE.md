# Working in this repo

## Setup and offline checks

`./scripts/setup.sh` (the cloud environment runs it) installs everything: `.venv` with the app and test dependencies, `web/` packages, `.env`, and it puts `.venv/bin` on `PATH` in cloud/CI shells. It ends by checking that the tests collect and the benchmark CLI starts. Do not `pip install` into the system Python; if `python -c "import fastapi"` fails, run `./scripts/setup.sh` (about 15 s). Do not poll for other processes with `pgrep -f` loops; run commands in the foreground (or `run_in_background`) and wait for them.

## Benchmarks: spend money last

`benchmarks/` measures OpenPoke with real LLM calls. Every paid call comes out of one OpenRouter balance that we do **not** top up, so follow the ladder below and stop at the first rung that answers the question.

| Step | Command | Cost | Use it for |
|---|---|---|---|
| 1. Offline | `./scripts/check.sh` (all tests in parallel, including an end-to-end stub benchmark; about 1 min). Before a paid run add `--full` (also runs the default-size stub profile; about 3 more min) | $0 | Any change to the harness, scenarios, detectors or reports. Always do this first. |
| 2. Plan | `python -m benchmarks.run plan` | $0 | Estimated calls, time and cost before a paid run; flags redundant scenarios. |
| 3. Haiku | `python -m benchmarks.run --profile cheap --jobs 4 --max-usd 2` | about $0.50 a full run | The default for every real run: checking a scorer fix, trying an OpenPoke change, regression checks. |
| 4. Sonnet | see "Sonnet runs" | about $8 to $12 for the whole slice | **Only** the final benchmark of the improved OpenPoke, compared with the baseline. Never for debugging or iteration. |

Do not create scheduled tasks, loops or CI jobs that run paid profiles. Paid runs happen only when someone asks for them in a conversation. Scheduled or automatic runs use `--profile stub` only.

**One approved exception (4 Dec 2026, until the build ends Mon 7 Dec):** the cloud scheduled task "OpenPoke upgrades hourly builder" may make **at most one Haiku run per hourly run**: `python -m benchmarks.run --profile cheap --jobs 4 --max-usd 2`. It may run it only when all of these hold:
- the offline step (row 1) has passed first;
- the run measures a change the builder just made, or a baseline comparison the plan calls for;
- the balance rules below still hold, including the Sonnet reserve.

The builder never runs Sonnet or `--profile prod`; that final run stays a step for a person.

### Sonnet runs (final stages only)

On `main`, OpenPoke itself defaults to Haiku, so `--profile prod` means "the Settings defaults" (Haiku, overridable with `OPENPOKE_*_MODEL`). Pass `--model anthropic/claude-sonnet-5.5` to benchmark Sonnet explicitly. The LLM judge is always Sonnet (`PROD_MODEL` in `server/config.py`), so judged scores stay comparable across runs.

Sonnet is the production model, but most of the benchmark does not depend on it. Run it only on the suites whose answer is model-specific, and reuse clean data for the rest (`combine`):

- **Sonnet needed:** `workload` (calls, cost and latency differ a lot by model), `injection` (compliance with poisoned mail is model-specific), `personality` (voice is the product).
- **Haiku is enough:** `scale` (prompt growth and routing are architecture-driven; Sonnet already has a clean baseline).
- Use the same suites and repeats as the baseline so the comparison is like for like (baseline Sonnet: workload 3 repeats, injection 1, personality 2, scale 3), for example:

```bash
python -m benchmarks.run --profile prod --model anthropic/claude-sonnet-5.5 --suite workload,injection --repeat workload=3,injection=1 --jobs 4 --max-usd 8
python -m benchmarks.run --profile prod --model anthropic/claude-sonnet-5.5 --suite personality --repeat 2 --jobs 2 --max-usd 4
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

## Baseline vs improvements

The baseline of the original OpenPoke (before the agent-directory, ranker, inbox and memory work) is frozen on the `reference/openpoke-baseline-2026-12-04` branch (pre-benchmark commit `bb05877` plus env-gated benchmark hooks): its report is `benchmarks/reports/openpoke-baseline-2026-12-04.html` with raw results in `benchmarks/reports/data/` (Haiku 5.5 and Sonnet 5.5). `main` has the improvements. The final benchmark of `main` uses the same suites and repeats as the baseline so the comparison is like for like; diff its `results.json` against the files in `benchmarks/reports/data/`.

**Legacy mode on `main`:** `--agent-mode legacy` (or `OPENPOKE_AGENT_MODE=legacy`, or Settings → Agent setup in the web app) runs the original agents from the current code, so the baseline can be re-measured on `main` next to the improved setup. Offline, its LLM inputs (interaction prompt and tools, classifier prompt and schema, execution prompt and history format) are byte-identical to `bb05877`. It has not been checked against the frozen paid baseline numbers, so treat the frozen report as the reference and a legacy run as a like-for-like A/B on today's harness. Same spending rules: a legacy run is a paid run like any other. Any new behaviour must be gated with `is_legacy()` from `server/agent_mode.py`, or the A/B stops being honest; `server/test_agent_mode.py` shows how each branch is tested.

The only benchmark hooks in `server/` are env-gated no-ops (LLM metering, `OPENROUTER_BASE_URL`, `OPENPOKE_*_MODEL`, `OPENPOKE_DATA_DIR`). New on-disk state must use `data_dir()` from `server/config.py`, never a hard-coded path, or the benchmark would touch real data. If OpenPoke's turn plumbing changes (inbox, batching, execution agents), re-run `./scripts/check.sh` (free): it catches harness patches that no longer fit.
