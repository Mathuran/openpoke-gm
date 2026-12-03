"""Shared fixtures: an isolated mock Gmail installed behind OpenPoke's Gmail client."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Iterator

import pytest

from server.services.gmail import client as gmail_client
from server.services.mocked_gmail import FakeComposio, FrozenClock, MockGmail, set_mock_gmail

TEST_NOW = datetime(2026, 12, 1, 12, 0, tzinfo=timezone.utc)
TEST_USER_ID = "test-user"


@pytest.fixture
def clock() -> FrozenClock:
    return FrozenClock(TEST_NOW)


@pytest.fixture
def mock_gmail(clock: FrozenClock) -> Iterator[MockGmail]:
    """An in-memory mock mailbox wired in as OpenPoke's Composio client, with strict schema checks."""

    mock = MockGmail(clock=clock, strict=True, auto_connect=True)
    previous_client = gmail_client._CLIENT
    previous_user = gmail_client.get_active_gmail_user_id()
    gmail_client._CLIENT = FakeComposio(mock)
    gmail_client._set_active_gmail_user_id(TEST_USER_ID)
    gmail_client._clear_cached_profile()
    set_mock_gmail(mock)
    try:
        yield mock
    finally:
        gmail_client._CLIENT = previous_client
        gmail_client._set_active_gmail_user_id(previous_user)
        gmail_client._clear_cached_profile()
        set_mock_gmail(None)


@pytest.fixture
def run_tool(mock_gmail: MockGmail):
    """Call a Composio slug the way OpenPoke does (through execute_gmail_tool)."""

    def _run(slug: str, **arguments):
        return gmail_client.execute_gmail_tool(slug, TEST_USER_ID, arguments=arguments)

    return _run


@pytest.fixture
def ok():
    """Assert a Composio envelope succeeded (showing its error if not) and return its data."""

    def _ok(result: dict) -> dict:
        assert result["successful"], result["error"]
        return result["data"]

    return _ok
