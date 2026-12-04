"""Jev typed decisions via OpenRouter's Decisions API.

POST https://openrouter.ai/api/alpha/decisions
body:  {"model": "typesafe/jev-1.14", "state": str,
        "questions": {name: {"type": "noul"|"choice"|"score", "instructions": str, "criteria": {...}}}}
reply: {"answers": {name: {...}}}

The live reply shape was not verified in the directory session (no key reachable
from the worktree), so the parsers below accept the documented fields and a few
likely variants: a probability map under ``probabilities``, a boolean or
probability under ``noul``, and a ``choice`` label. Any error, timeout or
unparseable reply returns ``None`` and callers fall back.
"""

from __future__ import annotations

import os
import time
from typing import Any, Dict, Optional

import httpx

from ...logging_config import logger

DECISIONS_URL = "https://openrouter.ai/api/alpha/decisions"
MODEL = "typesafe/jev-1.14"
TIMEOUT_SECONDS = 1.5

# Simple counters for the benchmark (latency / error rate).
stats: Dict[str, float] = {"calls": 0, "errors": 0, "total_latency": 0.0}


def _api_key() -> Optional[str]:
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


async def _ask(state: str, question: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    if not available():
        return None
    body = {"model": MODEL, "state": state, "questions": {"q": question}}
    start = time.perf_counter()
    stats["calls"] += 1
    try:
        async with httpx.AsyncClient(timeout=TIMEOUT_SECONDS) as client:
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
        return answer
    except Exception as exc:
        stats["errors"] += 1
        logger.warning(f"jev call failed: {type(exc).__name__}")
        return None
    finally:
        stats["total_latency"] += time.perf_counter() - start


def parse_choice(answer: Dict[str, Any], options: Dict[str, str]) -> Optional[Dict[str, float]]:
    probs = answer.get("probabilities")
    if isinstance(probs, dict):
        out = {k: float(v) for k, v in probs.items() if k in options and isinstance(v, (int, float))}
        if out:
            return out
    choice = answer.get("choice")
    if isinstance(choice, str) and choice in options:
        return {choice: 1.0}
    return None


def parse_yes_no(answer: Dict[str, Any]) -> Optional[float]:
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


async def choose(state: str, instructions: str, options: Dict[str, str]) -> Optional[Dict[str, float]]:
    """One choice question. Returns {option: probability} or None."""
    if not options:
        return None
    answer = await _ask(state, {"type": "choice", "instructions": instructions, "criteria": options})
    return parse_choice(answer, options) if answer else None


async def yes_no(state: str, instructions: str, yes_when: str, no_when: str) -> Optional[float]:
    """One noul question. Returns P(yes) or None."""
    answer = await _ask(
        state,
        {"type": "noul", "instructions": instructions, "criteria": {"true": yes_when, "false": no_when}},
    )
    return parse_yes_no(answer) if answer else None
