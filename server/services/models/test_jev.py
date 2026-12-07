"""jev.py: availability, reply parsing, error fallback, and metering (every call counts toward spend and the cap)."""

from __future__ import annotations

import asyncio
from typing import Any

import httpx
import pytest

from server.openrouter_client import metering
from server.openrouter_client.metering import BudgetExceededError, Meter
from server.services.models import jev


def test_available_respects_off(monkeypatch):
    monkeypatch.setattr(jev, "_api_key", lambda: "k")
    monkeypatch.setenv("OPENPOKE_JEV", "off")
    assert not jev.available()
    monkeypatch.setenv("OPENPOKE_JEV", "on")
    assert jev.available()


def test_parse_choice_probabilities_and_label():
    opts = {"a": "x", "b": "y", "NEW": "z"}
    assert jev.parse_choice({"choice": "a", "probabilities": {"a": 0.7, "b": 0.2, "zz": 0.1}}, opts) == {
        "a": 0.7,
        "b": 0.2,
    }
    assert jev.parse_choice({"choice": "b"}, opts) == {"b": 1.0}
    assert jev.parse_choice({"choice": "nope"}, opts) is None


@pytest.mark.parametrize(
    ("answer", "expected"),
    [
        ({"noul": True}, 1.0),
        ({"noul": False}, 0.0),
        ({"noul": "true"}, 1.0),
        ({"noul": None}, None),
        ({"noul": True, "probabilities": {"true": 0.9, "false": 0.1}}, 0.9),
    ],
)
def test_parse_yes_no(answer, expected):
    assert jev.parse_yes_no(answer) == expected


def _mock_transport(monkeypatch, handler, seen=None):
    real = httpx.AsyncClient

    def factory(*a, **kw):
        if seen is not None:
            seen["timeout"] = kw.get("timeout")
        kw["transport"] = httpx.MockTransport(handler)
        return real(*a, **kw)

    monkeypatch.setattr(jev.httpx, "AsyncClient", factory)
    monkeypatch.setattr(jev, "_api_key", lambda: "k")
    monkeypatch.delenv("OPENPOKE_JEV", raising=False)


async def test_choose_sends_documented_body(monkeypatch):
    seen = {}

    def handler(request):
        import json

        seen["body"] = json.loads(request.content)
        seen["auth"] = request.headers["authorization"]
        return httpx.Response(200, json={"answers": {"q": {"choice": "a", "probabilities": {"a": 0.9, "NEW": 0.1}}}})

    _mock_transport(monkeypatch, handler)
    out = await jev.choose("state", "pick", {"a": "A", "NEW": "none"})
    assert out == {"a": 0.9, "NEW": 0.1}
    assert seen["body"]["model"] == "typesafe/jev-1.14"
    assert seen["body"]["questions"]["q"]["type"] == "choice"
    assert seen["auth"] == "Bearer k"


async def test_errors_return_none(monkeypatch):
    _mock_transport(monkeypatch, lambda r: httpx.Response(500))
    assert await jev.yes_no("s", "i", "y", "n") is None
    _mock_transport(monkeypatch, lambda r: httpx.Response(200, json={"weird": 1}))
    assert await jev.yes_no("s", "i", "y", "n") is None


async def test_unavailable_makes_no_call(monkeypatch):
    monkeypatch.setattr(jev, "_api_key", lambda: None)
    assert await jev.choose("s", "i", {"a": "b"}) is None


# --- metering (review B1-06): a Jev call is a paid call, so the meter and the spend cap must see it ---------------------


@pytest.fixture
def meter(monkeypatch):
    """A fresh meter with a $1 cap, in place of the process-wide one (``raising=False`` so a build without it still runs)."""
    fresh = Meter()
    fresh.enable(max_usd=1.0)
    monkeypatch.setattr(jev, "METER", fresh, raising=False)
    return fresh


def _reply(cost: float | None = 0.0002, answer: dict[str, Any] | None = None) -> dict[str, Any]:
    body: dict[str, Any] = {"answers": {"q": answer or {"noul": 0.9}}}
    if cost is not None:
        body["usage"] = {"cost": cost}
    return body


async def _yes_no(**kwargs: Any) -> float | None:
    return await jev.yes_no("state", "instructions", "yes", "no", **kwargs)


def test_jev_uses_the_process_wide_meter_the_benchmark_caps():
    assert jev.METER is metering.METER


async def test_a_call_is_metered_with_the_cost_openrouter_reports(monkeypatch, meter):
    _mock_transport(monkeypatch, lambda request: httpx.Response(200, json=_reply(0.0002)))

    assert await _yes_no() == 0.9

    [record] = meter.calls
    assert (record.purpose, record.model, record.error) == ("jev", jev.MODEL, None)
    assert record.cost_usd == pytest.approx(0.0002) and record.cost_source == "provider"
    assert meter.spent() == pytest.approx(0.0002)
    assert "0.9" in record.reply  # the decision shows in the trace and the QA feed
    assert meter.in_flight == 0


def _recorder(requests, cost):
    """A handler that keeps every request it receives and answers with a Jev reply costing `cost`."""

    def handler(request):
        requests.append(request)
        return httpx.Response(200, json=_reply(cost))

    return handler


async def test_spend_already_over_the_cap_refuses_the_call_before_any_request(monkeypatch, meter):
    requests: list[httpx.Request] = []
    _mock_transport(monkeypatch, _recorder(requests, 0.0002))
    meter.end(meter.begin("m", {"messages": []}, "server.agents.interaction_agent.runtime"), {"usage": {"cost": 1.5}})

    with pytest.raises(BudgetExceededError):
        await _yes_no()

    assert requests == []  # nothing was sent, so nothing more was spent


async def test_jev_spend_alone_can_reach_the_cap(monkeypatch, meter):
    requests: list[httpx.Request] = []
    _mock_transport(monkeypatch, _recorder(requests, 0.6))

    await _yes_no()  # spent 0.6, under the cap
    await _yes_no()  # allowed (0.6 <= 1.0); spent 1.2
    with pytest.raises(BudgetExceededError):
        await _yes_no()

    assert len(requests) == 2
    assert meter.spent() == pytest.approx(1.2)


async def test_a_failed_call_is_recorded_as_an_error_and_leaves_nothing_in_flight(monkeypatch, meter):
    _mock_transport(monkeypatch, lambda request: httpx.Response(500))

    assert await _yes_no() is None  # callers still get the documented fallback

    [record] = meter.calls
    assert record.error and record.cost_usd == 0.0
    assert meter.in_flight == 0


async def test_a_reply_with_no_answer_still_counts_its_cost(monkeypatch, meter):
    _mock_transport(monkeypatch, lambda request: httpx.Response(200, json={"weird": 1, "usage": {"cost": 0.0003}}))

    assert await _yes_no() is None

    [record] = meter.calls
    assert record.error and record.cost_usd == pytest.approx(0.0003)
    assert meter.spent() == pytest.approx(0.0003)


async def test_a_call_cut_off_by_the_callers_timeout_is_closed_out(monkeypatch, meter):
    async def slow(request: httpx.Request) -> httpx.Response:
        await asyncio.sleep(10)
        return httpx.Response(200, json=_reply())

    _mock_transport(monkeypatch, slow)

    # The ranker wraps every Jev call in wait_for; the cancellation must not leave the meter's in-flight count raised.
    with pytest.raises(asyncio.TimeoutError):
        await asyncio.wait_for(_yes_no(), timeout=0.05)

    [record] = meter.calls
    assert record.error
    assert meter.in_flight == 0


async def test_purpose_and_timeout_are_per_call_and_do_not_change_the_module_default(monkeypatch, meter):
    seen: dict[str, Any] = {}
    _mock_transport(monkeypatch, lambda request: httpx.Response(200, json=_reply(0.0001)), seen)

    await _yes_no()
    assert seen["timeout"] == jev.TIMEOUT_SECONDS
    assert meter.calls[-1].purpose == "jev"

    await _yes_no(purpose="judge", timeout_seconds=20.0)
    assert seen["timeout"] == 20.0
    assert meter.calls[-1].purpose == "judge"
    assert meter.spent(include_judge=False) == pytest.approx(
        0.0001
    )  # the judge's call is judge spend, not product spend
    assert jev.TIMEOUT_SECONDS == 1.5  # the product's ranking timeout is untouched
