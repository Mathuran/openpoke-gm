"""A duck-typed stand-in for the Composio SDK client, backed by MockGmail.

OpenPoke only touches two parts of the SDK:
  * client.connected_accounts.{link, initiate, wait_for_connection, get, list, delete}
  * client.client.tools.execute(slug, user_id=..., arguments=...)
"""

from __future__ import annotations

import time
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any

from .models import Connection
from .simulator import TOOLKIT_SLUG, MockGmail


class MockComposioNotFoundError(Exception):
    pass


@dataclass
class FakeConnectedAccount:
    id: str
    user_id: str
    status: str
    auth_config_id: str | None
    toolkit: dict[str, str] = field(default_factory=lambda: {"slug": TOOLKIT_SLUG})

    @classmethod
    def from_connection(cls, connection: Connection) -> FakeConnectedAccount:
        return cls(
            id=connection.id,
            user_id=connection.user_id,
            status=connection.status,
            auth_config_id=connection.auth_config_id,
        )

    def model_dump(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "user_id": self.user_id,
            "status": self.status,
            "auth_config": {"id": self.auth_config_id},
            "toolkit": dict(self.toolkit),
        }


@dataclass
class FakeConnectionRequest:
    id: str
    redirect_url: str
    status: str


@dataclass
class FakeListResult:
    data: list[FakeConnectedAccount]
    items: list[FakeConnectedAccount]


class FakeConnectedAccounts:
    def __init__(self, mock: MockGmail) -> None:
        self._mock = mock

    def link(self, user_id: str, auth_config_id: str | None = None, **_: Any) -> FakeConnectionRequest:
        connection = self._mock.link(user_id, auth_config_id)
        return FakeConnectionRequest(
            id=connection.id,
            redirect_url=self._mock.consent_url(connection.id),
            status=connection.status,
        )

    initiate = link  # older SDK name

    def get(self, nanoid: str, **_: Any) -> FakeConnectedAccount:
        connection = self._mock.connection(nanoid)
        if connection is None:
            raise MockComposioNotFoundError(f"Connected account {nanoid} not found")
        return FakeConnectedAccount.from_connection(connection)

    def wait_for_connection(self, id: str, timeout: float | None = None, **_: Any) -> FakeConnectedAccount:  # noqa: A002
        deadline = time.monotonic() + (timeout or 0)
        while True:
            account = self.get(id)
            if account.status == "ACTIVE":
                return account
            if time.monotonic() >= deadline:
                raise TimeoutError(f"Connection {id} did not become active within {timeout}s")
            time.sleep(0.05)

    def list(
        self,
        user_ids: Sequence[str] | None = None,
        toolkit_slugs: Sequence[str] | None = None,
        statuses: Sequence[str] | None = None,
        **_: Any,
    ) -> FakeListResult:
        if toolkit_slugs and TOOLKIT_SLUG not in {s.lower() for s in toolkit_slugs}:
            return FakeListResult(data=[], items=[])
        accounts = [FakeConnectedAccount.from_connection(c) for c in self._mock.connections(user_ids, statuses)]
        return FakeListResult(data=accounts, items=accounts)

    def delete(self, nanoid: str, **_: Any) -> dict[str, Any]:
        if not self._mock.disconnect(nanoid):
            raise MockComposioNotFoundError(f"Connected account {nanoid} not found")
        return {"success": True}


class FakeTools:
    def __init__(self, mock: MockGmail) -> None:
        self._mock = mock

    def execute(self, slug: str, *, user_id: str, arguments: dict[str, Any] | None = None, **_: Any) -> dict[str, Any]:
        return self._mock.execute(slug, user_id, arguments or {})


class _LowLevelClient:
    def __init__(self, tools: FakeTools) -> None:
        self.tools = tools


class FakeComposio:
    """Drop-in replacement for `composio.Composio` as OpenPoke uses it."""

    def __init__(self, mock: MockGmail) -> None:
        self.mock = mock
        self.connected_accounts = FakeConnectedAccounts(mock)
        self.tools = FakeTools(mock)
        self.client = _LowLevelClient(self.tools)


__all__ = ["FakeComposio", "FakeConnectedAccount", "MockComposioNotFoundError"]
