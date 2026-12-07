"""A failed LLM call is retried only when it cannot have produced a billed generation (review S5-01)."""

from __future__ import annotations

from collections.abc import Callable
from types import SimpleNamespace

import httpx
import pytest

from server.openrouter_client import client as oc

REAL_ASYNC_CLIENT = httpx.AsyncClient
OK = {"choices": [{"message": {"content": "ok"}}]}

Handler = Callable[[httpx.Request], httpx.Response]
Install = Callable[[Handler], list[httpx.Request]]


@pytest.fixture
def wire(monkeypatch: pytest.MonkeyPatch) -> Install:
    """Answer every request with ``handler``; returns the list of requests seen. Back-off waits are zero."""

    monkeypatch.setattr(oc, "_RETRY_DELAYS", (0.0, 0.0))

    def install(handler: Handler) -> list[httpx.Request]:
        seen: list[httpx.Request] = []

        def recording(request: httpx.Request) -> httpx.Response:
            seen.append(request)
            return handler(request)

        transport = httpx.MockTransport(recording)
        monkeypatch.setattr(oc.httpx, "AsyncClient", lambda: REAL_ASYNC_CLIENT(transport=transport))
        return seen

    return install


async def _call() -> dict[str, object]:
    return await oc._post_chat_completion("https://llm.test/chat/completions", {"model": "m"}, "key")


async def test_a_rate_limit_is_retried_and_the_second_answer_is_used(wire: Install) -> None:
    answers = iter([httpx.Response(429, json={"error": "slow down"}), httpx.Response(200, json=OK)])
    seen = wire(lambda request: next(answers))

    assert await _call() == OK
    assert len(seen) == 2


@pytest.mark.parametrize("status", [408, 425, 500, 502, 503, 504, 529])
async def test_transient_statuses_are_retried_up_to_three_attempts_then_reported(wire: Install, status: int) -> None:
    seen = wire(lambda request: httpx.Response(status, json={"error": "down"}))

    with pytest.raises(oc.OpenRouterError, match=str(status)):
        await _call()
    assert len(seen) == 3


@pytest.mark.parametrize("status", [400, 401, 402, 403, 404])
async def test_client_errors_are_not_retried(wire: Install, status: int) -> None:
    seen = wire(lambda request: httpx.Response(status, json={"error": "no"}))

    with pytest.raises(oc.OpenRouterError, match=str(status)):
        await _call()
    assert len(seen) == 1  # a 402 (no credit) must not hammer the API


async def test_a_read_timeout_is_never_retried(wire: Install) -> None:
    """The generation may still complete and be billed, so a second request could pay twice."""

    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("no answer in time", request=request)

    seen = wire(handler)

    with pytest.raises(oc.OpenRouterError, match="no answer in time"):
        await _call()
    assert len(seen) == 1


async def test_a_refused_connection_is_retried(wire: Install) -> None:
    attempts: list[int] = []

    def handler(request: httpx.Request) -> httpx.Response:
        attempts.append(1)
        if len(attempts) == 1:
            raise httpx.ConnectError("refused", request=request)
        return httpx.Response(200, json=OK)

    wire(handler)

    assert await _call() == OK
    assert len(attempts) == 2


async def test_a_connection_that_never_works_gives_up_with_an_openrouter_error(wire: Install) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused", request=request)

    seen = wire(handler)

    with pytest.raises(oc.OpenRouterError, match="refused"):
        await _call()
    assert len(seen) == 3


async def test_a_missing_key_fails_before_any_request(wire: Install, monkeypatch: pytest.MonkeyPatch) -> None:
    seen = wire(lambda request: httpx.Response(200, json=OK))
    monkeypatch.setattr(oc, "get_settings", lambda: SimpleNamespace(openrouter_api_key=""))

    with pytest.raises(oc.OpenRouterError, match="Missing OpenRouter API key"):
        await oc._post_chat_completion("https://llm.test/chat/completions", {}, None)
    assert seen == []


def test_retry_after_lengthens_the_wait_but_is_capped() -> None:
    def response(value: str | None) -> httpx.Response:
        return httpx.Response(429, headers={"retry-after": value} if value is not None else {})

    assert oc._retry_delay(0, None) == oc._RETRY_DELAYS[0]
    assert oc._retry_delay(0, response(None)) == oc._RETRY_DELAYS[0]
    assert oc._retry_delay(0, response("2")) == 2.0
    assert oc._retry_delay(1, response("0")) == oc._RETRY_DELAYS[1]  # never shorter than the back-off
    assert oc._retry_delay(0, response("3600")) == oc._RETRY_AFTER_CAP  # a long wait is not served in-process
    assert oc._retry_delay(0, response("Wed, 21 Oct 2026 07:28:00 GMT")) == oc._RETRY_DELAYS[0]
