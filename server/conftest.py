"""Test-wide guard: the always-on LLM trace must not write into the real ``server/data``."""

from __future__ import annotations

import pytest

from server.openrouter_client import metering


@pytest.fixture(autouse=True)
def _data_dir_in_tmp(tmp_path, monkeypatch):
    """Anything that resolves ``data_dir()`` at call time (the saved Gmail user id, ...) writes under tmp, not server/data.

    Tests that need a data dir of their own set OPENPOKE_DATA_DIR again."""
    monkeypatch.setenv("OPENPOKE_DATA_DIR", str(tmp_path / "data"))


@pytest.fixture(autouse=True)
def _no_typing_wait(monkeypatch):
    """Inboxes built in tests start turns at once; the typing wait has its own tests."""
    monkeypatch.setenv("OPENPOKE_EVENT_QUEUE_USER_QUIET_SECONDS", "0")
    # The history search calls a model; its tests turn it back on with a fake one.
    monkeypatch.setenv("OPENPOKE_HISTORY_SEARCH", "0")


@pytest.fixture(autouse=True, scope="session")
def _llm_trace_in_tmp(tmp_path_factory):
    trace_dir = tmp_path_factory.mktemp("llm-trace")
    original = metering._data_dir
    metering._data_dir = lambda: trace_dir
    try:
        yield trace_dir
    finally:
        metering._data_dir = original
