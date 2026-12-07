"""Burst script: N execution agents finish close together. Count interaction agent turns and LLM calls, before vs after.

Thin wrapper: the work lives in benchmarks/burst_bench.py and benchmarks/burst_driver.py (before = the original
code from the baseline branch, after = the conversation event queue). No LLM, no network, $0.

    .venv/bin/python scripts/event_queue_burst.py            # tables for 10 agents
"""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from benchmarks import burst_bench

if __name__ == "__main__":
    print(burst_bench.table(asyncio.run(burst_bench.main())))
