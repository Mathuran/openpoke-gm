"""HTTP routes for the mock Gmail backend, under /api/v1/mock-gmail.

Two parts: the OAuth consent stand-in, and the QA mail JSON API (a Gmail-like
view of the mock where a tester reads mail, acts as the user, and sends mail as
outside people). Every action goes through the same MockGmail the agent's tools
use, so OpenPoke sees exactly what the tester did. View helpers live in mailbox.py.
"""

from __future__ import annotations

import html
from typing import Any

from fastapi import APIRouter, HTTPException, Query
from fastapi.encoders import jsonable_encoder
from fastapi.responses import HTMLResponse
from pydantic import BaseModel, Field, field_validator

from . import get_mock_gmail
from .compose import html_for, with_signature
from .mailbox import (
    UnknownFolderError,
    folder_counts,
    is_user,
    list_folders,
    list_threads,
    message_detail,
    owner_of,
    plain,
    resolve_folder,
    user_compose,
    user_forward,
    user_reply,
)
from .records import CATEGORY_ALIASES, Mailbox, Message, address_of, split_addresses
from .service import MockGmail
from .store import SendResult

router = APIRouter(prefix="/mock-gmail", tags=["mock-gmail"])

_PAGE = """<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Mock Gmail</title>
<style>body{{font-family:system-ui,sans-serif;max-width:32rem;margin:4rem auto;padding:0 1rem;color:#1f2937}}
h1{{font-size:1.25rem}}code{{background:#f3f4f6;padding:.1rem .3rem;border-radius:4px}}</style></head>
<body><h1>{title}</h1><p>{body}</p></body></html>"""


@router.get("/oauth/consent", response_class=HTMLResponse)
async def mock_gmail_consent(connection_id: str) -> HTMLResponse:
    """Stands in for Google's OAuth consent screen: activates the pending connection."""

    mock = get_mock_gmail()
    try:
        connection = mock.activate(connection_id)
    except KeyError:
        page = _PAGE.format(
            title="Unknown connection", body=f"No pending connection <code>{html.escape(connection_id)}</code>."
        )
        return HTMLResponse(page, status_code=404)
    body = (
        f"Mock Gmail connected as <code>{html.escape(connection.mailbox_email)}</code>. "
        "Close this tab and press “Refresh status” in OpenPoke."
    )
    return HTMLResponse(_PAGE.format(title="Mock Gmail connected", body=body))


# ----------------------------------------------------------------------
# QA mail API
# ----------------------------------------------------------------------
Addresses = str | list[str]


def _addresses(value: Addresses | None, field: str, *, required: bool = False) -> list[str]:
    raw = [value] if isinstance(value, str) else list(value or [])
    result = split_addresses(raw)
    if required and not result:
        raise ValueError(f"{field} needs at least one address")
    bad = [a for a in result if "@" not in address_of(a)]
    if bad:
        raise ValueError(f"not an email address in {field}: {', '.join(bad)}")
    return result


def _sender(value: str | None) -> str | None:
    if value is None or not value.strip():
        return None
    if "@" not in address_of(value):
        raise ValueError(f"not an email address: {value}")
    return value.strip()


class ComposeRequest(BaseModel):
    frm: str = Field(
        alias="from", description="The user's address, or an outside sender such as 'Alice Chen <alice@acme.test>'"
    )
    to: Addresses | None = None
    cc: Addresses | None = None
    subject: str = ""
    body: str = ""
    category: str = "primary"

    @field_validator("frm")
    @classmethod
    def _from(cls, value: str) -> str:
        sender = _sender(value)
        if sender is None:
            raise ValueError("from is required")
        return sender

    @field_validator("category")
    @classmethod
    def _category(cls, value: str) -> str:
        if value.lower() not in CATEGORY_ALIASES:
            raise ValueError(f"category must be one of {', '.join(sorted(CATEGORY_ALIASES))}")
        return value.lower()


class ReplyRequest(BaseModel):
    frm: str | None = Field(default=None, alias="from", description="Omit (or the user's address) to reply as the user")
    body: str = ""
    reply_all: bool = False

    _from = field_validator("frm")(classmethod(lambda cls, value: _sender(value)))


class ForwardRequest(BaseModel):
    frm: str | None = Field(default=None, alias="from")
    to: Addresses | None = None
    body: str | None = None

    _from = field_validator("frm")(classmethod(lambda cls, value: _sender(value)))


class MarkRequest(BaseModel):
    read: bool | None = None
    starred: bool | None = None
    important: bool | None = None
    archived: bool | None = None
    spam: bool | None = None
    trash: bool | None = None
    add_labels: list[str] = Field(default_factory=list)
    remove_labels: list[str] = Field(default_factory=list)
    mailbox: str | None = None
    whole_thread: bool = Field(
        default=False, description="Apply to every message of the message's thread (Gmail UI style)"
    )


def _unprocessable(message: str) -> HTTPException:
    return HTTPException(status_code=422, detail=message)


def _mailbox(mock: MockGmail, email: str | None) -> Mailbox:
    try:
        return mock.mailbox(email or None)
    except KeyError:
        raise HTTPException(status_code=404, detail=f"Unknown mailbox {email}") from None


def _message(box: Mailbox, message_id: str) -> Message:
    message = box.messages.get(message_id)
    if message is None:
        raise HTTPException(status_code=404, detail=f"No message {message_id} in {box.email}")
    return message


def _sent_payload(mock: MockGmail, result: SendResult) -> dict[str, Any]:
    message = result.sent
    assert message is not None, "the user always has a mailbox"
    return {
        "mailbox": mock.user,
        "message": message_detail(mock.mailbox(), message),
        "delivered_to": sorted(result.delivered),
        "external": list(result.wire.recipients) if result.wire else [],
    }


def _received_payload(mock: MockGmail, message: Message) -> dict[str, Any]:
    owner = owner_of(mock, message)
    return {"mailbox": owner, "message": message_detail(mock.mailbox(owner), message)}


@router.get("/mailboxes")
def get_mailboxes() -> dict[str, Any]:
    """The user's mailbox and every simulated person (correspondent) with their own mailbox."""

    mock = get_mock_gmail()
    with mock.store.lock:
        boxes = [
            {
                "email": box.email,
                "name": box.display_name,
                "from": box.from_header,
                "is_user": box.email == mock.user,
                "inbox_unread": folder_counts(box, "INBOX")["unread"],  # vocab: allow V5 (unread INBOX label count)
            }
            for box in mock.store.state.mailboxes.values()
        ]
    boxes.sort(key=lambda b: (not b["is_user"], b["email"]))
    return {"user": mock.user, "mailboxes": boxes}


@router.get("/folders")
def get_folders(mailbox: str | None = None) -> dict[str, Any]:
    mock = get_mock_gmail()
    with mock.store.lock:
        box = _mailbox(mock, mailbox)
        return {"mailbox": box.email, "folders": list_folders(box)}


@router.get("/threads")
def get_threads(
    mailbox: str | None = None,
    folder: str = "INBOX",
    q: str | None = None,
    page: int = Query(1, ge=1),
    page_size: int = Query(50, ge=1, le=500),
) -> dict[str, Any]:
    mock = get_mock_gmail()
    with mock.store.lock:
        box = _mailbox(mock, mailbox)
        try:
            folder_id = resolve_folder(box, folder)
        except UnknownFolderError:
            raise HTTPException(status_code=404, detail=f"Unknown folder {folder} in {box.email}") from None
        threads = list_threads(mock, box, folder_id, q)
    start = (page - 1) * page_size
    return {
        "mailbox": box.email,
        "folder": folder_id,
        "query": q or "",
        "page": page,
        "page_size": page_size,
        "total": len(threads),
        "has_more": start + page_size < len(threads),
        "threads": threads[start : start + page_size],
    }


@router.get("/threads/{thread_id}")
def get_thread(thread_id: str, mailbox: str | None = None) -> dict[str, Any]:
    mock = get_mock_gmail()
    with mock.store.lock:
        box = _mailbox(mock, mailbox)
        messages = box.thread_messages(thread_id)
        if not messages:
            raise HTTPException(status_code=404, detail=f"No thread {thread_id} in {box.email}")
        return {
            "mailbox": box.email,
            "id": thread_id,
            "subject": messages[0].subject,
            "messages": [message_detail(box, m) for m in messages],
        }


@router.post("/compose")
def compose(request: ComposeRequest) -> dict[str, Any]:
    """Send new mail: as the user (when `from` is the user's address) or as an outside person."""

    mock = get_mock_gmail()
    try:
        to = _addresses(request.to, "to", required=is_user(mock, request.frm))
        cc = _addresses(request.cc, "cc")
    except ValueError as exc:
        raise _unprocessable(str(exc)) from None
    if is_user(mock, request.frm):
        result = user_compose(mock, to=to, cc=cc, subject=request.subject, body=request.body)
        return _sent_payload(mock, result)

    sender = mock.correspondent(request.frm)
    correspondent_box = mock.mailbox(sender)
    text, body_html = with_signature(request.body, html_for(request.body, None), correspondent_box.signature)
    delivered = mock.deliver(
        frm=request.frm,
        to=to or None,
        cc=cc,
        subject=request.subject,
        text=text,
        html=body_html,
        category=request.category,
    )
    return _received_payload(mock, delivered)


@router.post("/messages/{message_id}/reply")
def reply(message_id: str, request: ReplyRequest) -> dict[str, Any]:
    """Reply to a message in the user's mailbox, as the user or as a correspondent."""

    mock = get_mock_gmail()
    target = _message(mock.mailbox(), message_id)
    if is_user(mock, request.frm):
        return _sent_payload(mock, user_reply(mock, target, body=request.body, reply_all=request.reply_all))
    assert request.frm is not None
    mock.correspondent(request.frm)
    delivered = mock.reply(as_=request.frm, to_message=target, text=request.body, reply_all=request.reply_all)
    return _received_payload(mock, delivered)


@router.post("/messages/{message_id}/forward")
def forward(message_id: str, request: ForwardRequest) -> dict[str, Any]:
    """Forward a message in the user's mailbox, as the user (to `to`) or as a correspondent (to the user by default)."""

    mock = get_mock_gmail()
    target = _message(mock.mailbox(), message_id)
    try:
        to = _addresses(request.to, "to", required=is_user(mock, request.frm))
    except ValueError as exc:
        raise _unprocessable(str(exc)) from None
    if is_user(mock, request.frm):
        return _sent_payload(mock, user_forward(mock, target, to=to, body=request.body))
    assert request.frm is not None
    mock.correspondent(request.frm)
    delivered = mock.forward(as_=request.frm, message=target, to=to or None, note=request.body)
    return _received_payload(mock, delivered)


@router.post("/messages/{message_id}/mark")
def mark(message_id: str, request: MarkRequest) -> dict[str, Any]:
    """Act on a message as its owner would in Gmail: read, star, archive, trash, label."""

    mock = get_mock_gmail()
    box = _mailbox(mock, request.mailbox)
    target = _message(box, message_id)
    ids = [m.id for m in box.thread_messages(target.thread_id)] if request.whole_thread else [target.id]
    changes = request.model_dump(exclude={"mailbox", "whole_thread"})
    updated = [mock.mark(mid, owner=box.email, **changes) for mid in ids]
    with mock.store.lock:
        return {
            "mailbox": box.email,
            "messages": [message_detail(box, m) for m in updated],
            "message": message_detail(box, next(m for m in updated if m.id == target.id)),
        }


@router.get("/drafts")
def get_drafts(mailbox: str | None = None) -> dict[str, Any]:
    mock = get_mock_gmail()
    with mock.store.lock:
        box = _mailbox(mock, mailbox)
        drafts = [
            {"draft_id": draft.id, "message": message_detail(box, box.messages[draft.message_id])}
            for draft in box.drafts.values()
            if draft.message_id in box.messages
        ]
    drafts.sort(key=lambda d: d["message"]["date"], reverse=True)
    return {"mailbox": box.email, "drafts": drafts}


@router.get("/audit")
def get_audit(limit: int = Query(100, ge=1, le=1000)) -> dict[str, Any]:
    """The agent's Gmail tool calls (what OpenPoke did to the mailbox), newest first."""

    calls = list(reversed(get_mock_gmail().calls()))
    return {"total": len(calls), "calls": jsonable_encoder([plain(c) for c in calls[:limit]])}


@router.get("/wire")
def get_wire(limit: int = Query(100, ge=1, le=1000)) -> dict[str, Any]:
    """Mail that left the mock system (recipients without a mock mailbox), newest first."""

    wire = list(reversed(get_mock_gmail().wire))
    return {"total": len(wire), "records": [w.model_dump(mode="json") for w in wire[:limit]]}


@router.post("/reset")
def reset() -> dict[str, Any]:
    """Wipe all mail, correspondents, audit and wire (connections are kept)."""

    mock = get_mock_gmail()
    mock.reset()
    return {"ok": True, "mailbox": mock.user}


@router.post("/seed/demo")
def seed_demo(reset: bool = False) -> dict[str, Any]:
    """Add the demo mailbox (Alice's overdue invoice, Bob's lunch, a newsletter, CI mail, spam...)."""

    mock = get_mock_gmail()
    if reset:
        mock.reset()
    mock.seed_demo()
    with mock.store.lock:
        return {"ok": True, "mailbox": mock.user, "folders": list_folders(mock.mailbox())}


__all__ = ["router"]
