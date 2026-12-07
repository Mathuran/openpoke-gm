from __future__ import annotations

import asyncio
import json
import os
import sys
from typing import Any

import httpx

from ..config import get_settings
from .metering import METER

OpenRouterBaseURL = "https://openrouter.ai/api/v1"


class OpenRouterError(RuntimeError):
    """Raised when the OpenRouter API returns an error response."""


def _headers(*, api_key: str | None = None) -> dict[str, str]:
    settings = get_settings()
    key = (api_key or settings.openrouter_api_key or "").strip()
    if not key:
        raise OpenRouterError("Missing OpenRouter API key")

    return {
        "Authorization": f"Bearer {key}",
        "Content-Type": "application/json",
        "Accept": "application/json",
    }


_EPHEMERAL = {"type": "ephemeral"}


def prompt_cache_enabled(model: str) -> bool:
    """Anthropic models need caching turned on per request; others cache implicitly.

    Off with ``OPENPOKE_PROMPT_CACHE=off``.
    """

    flag = os.getenv("OPENPOKE_PROMPT_CACHE", "on").strip().lower()
    return model.startswith("anthropic/") and flag not in {"0", "off", "false", "no"}


def _build_messages(
    messages: list[dict[str, Any]], system: str | None, cache: bool = False, system_tail: str | None = None
) -> list[dict[str, Any]]:
    if not system:
        return messages
    if cache:
        # Explicit breakpoint after the system prompt (fixed prompt + core
        # memory): the most stable prefix, reused across turns. ``system_tail`` follows it
        # uncached by this breakpoint: what differs between callers of the same prompt.
        content: Any = [{"type": "text", "text": system, "cache_control": dict(_EPHEMERAL)}]
        if system_tail:
            content.append({"type": "text", "text": system_tail})
    else:
        content = system + (system_tail or "")
    return [{"role": "system", "content": content}, *messages]


def _handle_response_error(exc: httpx.HTTPStatusError) -> None:
    response = exc.response
    detail: str
    try:
        payload = response.json()
        detail = payload.get("error") or payload.get("message") or json.dumps(payload)
    except Exception:
        detail = response.text
    raise OpenRouterError(f"OpenRouter request failed ({response.status_code}): {detail}") from exc


# A failed call is retried a couple of times: one 429 or 502 would otherwise be final (a lost important-email alert,
# an agent run reported as failed after it had already sent mail). Only failures that cannot have produced a billed
# generation are retried: refused or unreachable (connect errors, pool timeouts) and these statuses. A read timeout is
# never retried, because the generation may still complete and be billed.
_RETRY_STATUSES = frozenset({408, 425, 429, 500, 502, 503, 504, 529})
_RETRYABLE_ERRORS = (httpx.ConnectError, httpx.ConnectTimeout, httpx.PoolTimeout)
_RETRY_DELAYS = (0.5, 1.5)  # seconds before the 2nd and the 3rd attempt
_RETRY_AFTER_CAP = 5.0  # seconds; a longer Retry-After is not waited out


def _retry_delay(attempt: int, response: httpx.Response | None) -> float:
    delay = _RETRY_DELAYS[attempt]
    retry_after = response.headers.get("retry-after") if response is not None else None
    if retry_after:
        try:
            delay = max(delay, min(float(retry_after), _RETRY_AFTER_CAP))
        except ValueError:
            pass  # an HTTP-date Retry-After: keep the backoff delay
    return delay


async def _post_chat_completion(url: str, payload: dict[str, object], api_key: str | None) -> dict[str, Any]:
    headers = _headers(api_key=api_key)  # a missing key fails at once and is never retried
    async with httpx.AsyncClient() as client:
        for attempt in range(len(_RETRY_DELAYS) + 1):
            is_last = attempt == len(_RETRY_DELAYS)
            try:
                response = await client.post(url, headers=headers, json=payload, timeout=60.0)
            except _RETRYABLE_ERRORS as exc:
                if is_last:
                    raise OpenRouterError(f"OpenRouter request failed: {exc}") from exc
                await asyncio.sleep(_retry_delay(attempt, None))
                continue
            except httpx.HTTPError as exc:
                raise OpenRouterError(f"OpenRouter request failed: {exc}") from exc
            if response.status_code in _RETRY_STATUSES and not is_last:
                await asyncio.sleep(_retry_delay(attempt, response))
                continue
            try:
                response.raise_for_status()
            except httpx.HTTPStatusError as exc:
                _handle_response_error(exc)
            return response.json()

    raise OpenRouterError("OpenRouter request failed: unknown error")


async def request_chat_completion(
    *,
    model: str,
    messages: list[dict[str, str]],
    system: str | None = None,
    system_tail: str | None = None,
    api_key: str | None = None,
    tools: list[dict[str, Any]] | None = None,
    base_url: str | None = None,
) -> dict[str, Any]:
    """Request a chat completion and return the raw JSON payload.

    The base URL can be redirected with OPENROUTER_BASE_URL (the benchmarks point it at a stub).

    Prompt caching (Anthropic via OpenRouter): one explicit breakpoint after the
    system prompt, plus top-level automatic caching, which puts a breakpoint on
    the last block and moves it forward as the ReAct loop appends tool results.
    Each loop iteration then re-reads the previous one's prefix at about 10% of
    the input price instead of paying for it again. Callers keep prompts ordered
    stable -> volatile (system, core memory, history, working set, new events).

    ``system_tail`` is appended to ``system`` as a second block after the breakpoint. Agents that share one prompt but
    differ in a few lines (the execution agents: name, card, history) put the shared part in ``system`` and the rest
    here, so one agent's cached tools and prompt serve the next agent's first call. ``system + system_tail`` is the
    text the model reads.
    """

    cache = prompt_cache_enabled(model)
    payload: dict[str, object] = {
        "model": model,
        "messages": _build_messages(messages, system, cache=cache, system_tail=system_tail),
        "stream": False,
    }
    if cache:
        payload["cache_control"] = dict(_EPHEMERAL)
    if tools:
        payload["tools"] = tools
    if METER.enabled:
        payload["usage"] = {"include": True}  # ask OpenRouter to report the cost of the call

    resolved_base = base_url or os.getenv("OPENROUTER_BASE_URL") or OpenRouterBaseURL
    url = f"{resolved_base.rstrip('/')}/chat/completions"

    record = METER.begin(model, payload, sys._getframe(1).f_globals.get("__name__", ""))
    try:
        data = await _post_chat_completion(url, payload, api_key)
    except BaseException as exc:
        METER.end(record, error=repr(exc))
        raise
    METER.end(record, data)
    return data


__all__ = ["OpenRouterBaseURL", "OpenRouterError", "request_chat_completion"]
