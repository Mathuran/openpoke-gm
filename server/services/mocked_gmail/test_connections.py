"""The Settings-modal connect / status / disconnect flow against the fake Composio client."""

from __future__ import annotations

import json

from fastapi.testclient import TestClient

from server.models import GmailConnectPayload, GmailDisconnectPayload, GmailStatusPayload
from server.services.gmail import client as gmail_client
from server.services.mocked_gmail import MockGmail


def _body(response) -> dict:
    return json.loads(response.body)


def test_connect_consent_status_disconnect(mock_gmail: MockGmail) -> None:
    from server.config import get_settings
    from server.services.mocked_gmail.routes import router

    mock_gmail.auto_connect = False
    settings = get_settings()

    started = _body(
        gmail_client.initiate_connect(GmailConnectPayload(user_id="web-42", auth_config_id="ac_mock"), settings)
    )
    assert started["ok"] and started["redirect_url"].endswith(f"connection_id={started['connection_request_id']}")

    pending = _body(
        gmail_client.fetch_status(
            GmailStatusPayload(user_id="web-42", connection_request_id=started["connection_request_id"])
        )
    )
    assert pending["connected"] is False and pending["status"] == "INITIATED"

    # Visiting the redirect URL stands in for Google's consent screen.
    from fastapi import FastAPI

    app = FastAPI()
    app.include_router(router, prefix="/api/v1")
    consent = TestClient(app).get(
        "/api/v1/mock-gmail/oauth/consent", params={"connection_id": started["connection_request_id"]}
    )
    assert consent.status_code == 200 and mock_gmail.user in consent.text

    connected = _body(
        gmail_client.fetch_status(
            GmailStatusPayload(user_id="web-42", connection_request_id=started["connection_request_id"])
        )
    )
    assert connected["connected"] is True
    assert connected["email"] == mock_gmail.user
    assert connected["profile"]["emailAddress"] == mock_gmail.user
    assert gmail_client.get_active_gmail_user_id() == "web-42"

    removed = _body(gmail_client.disconnect_account(GmailDisconnectPayload(user_id="web-42")))
    assert removed["disconnected"] is True
    after = _body(gmail_client.fetch_status(GmailStatusPayload(user_id="web-42")))
    assert after["connected"] is False


def test_auto_connect_any_user_until_disconnected(mock_gmail: MockGmail) -> None:
    status = _body(gmail_client.fetch_status(GmailStatusPayload(user_id="web-7")))
    assert status["connected"] is True and status["email"] == mock_gmail.user

    _body(gmail_client.disconnect_account(GmailDisconnectPayload(user_id="web-7")))
    assert _body(gmail_client.fetch_status(GmailStatusPayload(user_id="web-7")))["connected"] is False

    # Connecting again re-enables it.
    from server.config import get_settings

    gmail_client.initiate_connect(GmailConnectPayload(user_id="web-7", auth_config_id="ac"), get_settings())
    assert _body(gmail_client.fetch_status(GmailStatusPayload(user_id="web-7")))["connected"] is True
