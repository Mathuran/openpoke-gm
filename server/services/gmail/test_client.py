"""Switching the Gmail backend while the process runs (Composio client stubbed)."""

from __future__ import annotations

import pytest

from server.services import runtime_settings as rs
from server.services.gmail import client
from server.services.gmail import important_email_watcher as iw
from server.services.mock_gmail import MockComposio, MockGmail, set_mock_gmail


class FakeComposioClient:
    """Stands in for the Composio SDK; counts how many were built."""

    built = 0

    def __init__(self, api_key=None):
        type(self).built += 1
        self.api_key = api_key


@pytest.fixture
def backends(tmp_path, monkeypatch):
    monkeypatch.setenv("OPENPOKE_DATA_DIR", str(tmp_path))
    monkeypatch.delenv("OPENPOKE_GMAIL_BACKEND", raising=False)
    FakeComposioClient.built = 0
    monkeypatch.setattr(client, "_gmail_import_client", lambda: FakeComposioClient)
    monkeypatch.setattr(client, "_CLIENT", None)
    monkeypatch.setattr(client, "_ACTIVE_USER_IDS", {})
    monkeypatch.setattr(iw, "_DEFAULT_SEEN_PATH", tmp_path / "gmail_seen.json")
    monkeypatch.setattr(iw, "_MOCK_SEEN_PATH", tmp_path / "gmail_seen.mock.json")
    monkeypatch.setattr(iw, "_watcher_instance", iw.ImportantEmailWatcher())
    mock = MockGmail(strict=True, auto_connect=True)  # in memory: never writes the real mock state file
    set_mock_gmail(mock)
    yield mock
    set_mock_gmail(None)


def test_mock_real_mock_restores_each_connection(backends):
    assert client.switch_gmail_backend("mock") == "mock"
    assert isinstance(client._get_composio_client(), MockComposio)
    assert client.get_active_gmail_user_id() == client.MOCK_DEFAULT_USER_ID  # auto-connect

    client._set_active_gmail_user_id("mock-alice")  # the user reconnected the mock as someone else

    assert client.switch_gmail_backend("composio") == "composio"
    assert client.get_active_gmail_user_id() is None  # the real side was never connected
    real_one = client._get_composio_client()
    assert isinstance(real_one, FakeComposioClient)
    client._set_active_gmail_user_id("web-real")

    client.switch_gmail_backend("mock")
    assert client.get_active_gmail_user_id() == "mock-alice"  # not reset to the default, not the real id
    assert isinstance(client._get_composio_client(), MockComposio)

    client.switch_gmail_backend("composio")
    assert client.get_active_gmail_user_id() == "web-real"
    assert client._get_composio_client() is not real_one  # the singleton is rebuilt on every switch
    assert FakeComposioClient.built == 2


def test_switch_persists_and_flips_gmail_is_mock(backends):
    from server.config import get_settings

    client.switch_gmail_backend("mock")
    assert get_settings().gmail_is_mock is True
    assert rs.get_gmail_backend() == "mock"
    client.switch_gmail_backend("composio")
    assert get_settings().gmail_is_mock is False
    assert rs.get_gmail_backend() == "composio"


def test_switching_to_mock_runs_prepare(backends, monkeypatch):
    calls = []
    original = client.prepare_gmail_backend
    monkeypatch.setattr(
        client, "prepare_gmail_backend", lambda *a, **k: (calls.append(rs.get_gmail_backend()), original(*a, **k))
    )
    client.switch_gmail_backend("mock")
    assert calls == ["mock"]  # runs after the new backend is stored, so it prepares the mock
    assert client._ACTIVE_USER_IDS == {"mock": client.MOCK_DEFAULT_USER_ID}


def test_mock_connection_survives_a_round_trip_through_real(backends):
    """The mock's mailbox is the same object, so mail delivered before the trip is still there after."""

    client.switch_gmail_backend("mock")
    backends.deliver(frm="a@ext.test", subject="kept", text="x")
    client.switch_gmail_backend("composio")
    client.switch_gmail_backend("mock")
    listed = client.execute_gmail_tool(
        "GMAIL_FETCH_EMAILS", client.get_active_gmail_user_id(), arguments={"query": "kept", "max_results": 5}
    )
    assert listed["successful"], listed
    assert "kept" in str(listed["data"])


def test_disconnect_only_clears_the_current_backend(backends):
    client.switch_gmail_backend("mock")
    client.switch_gmail_backend("composio")
    client._set_active_gmail_user_id("web-real")
    client._set_active_gmail_user_id(None)
    assert client.get_active_gmail_user_id() is None
    client.switch_gmail_backend("mock")
    assert client.get_active_gmail_user_id() == client.MOCK_DEFAULT_USER_ID


def test_unknown_backend_is_rejected_and_changes_nothing(backends):
    client.switch_gmail_backend("mock")
    built = client._get_composio_client()
    with pytest.raises(ValueError):
        client.switch_gmail_backend("outlook")
    assert rs.get_gmail_backend() == "mock"
    assert client._get_composio_client() is built


def test_watcher_follows_the_backends_seen_store(backends, tmp_path):
    watcher = iw.get_important_email_watcher()
    assert watcher._seen_store._path == tmp_path / "gmail_seen.json"
    client.switch_gmail_backend("mock")
    assert watcher._seen_store._path == tmp_path / "gmail_seen.mock.json"
    client.switch_gmail_backend("composio")
    assert watcher._seen_store._path == tmp_path / "gmail_seen.json"


def test_switch_resets_the_watchers_warmup(backends):
    watcher = iw.get_important_email_watcher()
    watcher._has_seeded_initial_snapshot = True
    client.switch_gmail_backend("mock")
    assert watcher._has_seeded_initial_snapshot is False  # the new mailbox is marked seen, not announced
