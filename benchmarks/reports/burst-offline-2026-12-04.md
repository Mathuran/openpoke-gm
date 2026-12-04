Old = the original code (baseline branch); new = the inbox with its default adaptive settle (0.3 s quiet gap, 1.5 s cap). Execution agents and the model are stubbed; a talker turn is 2 LLM calls (a lower bound).

| 10 results arriving every... | Old: turns / LLM calls / messages | New: turns / LLM calls / messages |
|---|---|---|
| 100 ms (separate batches) | 10 / 20 / 10 | 1 / 2 / 1 |
| 250 ms (separate batches) | 10 / 20 / 10 | 2 / 4 / 2 |
| 400 ms (separate batches) | 10 / 20 / 10 | 4 / 8 / 4 |
| 100 ms, 10 agents in one batch (same talker turn) | 1 / 2 / 1 | 1 / 2 / 1 |

| Latency added by the settle window | Seconds |
|---|---|
| One lone result: result to reply | +0.31 |
| 10-agent burst at 100 ms: last result to the (single) reply | +0.31 |
| 10-agent burst at 100 ms: first result to the first reply | +1.21 |

| Scenario | Events | Talker turns | LLM calls from heartbeat |
|---|---|---|---|
| Idle hour (12 ticks) | 0 | 0 | 0 |
