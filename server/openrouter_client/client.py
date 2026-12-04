from __future__ import annotations

import json
import os
import sys
from typing import Any, Dict, List, Optional

import httpx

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


def _build_messages(messages: List[Dict[str, str]], system: Optional[str]) -> List[Dict[str, str]]:
    if system:
        return [{"role": "system", "content": system}, *messages]
    return messages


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
    """

    payload: Dict[str, object] = {
        "model": model,
        "messages": _build_messages(messages, system),
        "stream": False,
    }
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
