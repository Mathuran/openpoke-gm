"""jev.py: availability, reply parsing, error fallback."""

from __future__ import annotations

import httpx
import pytest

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


def _mock_transport(monkeypatch, handler):
    real = httpx.AsyncClient

    def factory(*a, **kw):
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
