# Working in this repo

## Setup and offline checks

`./scripts/setup.sh` (the cloud environment runs it) installs everything: `.venv` with the app and test dependencies, `web/` packages, `.env`, and it puts `.venv/bin` on `PATH` in cloud/CI shells. It ends by checking that the tests collect and the benchmark CLI starts. Do not `pip install` into the system Python; if `python -c "import fastapi"` fails, run `./scripts/setup.sh` (about 15 s). Do not poll for other processes with `pgrep -f` loops; run commands in the foreground (or `run_in_background`) and wait for them.

## Lint, format, types

Python and web code is checked by `./scripts/lint.sh` (ruff lint and format, mypy, the vocabulary and naming checks, eslint, tsc, prettier; about 10 to 40 s, $0), which `./scripts/check.sh` runs before the tests, CI runs, and the Claude Code hooks in `.claude/settings.json` apply while you work (after each edit: ruff safe fixes and format, prettier for web; at the end of a turn that changed Python, TypeScript or Markdown: `lint.sh --py`). Config lives in `pyproject.toml` (ruff, mypy) and `web/` (`.eslintrc.json`, `.prettierrc`, `tsconfig.json`); tool versions are pinned. `./scripts/lint.sh --fix` applies the fixers first.

- Fix findings in the code. Do not add `# noqa`, `# type: ignore`, `eslint-disable` or a new `per-file-ignores`/mypy override to get green; if a rule is wrong for a case, say so in the PR instead.
- The ratchet baselines (`per-file-ignores` below "Ratchet baseline" and the `[[tool.mypy.overrides]]` modules in `pyproject.toml`, `--max-warnings` in `web/package.json`) are existing debt: when you touch a listed file, fix its findings and delete its entry. Never add entries or raise the number.
- Format commits are listed in `.git-blame-ignore-revs` (`git config blame.ignoreRevsFile .git-blame-ignore-revs`; GitHub reads it).
- Python 3.12 is the floor (PEP 701 f-strings), line length 120.
- **Names follow `docs/NAMING.md`**: one convention (section A) and one ontology, one word per concept (section B). `scripts/check_vocab.py` rejects the retired terms in section B that have a rule number; `scripts/check_naming.py` checks verbs and accessors, test doubles and env vars. Use the canonical term; a line that must keep an old one (a frozen payload, a Gmail label) says why with `# vocab: allow Vn (reason)`. The vocabulary baseline (`scripts/vocab_baseline.json`) is a ratchet like the others: when you touch a listed file, fix its findings; never raise a count.

## Benchmarks: spend money last

`benchmarks/` measures OpenPoke with real LLM calls. Every paid call comes out of one OpenRouter balance that we do **not** top up, so follow the ladder below and stop at the first rung that answers the question.

| Step | Command | Cost | Use it for |
|---|---|---|---|
| 1. Offline | `./scripts/check.sh` (all tests in parallel, including an end-to-end stub benchmark; about 3 min). Before a paid run add `--full` (also runs the default-size stub profile; about 3 more min) | $0 | Any change to the harness, scenarios, detectors or reports. Always do this first. |
| 2. Plan | `python -m benchmarks.run plan` | $0 | Estimated calls, time and cost before a paid run; flags redundant scenarios. |
| 3. Haiku | `python -m benchmarks.run --profile cheap --jobs 4 --max-usd 2` | about $0.50 a full run | The default for every real run: checking a scorer fix, trying an OpenPoke change, regression checks. |
| 4. Sonnet | see "Sonnet runs" | about $8 to $12 for the whole slice | **Only** the final benchmark of the improved OpenPoke, compared with the baseline. Never for debugging or iteration. |

The simulated user is human-paced on paid runs by default (`--pace human`: reads, thinks and types like a person before each follow-up, so a paid run takes about 7 more minutes of wall time at `--jobs 4`, $0 extra; `python -m benchmarks.run plan` shows it). Use `--pace instant` only for quick debugging, and never compare an instant-paced run with a human-paced one. `--suite human` (opt-in; estimated at $0.15 to $0.30 on Haiku, not yet measured) runs the typing-while-it-works scenarios and two 23-turn sessions on the busy mailbox; `--mailbox busy` puts personality and workload on it too.

Do not create scheduled tasks, loops or CI jobs that run paid profiles. Paid runs happen only when someone asks for them in a conversation. Scheduled or automatic runs use `--profile stub` only. There is no standing exception: the hourly builder that had one ended on 7 Dec 2026 and its scheduled task is disabled.

### Sonnet runs (final stages only)

On `main`, OpenPoke itself defaults to Haiku, so `--profile prod` means "the Settings defaults" (Haiku, overridable with `OPENPOKE_*_MODEL`). Pass `--model anthropic/claude-sonnet-5.5` to benchmark Sonnet explicitly; it sets every role except email and history search, which stay on Haiku (`SEARCH_MODEL` in `server/config.py`, validated on Sonnet runs: same checks, about 25% cheaper). `--search-model` overrides that. The LLM judge is always Sonnet (`PROD_MODEL` in `server/config.py`), so judged scores stay comparable across runs.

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

`benchmarks/guard.py` (applied to both trees by the harness) caps every call at 4096 output tokens, waits out HTTP 402 `in_flight_budget_exhausted`, and stops a run once more than 10% of its calls fail (it ends `INCOMPLETE` instead of paying for a bad run). The cap matters because OpenPoke sends no `max_tokens`, so OpenRouter reserves Sonnet's full 128k-token output ($1.28) for every request in flight: about 17 concurrent requests exhaust a $22 balance, however little the calls really cost. A reply that hits the cap is counted as a failed call, so it cannot skew a run quietly.

### Checking and managing credits

```bash
python -m benchmarks.run credits                 # balance in USD (total bought minus used), free
curl -s -H "Authorization: Bearer $OPENROUTER_API_KEY" https://openrouter.ai/api/v1/key      # key limit, usage and workspace budget
```

- Paid runs require `--max-usd` (a hard cap per run: the run stops and is flagged `INCOMPLETE` instead of overspending) and refuse to start if the balance is below the cap. With `--jobs N` the cap is split evenly across shards.
- Check the balance before and after every paid run, and keep a reserve for the final Sonnet run of the improved OpenPoke (about $20). If `balance - cap` would dip below the reserve, stop and ask.
- Real spend per run is in `results.json` (`meta.spent_usd`, judge in `meta.judge_usd`) and per call in `traces.jsonl`. Jev decision calls are metered like chat calls (purpose `jev`, or `judge` when Jev is the sycophancy judge), so they count toward both and toward `--max-usd`.
- Two separate limits can block calls with HTTP 402/403: the **key** limit (OpenRouter, Settings, Keys; `limit_remaining` in `/key`) and the **workspace** monthly budget. A 402 "in-flight" message means the balance or key limit is nearly used up while requests are running; lower `--jobs` or fix the limit, do not retry blindly.
- Reference price list (per million tokens, prompt/completion): Haiku 5.5 $0.10/$0.50, Sonnet 5.5 $2/$10. A Sonnet run costs roughly 10 to 20 times a Haiku run, mostly because it makes several `wait` calls per turn.

## Baseline vs improvements

The baseline of the original OpenPoke (before the agent-directory, ranker, event queue and memory work) is frozen on the `reference/openpoke-baseline-2026-12-04` branch (pre-benchmark commit `bb05877` plus env-gated benchmark hooks): its report is `benchmarks/reports/openpoke-baseline-2026-12-04.html` with raw results in `benchmarks/reports/data/` (Haiku 5.5 and Sonnet 5.5). `main` has the improvements. The final benchmark of `main` uses the same suites and repeats as the baseline so the comparison is like for like; diff its `results.json` against the files in `benchmarks/reports/data/`.

The only benchmark hooks in `server/` are env-gated (`OPENROUTER_BASE_URL`, `OPENPOKE_*_MODEL`, `OPENPOKE_DATA_DIR`, `OPENPOKE_LLM_TRACE`); LLM metering is not a no-op: the app always records every call to `llm_trace.jsonl` and the request messages to `llm_prompts.jsonl` in the data dir (rotated at 20 MB and 50 MB), and the benchmark adds a spend cap. New on-disk state must use `data_dir()` from `server/config.py`, never a hard-coded path, or the benchmark would touch real data. If OpenPoke's turn plumbing changes (event queue, batching, execution agents), re-run `./scripts/check.sh` (free): it catches harness patches that no longer fit.
