"""Avatar route: the stream's headers and how a resume id reaches it."""

from __future__ import annotations

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from server.routes import api_router
from server.routes import avatar as avatar_routes


@pytest.fixture
def seen(monkeypatch):
    calls = []

    async def fake_stream(bus, after, is_disconnected, mock=False, **_):
        calls.append({"after": after, "mock": mock})
        yield "id: 1\ndata: {}\n\n"

    monkeypatch.setattr(avatar_routes, "event_stream", fake_stream)
    return calls


@pytest.fixture
def client():
    app = FastAPI()
    app.include_router(api_router)
    return TestClient(app)


def test_the_stream_is_server_sent_events_that_proxies_must_not_buffer(client, seen):
    res = client.get("/api/v1/avatar/events")
    assert res.status_code == 200 and res.headers["content-type"].startswith("text/event-stream")
    assert "no-cache" in res.headers["cache-control"] and res.headers["x-accel-buffering"] == "no"
    assert res.text == "id: 1\ndata: {}\n\n" and seen == [{"after": None, "mock": False}]


def test_a_browser_reconnect_resumes_from_last_event_id_and_the_query_wins(client, seen):
    client.get("/api/v1/avatar/events", headers={"Last-Event-ID": "41"})
    client.get("/api/v1/avatar/events?after=7", headers={"Last-Event-ID": "41"})
    assert [c["after"] for c in seen] == ["41", "7"]


def test_the_mock_flag_comes_from_settings(client, seen, monkeypatch):
    class Settings:
        avatar_mock = True

    monkeypatch.setattr(avatar_routes, "get_settings", lambda: Settings())
    client.get("/api/v1/avatar/events")
    assert seen == [{"after": None, "mock": True}]
