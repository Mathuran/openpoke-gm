"""The runtime settings store: precedence (stored > env > default), validation and persistence."""

from __future__ import annotations

import json
import threading

import pytest

from server.config import get_settings
from server.services import runtime_settings as rs


@pytest.fixture(autouse=True)
def data(tmp_path, monkeypatch):
    monkeypatch.setenv("OPENPOKE_DATA_DIR", str(tmp_path))
    monkeypatch.delenv("OPENPOKE_GMAIL_BACKEND", raising=False)
    return tmp_path


def test_defaults_without_file_or_env():
    current = rs.get_runtime_settings()
    assert current.gmail_backend == "composio"
    assert current.watcher_poll_seconds == 60.0
    assert not rs.settings_path().exists()  # reading never creates the file


def test_env_beats_default(monkeypatch):
    monkeypatch.setenv("OPENPOKE_GMAIL_BACKEND", " Mock ")
    assert rs.get_gmail_backend() == "mock"


def test_stored_beats_env_and_env_beats_default(monkeypatch):
    monkeypatch.setenv("OPENPOKE_GMAIL_BACKEND", "mock")
    assert rs.get_gmail_backend() == "mock"  # env, nothing stored
    rs.update_runtime_settings({"gmail_backend": "composio"})
    assert rs.get_gmail_backend() == "composio"  # stored wins over the env's mock
    monkeypatch.delenv("OPENPOKE_GMAIL_BACKEND")
    assert rs.get_gmail_backend() == "composio"
    rs.update_runtime_settings({"gmail_backend": "mock"})
    monkeypatch.setenv("OPENPOKE_GMAIL_BACKEND", "composio")
    assert rs.get_gmail_backend() == "mock"


def test_poll_seconds_stored_else_default():
    assert rs.get_watcher_poll_seconds() == 60.0
    rs.update_runtime_settings({"watcher_poll_seconds": 12})
    assert rs.get_watcher_poll_seconds() == 12.0


def test_invalid_env_and_invalid_stored_values_are_ignored(monkeypatch, data):
    monkeypatch.setenv("OPENPOKE_GMAIL_BACKEND", "gmail-ish")
    assert rs.get_gmail_backend() == "composio"
    (data / "settings.json").write_text(json.dumps({"gmail_backend": "nope", "watcher_poll_seconds": 1}))
    monkeypatch.setenv("OPENPOKE_GMAIL_BACKEND", "mock")
    current = rs.get_runtime_settings()
    assert (current.gmail_backend, current.watcher_poll_seconds) == ("mock", 60.0)  # falls through to env / default


@pytest.mark.parametrize("junk", ["not json", "[1, 2]", ""])
def test_corrupt_file_reads_as_empty(data, junk):
    (data / "settings.json").write_text(junk)
    assert rs.get_runtime_settings() == rs.RuntimeSettings("composio", 60.0)


@pytest.mark.parametrize("seconds", [4.9, 0, -1, float("nan"), float("inf"), True, "30", None, 10**9])
def test_poll_seconds_validation(seconds):
    with pytest.raises(ValueError, match="watcher_poll_seconds"):
        rs.update_runtime_settings({"watcher_poll_seconds": seconds})
    assert not rs.settings_path().exists()


def test_poll_seconds_minimum_is_inclusive():
    assert rs.update_runtime_settings({"watcher_poll_seconds": 5}).watcher_poll_seconds == 5.0


@pytest.mark.parametrize("backend", ["gmail", "", None, 3])
def test_backend_validation(backend):
    with pytest.raises(ValueError, match="gmail_backend"):
        rs.update_runtime_settings({"gmail_backend": backend})


def test_unknown_key_rejected_and_nothing_written():
    with pytest.raises(ValueError, match="unknown"):
        rs.update_runtime_settings({"gmail_backend": "mock", "bogus": 1})
    assert not rs.settings_path().exists()


def test_partial_update_keeps_other_stored_keys(data):
    rs.update_runtime_settings({"gmail_backend": "mock", "watcher_poll_seconds": 20})
    rs.update_runtime_settings({"watcher_poll_seconds": 30})
    assert json.loads((data / "settings.json").read_text()) == {"gmail_backend": "mock", "watcher_poll_seconds": 30.0}
    assert list(data.glob(".settings-*")) == []  # no temp files left behind


def test_file_lives_in_data_dir_and_follows_it(tmp_path, monkeypatch):
    rs.update_runtime_settings({"gmail_backend": "mock"})
    assert (tmp_path / "settings.json").is_file()
    other = tmp_path / "other"
    monkeypatch.setenv("OPENPOKE_DATA_DIR", str(other))
    assert rs.get_gmail_backend() == "composio"  # a different data dir has its own settings


def test_concurrent_updates_never_corrupt_the_file(data):
    errors = []

    def writer(n: int) -> None:
        try:
            for i in range(25):
                rs.update_runtime_settings({"watcher_poll_seconds": 5 + n + i})
                rs.get_runtime_settings()
        except Exception as exc:  # pragma: no cover
            errors.append(exc)

    threads = [threading.Thread(target=writer, args=(n,)) for n in range(6)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert errors == []
    assert json.loads((data / "settings.json").read_text())["watcher_poll_seconds"] >= 5


# -- Settings.gmail_is_mock and the benchmark harness -------------------------------------------------


def test_gmail_is_mock_reads_the_store_not_the_cached_settings(monkeypatch):
    settings = get_settings()  # the lru_cached instance, built at import time
    assert settings.gmail_is_mock is False
    rs.update_runtime_settings({"gmail_backend": "mock"})
    assert settings.gmail_is_mock is True  # same instance, no restart
    rs.update_runtime_settings({"gmail_backend": "composio"})
    assert settings.gmail_is_mock is False


def test_benchmark_setup_is_unchanged_without_a_stored_file(monkeypatch):
    """benchmarks/harness.py: a fresh OPENPOKE_DATA_DIR + OPENPOKE_GMAIL_BACKEND=mock means mock Gmail."""

    monkeypatch.setenv("OPENPOKE_GMAIL_BACKEND", "mock")
    assert not rs.settings_path().exists()
    assert get_settings().gmail_is_mock is True
    assert rs.get_runtime_settings() == rs.RuntimeSettings("mock", 60.0)
