"""The QA mail JSON API (routes.py) through FastAPI's TestClient."""

from __future__ import annotations

from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from server.services.mock_gmail import MockGmail
from server.services.mock_gmail.routes import router

BASE = "/api/v1/mock-gmail"
ALICE = "Alice Chen <alice@acme.test>"


@pytest.fixture
def api(mock_gmail: MockGmail) -> TestClient:
    app = FastAPI()
    app.include_router(router, prefix="/api/v1")
    return TestClient(app)


def _ok(response) -> dict[str, Any]:
    assert response.status_code == 200, response.text
    return response.json()


def _folders(api: TestClient, mailbox: str = "") -> dict[str, dict[str, Any]]:
    params = {"mailbox": mailbox} if mailbox else {}
    return {f["id"]: f for f in _ok(api.get(f"{BASE}/folders", params=params))["folders"]}


def _folder(api: TestClient, folder: str = "INBOX", **params) -> dict[str, Any]:
    return _ok(api.get(f"{BASE}/threads", params={"folder": folder, **params}))


def _alice_writes(api: TestClient, subject: str = "Budget review", body: str = "Can we meet Friday?") -> dict[str, Any]:
    return _ok(api.post(f"{BASE}/compose", json={"from": ALICE, "subject": subject, "body": body}))


def test_outside_sender_compose_lands_unread_in_the_inbox_label(api: TestClient, mock_gmail: MockGmail) -> None:
    sent = _alice_writes(api)
    assert sent["mailbox"] == mock_gmail.user
    message = sent["message"]
    assert message["from"] == {"name": "Alice Chen", "email": "alice@acme.test"}
    assert {"INBOX", "UNREAD", "CATEGORY_PERSONAL"} <= set(message["labels"])
    assert message["unread"] is True
    assert "Can we meet Friday?" in message["text"]

    # Alice now exists as a correspondent, and the message is in the user's INBOX listing.
    mailboxes = _ok(api.get(f"{BASE}/mailboxes"))
    assert "alice@acme.test" in {b["email"] for b in mailboxes["mailboxes"]}
    threads = _folder(api)["threads"]
    assert [t["subject"] for t in threads] == ["Budget review"]
    assert threads[0]["unread"] is True
    assert threads[0]["participants"] == [{"name": "Alice Chen", "email": "alice@acme.test"}]
    # The agent's own search sees the same message.
    assert [m.id for m in mock_gmail.messages("is:unread from:alice")] == [message["id"]]


def test_mark_read_clears_unread(api: TestClient) -> None:
    message_id = _alice_writes(api)["message"]["id"]
    marked = _ok(api.post(f"{BASE}/messages/{message_id}/mark", json={"read": True}))
    assert "UNREAD" not in marked["message"]["labels"]
    assert _folder(api)["threads"][0]["unread"] is False
    assert _folders(api)["INBOX"]["unread"] == 0


def test_user_reply_threads_and_appears_in_sent(api: TestClient, mock_gmail: MockGmail) -> None:
    incoming = _alice_writes(api)["message"]
    reply = _ok(
        api.post(f"{BASE}/messages/{incoming['id']}/reply", json={"from": mock_gmail.user, "body": "Friday works."})
    )
    sent = reply["message"]
    assert sent["thread_id"] == incoming["thread_id"]
    assert sent["subject"] == "Re: Budget review"
    assert sent["in_reply_to"] == incoming["rfc822_id"]
    assert sent["references"] == [incoming["rfc822_id"]]
    assert "SENT" in sent["labels"]
    assert [p["email"] for p in sent["to"]] == ["alice@acme.test"]
    assert reply["delivered_to"] == ["alice@acme.test"]

    sent_threads = _folder(api, "SENT")["threads"]
    assert [t["id"] for t in sent_threads] == [incoming["thread_id"]]
    thread = _ok(api.get(f"{BASE}/threads/{incoming['thread_id']}"))
    assert [m["id"] for m in thread["messages"]] == [incoming["id"], sent["id"]]

    # Alice's own mailbox got the reply, threaded with her sent original.
    alice_threads = _folder(api, mailbox="alice@acme.test")["threads"]
    assert alice_threads[0]["subject"] == "Budget review"  # a thread shows its first subject
    assert alice_threads[0]["message_count"] == 2
    alice_thread = _ok(api.get(f"{BASE}/threads/{alice_threads[0]['id']}", params={"mailbox": "alice@acme.test"}))
    assert len(alice_thread["messages"]) == 2


def test_reply_without_from_is_the_user(api: TestClient, mock_gmail: MockGmail) -> None:
    incoming = _alice_writes(api)["message"]
    sent = _ok(api.post(f"{BASE}/messages/{incoming['id']}/reply", json={"body": "On it."}))["message"]
    assert sent["from"]["email"] == mock_gmail.user


def test_correspondent_reply_threads(api: TestClient, mock_gmail: MockGmail) -> None:
    incoming = _alice_writes(api)["message"]
    user_reply = _ok(api.post(f"{BASE}/messages/{incoming['id']}/reply", json={"body": "Friday works."}))["message"]
    follow_up = _ok(api.post(f"{BASE}/messages/{user_reply['id']}/reply", json={"from": ALICE, "body": "Great, 2pm?"}))
    message = follow_up["message"]
    assert follow_up["mailbox"] == mock_gmail.user
    assert message["thread_id"] == incoming["thread_id"]
    assert message["in_reply_to"] == user_reply["rfc822_id"]
    assert message["references"] == [incoming["rfc822_id"], user_reply["rfc822_id"]]
    assert message["unread"] is True
    thread = _folder(api)["threads"][0]
    assert thread["message_count"] == 3
    assert thread["unread"] is True


def test_correspondent_forward_reaches_user(api: TestClient) -> None:
    incoming = _alice_writes(api)["message"]
    fwd = _ok(
        api.post(f"{BASE}/messages/{incoming['id']}/forward", json={"from": "Bob <bob@example.test>", "body": "FYI"})
    )
    assert fwd["message"]["subject"] == "Fwd: Budget review"
    assert fwd["message"]["from"]["email"] == "bob@example.test"
    assert "FYI" in fwd["message"]["text"]


def test_user_forward_to_outside_address_goes_on_the_wire(api: TestClient) -> None:
    incoming = _alice_writes(api)["message"]
    fwd = _ok(
        api.post(f"{BASE}/messages/{incoming['id']}/forward", json={"to": "dana@elsewhere.test", "body": "See below"})
    )
    assert fwd["external"] == ["dana@elsewhere.test"]
    wire = _ok(api.get(f"{BASE}/wire"))
    assert wire["records"][0]["subject"] == "Fwd: Budget review"


def test_user_compose_to_correspondent(api: TestClient, mock_gmail: MockGmail) -> None:
    mock_gmail.correspondent(ALICE)
    sent = _ok(
        api.post(
            f"{BASE}/compose", json={"from": mock_gmail.user, "to": [ALICE], "subject": "Hello", "body": "Hi Alice"}
        )
    )
    assert "SENT" in sent["message"]["labels"]
    assert sent["delivered_to"] == ["alice@acme.test"]
    assert _folders(api)["SENT"]["total"] == 1
    assert _folders(api, "alice@acme.test")["INBOX"]["unread"] == 1


def test_archive_removes_the_inbox_label(api: TestClient) -> None:
    incoming = _alice_writes(api)["message"]
    marked = _ok(api.post(f"{BASE}/messages/{incoming['id']}/mark", json={"archived": True}))
    assert "INBOX" not in marked["message"]["labels"]
    assert _folder(api)["threads"] == []
    assert [t["id"] for t in _folder(api, "ALL")["threads"]] == [incoming["thread_id"]]


def test_trash_hides_from_the_inbox_label_and_all_mail(api: TestClient) -> None:
    incoming = _alice_writes(api)["message"]
    _ok(api.post(f"{BASE}/messages/{incoming['id']}/mark", json={"trash": True}))
    folders = _folders(api)
    assert folders["INBOX"]["total"] == 0
    assert folders["ALL"]["total"] == 0
    assert folders["TRASH"]["total"] == 1


def test_labels_and_whole_thread_mark(api: TestClient) -> None:
    incoming = _alice_writes(api)["message"]
    _ok(api.post(f"{BASE}/messages/{incoming['id']}/reply", json={"from": ALICE, "body": "Also this"}))
    marked = _ok(
        api.post(
            f"{BASE}/messages/{incoming['id']}/mark",
            json={"read": True, "starred": True, "add_labels": ["Finance"], "whole_thread": True},
        )
    )
    assert len(marked["messages"]) == 2
    assert all("UNREAD" not in m["labels"] and "Finance" in m["label_names"] for m in marked["messages"])
    folders = _folders(api)
    label = next(f for f in folders.values() if f["name"] == "Finance")
    assert label["type"] == "user" and label["total"] == 1 and label["messages_total"] == 2
    assert folders["STARRED"]["total"] == 1
    # A user label is reachable by name or id.
    assert len(_folder(api, "Finance")["threads"]) == 1
    assert len(_folder(api, label["id"])["threads"]) == 1


def test_folder_counts_on_demo_seed(api: TestClient) -> None:
    seeded = _ok(api.post(f"{BASE}/seed/demo"))
    folders = {f["id"]: f for f in seeded["folders"]}
    # INBOX threads: invoice (3 messages), lunch, newsletter, CI, dental reminder. Spam is separate.
    assert folders["INBOX"]["total"] == 5
    assert folders["INBOX"]["unread"] == 4  # Alice's follow-up, lunch, newsletter, CI
    assert folders["SPAM"]["total"] == 1
    assert folders["SENT"]["total"] == 1
    assert folders["ALL"]["total"] == 5
    assert folders["DRAFT"]["total"] == 0

    threads = _folder(api)["threads"]
    assert threads[0]["subject"] == "[openpoke] CI failed on main"  # newest first
    invoice = next(t for t in threads if t["subject"] == "Q4 invoice is overdue")
    assert invoice["message_count"] == 3 and invoice["has_attachments"]

    detail = _ok(api.get(f"{BASE}/threads/{invoice['id']}"))
    first = detail["messages"][0]
    assert first["attachments"] == [
        {
            "attachment_id": first["attachments"][0]["attachment_id"],
            "filename": "invoice-4471.pdf",
            "mimetype": "application/pdf",
            "size": 22,
        }
    ]
    assert first["html"].startswith("<p>Hi,</p>")
    assert first["rfc822_id"].startswith("<CAMOCK")


def test_query_and_paging(api: TestClient) -> None:
    _ok(api.post(f"{BASE}/seed/demo"))
    found = _folder(api, q="from:bob")
    assert [t["subject"] for t in found["threads"]] == ["Lunch Thursday?"]
    spam = _folder(api, "SPAM", q="prize")
    assert spam["total"] == 1
    page = _folder(api, page=2, page_size=2)
    assert page["total"] == 5 and len(page["threads"]) == 2 and page["has_more"] is True
    assert _folder(api, page=3, page_size=2)["has_more"] is False


def test_unknown_ids_give_404(api: TestClient) -> None:
    assert api.get(f"{BASE}/threads/nope").status_code == 404
    assert api.get(f"{BASE}/folders", params={"mailbox": "ghost@nowhere.test"}).status_code == 404
    assert api.get(f"{BASE}/threads", params={"folder": "NoSuchLabel"}).status_code == 404
    assert api.post(f"{BASE}/messages/nope/mark", json={"read": True}).status_code == 404
    assert api.post(f"{BASE}/messages/nope/reply", json={"body": "x"}).status_code == 404
    assert api.post(f"{BASE}/messages/nope/forward", json={"to": "a@b.test"}).status_code == 404
    assert api.get(f"{BASE}/drafts", params={"mailbox": "ghost@nowhere.test"}).status_code == 404


def test_bad_input_gives_422(api: TestClient, mock_gmail: MockGmail) -> None:
    assert api.post(f"{BASE}/compose", json={"subject": "no from"}).status_code == 422
    assert api.post(f"{BASE}/compose", json={"from": "not-an-address", "body": "x"}).status_code == 422
    assert api.post(f"{BASE}/compose", json={"from": mock_gmail.user, "subject": "no to"}).status_code == 422
    assert api.post(f"{BASE}/compose", json={"from": ALICE, "category": "junk"}).status_code == 422
    incoming = _alice_writes(api)["message"]
    assert api.post(f"{BASE}/messages/{incoming['id']}/forward", json={"body": "no to"}).status_code == 422


def test_drafts_audit_reset(api: TestClient, mock_gmail: MockGmail, run_tool, ok) -> None:
    ok(run_tool("GMAIL_CREATE_EMAIL_DRAFT", recipient_email="alice@acme.test", subject="Draft", body="WIP"))
    ok(run_tool("GMAIL_FETCH_EMAILS", query="in:drafts"))
    drafts = _ok(api.get(f"{BASE}/drafts"))["drafts"]
    assert [d["message"]["subject"] for d in drafts] == ["Draft"]
    assert _folders(api)["DRAFT"]["total"] == 1

    audit = _ok(api.get(f"{BASE}/audit", params={"limit": 1}))
    assert audit["total"] == 2
    assert [c["slug"] for c in audit["calls"]] == ["GMAIL_FETCH_EMAILS"]  # newest first
    assert audit["calls"][0]["successful"] is True

    _alice_writes(api)
    assert _ok(api.post(f"{BASE}/reset"))["ok"] is True
    assert _folders(api)["INBOX"]["total"] == 0
    assert _ok(api.get(f"{BASE}/audit"))["total"] == 0
    mailboxes = _ok(api.get(f"{BASE}/mailboxes"))["mailboxes"]
    assert [b["email"] for b in mailboxes] == [mock_gmail.user]


def test_consent_route_still_works(api: TestClient, mock_gmail: MockGmail) -> None:
    mock_gmail.auto_connect = False
    connection = mock_gmail.link("someone")
    page = api.get(f"{BASE}/oauth/consent", params={"connection_id": connection.id})
    assert page.status_code == 200 and "connected" in page.text
    assert api.get(f"{BASE}/oauth/consent", params={"connection_id": "nope"}).status_code == 404
