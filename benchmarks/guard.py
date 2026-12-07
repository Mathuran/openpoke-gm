"""Keep paid runs cheap and honest: cap the output of every call, wait out provider 402s, stop when calls keep failing.

Applied by ``Bench`` to the tree under test (the same code on main and on the frozen baseline), around the one function
that posts to OpenRouter. OpenPoke sends no ``max_tokens``, so OpenRouter reserves the model's whole output allowance
for every call in flight; with Sonnet and a few dozen parallel calls that exhausts a small balance and answers
HTTP 402 ``in_flight_budget_exhausted``. A cap well above any real reply removes that, so more shards can run at once.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from typing import Any

from benchmarks import compat

OUTPUT_TOKEN_CAP = 4096  # the longest whole turn in the Sonnet runs (up to 15 calls) is about 5k tokens
IN_FLIGHT_WAITS = (2.0, 4.0, 8.0, 16.0)  # seconds before each retry of a 402 "in flight" refusal (never billed)
ABORT_AFTER_CALLS = 20  # judge the failure rate only once there is something to judge
ABORT_FAILURE_RATE = 0.10  # the report calls a run invalid above 2%; stop paying well before that is hopeless

_Post = Callable[[str, dict[str, object], str | None], Awaitable[dict[str, Any]]]


class CallGuard:
    def __init__(self) -> None:
        self.calls = 0
        self.failed = 0
        self.truncated = 0
        self.retries = 0  # 402 "in flight" refusals that were waited out
        self.waited_seconds = 0.0  # time those waits added to the calls' latency

    def summary(self) -> dict[str, float]:
        return {
            "calls": self.calls,
            "failed": self.failed,
            "retries": self.retries,
            "waited_seconds": round(self.waited_seconds, 1),
        }

    def abort_reason(self) -> str | None:
        if self.calls >= ABORT_AFTER_CALLS and self.failed / self.calls > ABORT_FAILURE_RATE:
            return f"{self.failed} of {self.calls} LLM calls failed, stopping before more money goes to a bad run"
        return None

    def wrap(self, post: _Post) -> _Post:
        stop = compat.load(
            "server.openrouter_client.metering:BudgetExceededError", "server.openrouter_client.metering:BudgetExceeded"
        )

        async def guarded(url: str, payload: dict[str, object], api_key: str | None) -> dict[str, Any]:
            reason = self.abort_reason()
            if reason:
                raise stop(reason)
            payload.setdefault("max_tokens", OUTPUT_TOKEN_CAP)
            self.calls += 1
            for wait in (*IN_FLIGHT_WAITS, None):
                try:
                    data = await post(url, payload, api_key)
                except RuntimeError as exc:
                    if wait is not None and "in_flight_budget_exhausted" in str(exc):
                        self.retries += 1
                        self.waited_seconds += wait
                        await asyncio.sleep(wait)
                        continue
                    self.failed += 1
                    raise
                if any(c.get("finish_reason") == "length" for c in data.get("choices") or []):
                    self.truncated += 1
                    self.failed += 1
                    raise RuntimeError(f"reply cut off by the {OUTPUT_TOKEN_CAP}-token output cap (guard)")
                return data
            raise AssertionError("unreachable")

        return guarded


def install() -> CallGuard:
    """Wrap the post function once per process; later calls return the same guard."""

    client = compat.load("server.openrouter_client.client")
    existing = getattr(client, "_call_guard", None)
    if existing is not None:
        return existing
    guard = CallGuard()
    client._post_chat_completion = guard.wrap(client._post_chat_completion)
    client._call_guard = guard
    return guard
