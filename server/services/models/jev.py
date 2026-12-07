"""Jev typed decisions via OpenRouter's Decisions API.

POST https://openrouter.ai/api/alpha/decisions
body:  {"model": "typesafe/jev-1.14", "state": str,
        "questions": {name: {"type": "noul"|"choice"|"score", "instructions": str, "criteria": {...}}}}
reply: {"answers": {name: {...}}, "usage": {"cost": float, ...}}

The parsers accept a probability map under ``probabilities``, a boolean or
probability under ``noul``, and a ``choice`` label. Both question types have been
run live (``ranker-offline-2026-12-04.md`` and ``sycophancy-haiku-2026-12-04.md``
in ``benchmarks/reports/``). Any error, timeout or unparseable reply returns
``None`` and callers fall back.

Every call goes through the shared meter (``openrouter_client.metering.METER``) like a chat completion does: it is
refused past the benchmark's spend cap (``BudgetExceededError`` is not swallowed here), its cost comes from the reply's
``usage.cost``, and it appears in the trace under purpose ``jev``. Callers that use Jev as a benchmark judge pass
``purpose="judge"`` so the spend is counted as judge spend.
"""

from __future__ import annotations

import json
import os
import time
from typing import Any

import httpx

from ...logging_config import logger
from ...openrouter_client.metering import METER

DECISIONS_URL = "https://openrouter.ai/api/alpha/decisions"
MODEL = "typesafe/jev-1.14"
TIMEOUT_SECONDS = 1.5

# Simple counters for the benchmark (latency / error rate).
stats: dict[str, float] = {"calls": 0, "errors": 0, "total_latency": 0.0}


def _api_key() -> str | None:
    try:
        from ...config import get_settings

        key = get_settings().openrouter_api_key
    except Exception:
        key = None
    return key or os.getenv("OPENROUTER_API_KEY")


def available() -> bool:
    """Key set and not switched off with OPENPOKE_JEV=off."""
    if os.getenv("OPENPOKE_JEV", "").strip().lower() == "off":
        return False
    return bool(_api_key())


def _as_chat_response(data: dict[str, Any] | None, answer: dict[str, Any] | None) -> dict[str, Any] | None:
    """The reply in the shape the meter reads: ``usage`` for the cost, the decision as the reply text."""

    if data is None:
        return None
    response: dict[str, Any] = {"usage": data.get("usage") or {}}
    if answer is not None:
        response["choices"] = [{"message": {"content": json.dumps(answer, default=str)}}]
    return response


async def _ask(
    state: str, question: dict[str, Any], *, purpose: str = "jev", timeout_seconds: float | None = None
) -> dict[str, Any] | None:
    if not available():
        return None
    body = {"model": MODEL, "state": state, "questions": {"q": question}}
    # Past the spend cap this raises BudgetExceededError and nothing is sent.
    record = METER.begin(MODEL, {"messages": [{"role": "user", "content": state}]}, __name__, purpose=purpose)
    start = time.perf_counter()
    stats["calls"] += 1
    data: dict[str, Any] | None = None
    try:
        async with httpx.AsyncClient(timeout=TIMEOUT_SECONDS if timeout_seconds is None else timeout_seconds) as client:
            resp = await client.post(
                DECISIONS_URL,
                json=body,
                headers={"Authorization": f"Bearer {_api_key()}"},
            )
        resp.raise_for_status()
        data = resp.json()
        answer = (data.get("answers") or {}).get("q")
        if not isinstance(answer, dict):
            raise ValueError("no answer in reply")
    except BaseException as exc:
        # A reply that arrived but could not be used was still billed, so its cost is recorded with the error.
        METER.end(record, _as_chat_response(data, None), error=repr(exc))
        if not isinstance(exc, Exception):
            raise  # cancelled (a caller's wait_for timed out) or interrupted: never swallowed
        stats["errors"] += 1
        logger.warning(f"jev call failed: {type(exc).__name__}")
        return None
    finally:
        stats["total_latency"] += time.perf_counter() - start
    METER.end(record, _as_chat_response(data, answer))
    return answer


def parse_choice(answer: dict[str, Any], options: dict[str, str]) -> dict[str, float] | None:
    probs = answer.get("probabilities")
    if isinstance(probs, dict):
        out = {k: float(v) for k, v in probs.items() if k in options and isinstance(v, (int, float))}
        if out:
            return out
    choice = answer.get("choice")
    if isinstance(choice, str) and choice in options:
        return {choice: 1.0}
    return None


def parse_yes_no(answer: dict[str, Any]) -> float | None:
    probs = answer.get("probabilities")
    if isinstance(probs, dict):
        for key in ("true", True, "yes"):
            if key in probs and isinstance(probs[key], (int, float)):
                return float(probs[key])
    value = answer.get("noul", answer.get("value"))
    if isinstance(value, bool):
        return 1.0 if value else 0.0
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, str) and value.lower() in ("true", "false"):
        return 1.0 if value.lower() == "true" else 0.0
    return None  # "unknown"/null or unrecognised


async def choose(
    state: str,
    instructions: str,
    options: dict[str, str],
    *,
    purpose: str = "jev",
    timeout_seconds: float | None = None,
) -> dict[str, float] | None:
    """One choice question. Returns {option: probability} or None."""
    if not options:
        return None
    answer = await _ask(
        state,
        {"type": "choice", "instructions": instructions, "criteria": options},
        purpose=purpose,
        timeout_seconds=timeout_seconds,
    )
    return parse_choice(answer, options) if answer else None


async def yes_no(
    state: str,
    instructions: str,
    yes_when: str,
    no_when: str,
    *,
    purpose: str = "jev",
    timeout_seconds: float | None = None,
) -> float | None:
    """One noul question. Returns P(yes) or None."""
    answer = await _ask(
        state,
        {"type": "noul", "instructions": instructions, "criteria": {"true": yes_when, "false": no_when}},
        purpose=purpose,
        timeout_seconds=timeout_seconds,
    )
    return parse_yes_no(answer) if answer else None
