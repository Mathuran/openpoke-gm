from __future__ import annotations

import json
import os
import sys
from typing import Any, Dict, List, Optional

import httpx

from ..agent_mode import is_legacy
from ..config import get_settings
from .metering import METER

OpenRouterBaseURL = "https://openrouter.ai/api/v1"


class OpenRouterError(RuntimeError):
    """Raised when the OpenRouter API returns an error response."""


def _headers(*, api_key: Optional[str] = None) -> Dict[str, str]:
    settings = get_settings()
    key = (api_key or settings.openrouter_api_key or "").strip()
    if not key:
        raise OpenRouterError("Missing OpenRouter API key")

    headers = {
        "Authorization": f"Bearer {key}",
        "Content-Type": "application/json",
        "Accept": "application/json",
    }

    return headers


_EPHEMERAL = {"type": "ephemeral"}


def prompt_cache_enabled(model: str) -> bool:
    """Anthropic models need caching turned on per request; others cache implicitly.

    Off with ``OPENPOKE_PROMPT_CACHE=off``, and always off in legacy agent mode
    (the original setup did not cache, so cost comparisons stay like for like).
    """

    flag = os.getenv("OPENPOKE_PROMPT_CACHE", "on").strip().lower()
    return model.startswith("anthropic/") and flag not in {"0", "off", "false", "no"} and not is_legacy()


def _build_messages(
    messages: List[Dict[str, Any]], system: Optional[str], cache: bool = False
) -> List[Dict[str, Any]]:
    if not system:
        return messages
    if cache:
        # Explicit breakpoint after the system prompt (fixed prompt + core
        # memory): the most stable prefix, reused across turns.
        content: Any = [{"type": "text", "text": system, "cache_control": dict(_EPHEMERAL)}]
    else:
        content = system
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


async def _post_chat_completion(url: str, payload: Dict[str, object], api_key: Optional[str]) -> Dict[str, Any]:
    async with httpx.AsyncClient() as client:
        try:
            response = await client.post(
                url,
                headers=_headers(api_key=api_key),
                json=payload,
                timeout=60.0,  # Set reasonable timeout instead of None
            )
            try:
                response.raise_for_status()
            except httpx.HTTPStatusError as exc:
                _handle_response_error(exc)
            return response.json()
        except httpx.HTTPStatusError as exc:  # pragma: no cover - handled above
            _handle_response_error(exc)
        except httpx.HTTPError as exc:
            raise OpenRouterError(f"OpenRouter request failed: {exc}") from exc

    raise OpenRouterError("OpenRouter request failed: unknown error")


async def request_chat_completion(
    *,
    model: str,
    messages: List[Dict[str, str]],
    system: Optional[str] = None,
    api_key: Optional[str] = None,
    tools: Optional[List[Dict[str, Any]]] = None,
    base_url: Optional[str] = None,
) -> Dict[str, Any]:
    """Request a chat completion and return the raw JSON payload.

    The base URL can be redirected with OPENROUTER_BASE_URL (the benchmarks point it at a stub).

    Prompt caching (Anthropic via OpenRouter): one explicit breakpoint after the
    system prompt, plus top-level automatic caching, which puts a breakpoint on
    the last block and moves it forward as the ReAct loop appends tool results.
    Each loop iteration then re-reads the previous one's prefix at about 10% of
    the input price instead of paying for it again. Callers keep prompts ordered
    stable -> volatile (system, core memory, history, working set, new events).
    """

    cache = prompt_cache_enabled(model)
    payload: Dict[str, object] = {
        "model": model,
        "messages": _build_messages(messages, system, cache=cache),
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


__all__ = ["OpenRouterError", "request_chat_completion", "OpenRouterBaseURL"]
