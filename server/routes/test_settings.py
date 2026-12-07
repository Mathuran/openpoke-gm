"""GET/PUT /api/v1/settings, and that the mock Gmail routes are mounted whatever the backend."""

from __future__ import annotations

import asyncio

import httpx
import pytest

from server.app import app
from server.services import runtime_settings as rs
from server.services.gmail import client
from server.services.gmail import important_email_watcher as iw
from server.services.mock_gmail import MockComposio, MockGmail, set_mock_gmail

SETTINGS_URL = "/api/v1/settings"
CONSENT_URL = "/api/v1/mock-gmail/oauth/consent"


class FakeComposioClient:
    def __init__(self, api_key=None):
        self.api_key = api_key


@pytest.fixture
def isolated(tmp_path, monkeypatch):
    monkeypatch.setenv("OPENPOKE_DATA_DIR", str(tmp_path))
    monkeypatch.delenv("OPENPOKE_GMAIL_BACKEND", raising=False)
    monkeypatch.setattr(client, "_gmail_import_client", lambda: FakeComposioClient)
    monkeypatch.setattr(client, "_CLIENT", None)
    monkeypatch.setattr(client, "_ACTIVE_USER_IDS", {})
    monkeypatch.setattr(iw, "_DEFAULT_SEEN_PATH", tmp_path / "gmail_seen.json")
    monkeypatch.setattr(iw, "_MOCK_SEEN_PATH", tmp_path / "gmail_seen.mock.json")
    watcher = iw.ImportantEmailWatcher()
    monkeypatch.setattr(iw, "_watcher_instance", watcher)
    mock = MockGmail(strict=True, auto_connect=True)
    set_mock_gmail(mock)
    yield mock
    set_mock_gmail(None)


@pytest.fixture
async def http(isolated):
    # ASGITransport does not run startup events, so no background services start.
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as session:
        yield session


async def test_get_returns_defaults(http):
    body = (await http.get(SETTINGS_URL)).json()
    assert body["ok"] is True
    assert (body["gmail_backend"], body["watcher_poll_seconds"]) == ("composio", 60.0)
    assert body["gmail_backends"] == ["composio", "mock"]
    assert body["min_watcher_poll_seconds"] == 5.0


async def test_get_reflects_env_when_nothing_is_stored(http, monkeypatch):
    monkeypatch.setenv("OPENPOKE_GMAIL_BACKEND", "mock")
    assert (await http.get(SETTINGS_URL)).json()["gmail_backend"] == "mock"


async def test_put_is_partial_and_persisted(http, tmp_path):
    first = await http.put(SETTINGS_URL, json={"watcher_poll_seconds": 30})
    assert first.status_code == 200
    assert (first.json()["gmail_backend"], first.json()["watcher_poll_seconds"]) == ("composio", 30.0)

    second = await http.put(SETTINGS_URL, json={"gmail_backend": "mock"})
    assert (second.json()["gmail_backend"], second.json()["watcher_poll_seconds"]) == ("mock", 30.0)
    assert (await http.get(SETTINGS_URL)).json()["gmail_backend"] == "mock"
    assert rs.get_runtime_settings() == rs.RuntimeSettings("mock", 30.0)
    assert (tmp_path / "settings.json").is_file()


async def test_empty_put_changes_nothing(http):
    response = await http.put(SETTINGS_URL, json={})
    assert response.status_code == 200 and response.json()["gmail_backend"] == "composio"


@pytest.mark.parametrize(
    "body",
    [
        {"watcher_poll_seconds": 4},
        {"watcher_poll_seconds": 0},
        {"watcher_poll_seconds": "fast"},
        {"watcher_poll_seconds": 10**9},
        {"gmail_backend": "outlook"},
        {"gmail_backend": 1},
        {"surprise": True},
    ],
)
async def test_invalid_put_is_422_and_applies_nothing(http, body):
    response = await http.put(
        SETTINGS_URL, json={"gmail_backend": "mock", **body} if "gmail_backend" not in body else body
    )
    assert response.status_code == 422
    assert response.json()["ok"] is False
    assert not rs.settings_path().exists()  # a rejected request does not half-apply (the valid backend is not stored)


async def test_put_backend_switches_the_live_client(http):
    await http.put(SETTINGS_URL, json={"gmail_backend": "mock"})
    assert isinstance(client._get_composio_client(), MockComposio)
    assert client.get_active_gmail_user_id() == client.MOCK_DEFAULT_USER_ID
    await http.put(SETTINGS_URL, json={"gmail_backend": "composio"})
    assert isinstance(client._get_composio_client(), FakeComposioClient)


async def test_put_same_backend_keeps_the_client(http):
    await http.put(SETTINGS_URL, json={"gmail_backend": "mock"})
    before = client._get_composio_client()
    await http.put(SETTINGS_URL, json={"gmail_backend": "mock", "watcher_poll_seconds": 20})
    assert client._get_composio_client() is before


async def test_put_mock_real_mock_restores_connections(http):
    await http.put(SETTINGS_URL, json={"gmail_backend": "mock"})
    client._set_active_gmail_user_id("mock-alice")
    await http.put(SETTINGS_URL, json={"gmail_backend": "composio"})
    client._set_active_gmail_user_id("web-real")
    await http.put(SETTINGS_URL, json={"gmail_backend": "mock"})
    assert client.get_active_gmail_user_id() == "mock-alice"
    await http.put(SETTINGS_URL, json={"gmail_backend": "composio"})
    assert client.get_active_gmail_user_id() == "web-real"


async def test_put_new_rate_wakes_the_sleeping_watcher(http, monkeypatch):
    """The route sets the watcher's wake event (the sleep itself is covered in test_important_email_watcher)."""

    watcher = iw.get_important_email_watcher()
    polls = []

    async def poll_once():
        polls.append(1)

    monkeypatch.setattr(watcher, "_poll_once", poll_once)
    assert (await http.put(SETTINGS_URL, json={"watcher_poll_seconds": 3600})).status_code == 200
    await watcher.start()
    try:
        for _ in range(200):
            if polls:
                break
            await asyncio.sleep(0.005)
        assert len(polls) == 1
        await asyncio.sleep(0.05)  # now asleep; give it time to be waiting on the event
        assert not watcher._wake.is_set()

        woken = []
        original = watcher._wake.set
        monkeypatch.setattr(watcher._wake, "set", lambda: (woken.append(1), original())[1], raising=False)
        assert (await http.put(SETTINGS_URL, json={"watcher_poll_seconds": 3600})).status_code == 200
        assert woken == []  # same rate: nothing to wake for
        assert (await http.put(SETTINGS_URL, json={"watcher_poll_seconds": 3000})).status_code == 200
        assert woken == [1]
        assert rs.get_watcher_poll_seconds() == 3000.0
        await asyncio.sleep(0.05)
        assert len(polls) == 1  # a longer wait than elapsed: re-slept rather than polled
    finally:
        await watcher.stop()


# -- the mock Gmail router is always mounted ------------------------------------------------------------


def test_mock_routes_are_registered_without_the_mock_backend(isolated):
    assert rs.get_gmail_backend() == "composio"
    app.openapi_schema = None  # rebuild from the current routes, not a cached schema
    assert CONSENT_URL in app.openapi()["paths"]


async def test_mock_consent_with_composio_backend_does_not_break(http, isolated):
    assert rs.get_gmail_backend() == "composio"
    unknown = await http.get(CONSENT_URL, params={"connection_id": "nope"})
    assert unknown.status_code == 404 and "Unknown connection" in unknown.text

    pending = isolated.link("web-9", "ac")
    activated = await http.get(CONSENT_URL, params={"connection_id": pending.id})
    assert activated.status_code == 200 and isolated.user in activated.text
    # and the live (composio) side is untouched by it
    assert isinstance(client._get_composio_client(), FakeComposioClient)


async def test_mock_consent_after_switching_to_mock_and_back(http, isolated):
    for backend in ("mock", "composio", "mock"):
        await http.put(SETTINGS_URL, json={"gmail_backend": backend})
        pending = isolated.link("web-1", "ac")
        assert (await http.get(CONSENT_URL, params={"connection_id": pending.id})).status_code == 200


@pytest.mark.parametrize("raw", ['{"watcher_poll_seconds": 1e309}', '{"watcher_poll_seconds": NaN}'])
async def test_non_finite_number_is_422_not_500(http, raw):
    # The validation handler used to put the raw input (inf) into the JSON response and fail itself.
    response = await http.put(SETTINGS_URL, content=raw, headers={"Content-Type": "application/json"})
    assert response.status_code == 422
    assert response.json()["detail"][0]["loc"] == ["body", "watcher_poll_seconds"]


async def test_custom_validator_error_is_422_not_500(http):
    # A field_validator's ValueError sits in the error ctx; it is not JSON-serializable.
    response = await http.post("/api/v1/mock-gmail/compose", json={"from": "not-an-email", "subject": "x", "body": "y"})
    assert response.status_code == 422
    assert "not an email address" in response.json()["detail"][0]["msg"]
