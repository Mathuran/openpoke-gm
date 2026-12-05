"""Inbox views and user-side actions for the QA inbox API (routes.py).

Read side: folders, thread summaries and message details, shaped for a Gmail-like UI.
Write side: the user sending, replying and forwarding by hand. The facade only has
persona-side helpers (deliver/reply/forward), so user mail is built with the same
compose helpers the Composio tools use and sent through the facade's store.
"""

from __future__ import annotations

from dataclasses import asdict, is_dataclass
from email.utils import parseaddr
from typing import Any, Dict, List, Optional, Sequence, Tuple

from .compose import forward_mail, html_for, reply_mail, with_signature
from .mime import snippet
from .models import Mailbox, Message, address_of
from .simulator import MockGmail
from .store import OutgoingMail, SendResult

# Folder id -> display name, in Gmail's sidebar order. "ALL" is All mail (not a label).
SYSTEM_FOLDERS: List[Tuple[str, str]] = [
    ("INBOX", "Inbox"),
    ("STARRED", "Starred"),
    ("IMPORTANT", "Important"),
    ("SENT", "Sent"),
    ("DRAFT", "Drafts"),
    ("ALL", "All mail"),
    ("SPAM", "Spam"),
    ("TRASH", "Trash"),
]
_HIDDEN = ("SPAM", "TRASH")


class UnknownFolder(KeyError):
    pass


# ----------------------------------------------------------------------
# Folders and threads
# ----------------------------------------------------------------------
def resolve_folder(box: Mailbox, folder: str) -> str:
    """A folder id from an id ('INBOX', 'Label_3') or a user label name ('Receipts')."""

    wanted = (folder or "INBOX").strip()
    upper = wanted.upper()
    if upper in {fid for fid, _ in SYSTEM_FOLDERS} or upper.startswith("CATEGORY_"):
        if upper == "ALL" or upper in box.labels:
            return upper
    if wanted in box.labels:
        return wanted
    for label in box.labels.values():
        if label.type == "user" and label.name.lower() == wanted.lower():
            return label.id
    raise UnknownFolder(folder)


def in_folder(message: Message, folder: str) -> bool:
    """Gmail views: spam and trash only show in their own folders."""

    if folder in _HIDDEN:
        return message.has_label(folder)
    if any(message.has_label(h) for h in _HIDDEN):
        return False
    return folder == "ALL" or message.has_label(folder)


def visible_in_thread(thread: Sequence[Message], folder: str) -> List[Message]:
    """The messages a thread shows when opened from `folder` (Gmail hides trashed ones elsewhere)."""

    if folder in _HIDDEN:
        return [m for m in thread if m.has_label(folder)]
    return [m for m in thread if not any(m.has_label(h) for h in _HIDDEN)]


def _threads(box: Mailbox) -> Dict[str, List[Message]]:
    threads: Dict[str, List[Message]] = {}
    for message in box.messages.values():
        threads.setdefault(message.thread_id, []).append(message)
    for msgs in threads.values():
        msgs.sort(key=lambda m: (m.internal_date, m.id))
    return threads


def folder_counts(box: Mailbox, folder: str) -> Dict[str, int]:
    matching = [m for m in box.messages.values() if in_folder(m, folder)]
    thread_ids = {m.thread_id for m in matching}
    unread_threads = {m.thread_id for m in matching if m.has_label("UNREAD")}
    return {
        "total": len(thread_ids),
        "unread": len(unread_threads),
        "messages_total": len(matching),
        "messages_unread": sum(1 for m in matching if m.has_label("UNREAD")),
    }


def list_folders(box: Mailbox) -> List[Dict[str, Any]]:
    folders = []
    for fid, name in SYSTEM_FOLDERS:
        folders.append({"id": fid, "name": name, "type": "system", **folder_counts(box, fid)})
    user_labels = sorted((l for l in box.labels.values() if l.type == "user"), key=lambda l: l.name.lower())
    for label in user_labels:
        folders.append({"id": label.id, "name": label.name, "type": "user", **folder_counts(box, label.id)})
    return folders


def person(value: str) -> Dict[str, str]:
    name, addr = parseaddr(value or "")
    return {"name": name or addr, "email": addr.lower()}


def label_names(box: Mailbox, label_ids: Sequence[str]) -> List[str]:
    return [box.labels[lid].name if lid in box.labels else lid for lid in label_ids]


def thread_summary(box: Mailbox, thread_id: str, messages: Sequence[Message]) -> Dict[str, Any]:
    first, last = messages[0], messages[-1]
    participants: List[Dict[str, str]] = []
    seen = set()
    for message in messages:
        p = person(message.sender)
        if p["email"] not in seen:
            seen.add(p["email"])
            participants.append(p)
    labels: List[str] = []
    for message in messages:
        for lid in message.label_ids:
            if lid not in labels:
                labels.append(lid)
    return {
        "id": thread_id,
        "subject": first.subject,
        "participants": participants,
        "snippet": snippet(last, 140),
        "message_count": len(messages),
        "unread": any(m.has_label("UNREAD") for m in messages),
        "starred": any(m.has_label("STARRED") for m in messages),
        "has_attachments": any(m.attachments for m in messages),
        "labels": labels,
        "label_names": label_names(box, labels),
        "last_date": last.internal_date.isoformat(),
        "last_message_id": last.id,
    }


def list_threads(
    mock: MockGmail, box: Mailbox, folder: str, query: Optional[str] = None
) -> List[Dict[str, Any]]:
    """Threads with at least one message in `folder` (and matching `query`), newest first."""

    allowed = None
    if query and query.strip():
        allowed = {m.id for m in mock.messages(query, owner=box.email, include_spam_trash=True)}
    summaries = []
    for thread_id, thread in _threads(box).items():
        hits = [m for m in thread if in_folder(m, folder) and (allowed is None or m.id in allowed)]
        if not hits:
            continue
        shown = visible_in_thread(thread, folder) or hits
        summary = thread_summary(box, thread_id, shown)
        summary["last_date"] = max(m.internal_date for m in hits).isoformat()
        summaries.append(summary)
    summaries.sort(key=lambda s: (s["last_date"], s["id"]), reverse=True)
    return summaries


def message_detail(box: Mailbox, message: Message) -> Dict[str, Any]:
    own = address_of(message.sender) == box.email
    return {
        "id": message.id,
        "thread_id": message.thread_id,
        "rfc822_id": message.rfc822_id,
        "in_reply_to": message.in_reply_to,
        "references": list(message.references),
        "from": person(message.sender),
        "to": [person(a) for a in message.to],
        "cc": [person(a) for a in message.cc],
        "bcc": [person(a) for a in message.bcc] if own else [],
        "reply_to": message.reply_to,
        "subject": message.subject,
        "date": message.internal_date.isoformat(),
        "labels": list(message.label_ids),
        "label_names": label_names(box, message.label_ids),
        "unread": message.has_label("UNREAD"),
        "starred": message.has_label("STARRED"),
        "snippet": snippet(message, 140),
        "text": message.text,
        "html": message.html,
        "attachments": [
            {"attachment_id": a.attachment_id, "filename": a.filename, "mimetype": a.mimetype, "size": a.size}
            for a in message.attachments
        ],
        "headers": dict(message.extra_headers),
    }


def owner_of(mock: MockGmail, message: Message) -> str:
    """The mailbox a message object lives in (the user's first)."""

    if mock.mailbox().messages.get(message.id) is message:
        return mock.user
    for email, box in mock.store.state.mailboxes.items():
        if box.messages.get(message.id) is message:
            return email
    raise KeyError(message.id)


def plain(value: Any) -> Any:
    """An audit entry (dataclass or pydantic model) as a plain dict."""

    if hasattr(value, "model_dump"):
        return value.model_dump(mode="json")
    if is_dataclass(value) and not isinstance(value, type):
        return asdict(value)
    return dict(vars(value))


# ----------------------------------------------------------------------
# The user acting by hand
# ----------------------------------------------------------------------
def is_user(mock: MockGmail, address: Optional[str]) -> bool:
    return not address or address_of(address) == mock.user


def send_as_user(mock: MockGmail, mail: OutgoingMail, *, thread_hint: Optional[str] = None) -> SendResult:
    return mock.store.send(mail, thread_hint=thread_hint)


def user_compose(
    mock: MockGmail, *, to: Sequence[str], cc: Sequence[str], subject: str, body: str
) -> SendResult:
    box = mock.mailbox()
    text, html = with_signature(body, html_for(body, None), box.signature)
    mail = OutgoingMail(sender=box.from_header, to=list(to), cc=list(cc), subject=subject, text=text, html=html)
    return send_as_user(mock, mail)


def _reply_recipients(target: Message, me: str, reply_all: bool) -> Tuple[List[str], List[str]]:
    if address_of(target.sender) == me:
        to = list(target.to)
    else:
        to = [target.reply_to or target.sender]
    taken = {me, *(address_of(a) for a in to)}
    cc: List[str] = []
    if reply_all:
        for addr in [*target.to, *target.cc]:
            if address_of(addr) not in taken:
                taken.add(address_of(addr))
                cc.append(addr)
    return to, cc


def user_reply(mock: MockGmail, target: Message, *, body: str, reply_all: bool = False) -> SendResult:
    box = mock.mailbox()
    to, cc = _reply_recipients(target, box.email, reply_all)
    mail = reply_mail(target, sender=box.from_header, to=to, cc=cc, text=body, signature=box.signature)
    return send_as_user(mock, mail, thread_hint=target.thread_id)


def user_forward(mock: MockGmail, target: Message, *, to: Sequence[str], body: Optional[str]) -> SendResult:
    box = mock.mailbox()
    with mock.store.mutate():
        mail = forward_mail(
            target,
            sender=box.from_header,
            to=list(to),
            note=body,
            signature=box.signature,
            new_attachment_id=mock.store.new_attachment_id,
        )
        return send_as_user(mock, mail)


__all__ = [
    "SYSTEM_FOLDERS",
    "UnknownFolder",
    "folder_counts",
    "in_folder",
    "is_user",
    "list_folders",
    "list_threads",
    "message_detail",
    "owner_of",
    "plain",
    "resolve_folder",
    "user_compose",
    "user_forward",
    "user_reply",
    "visible_in_thread",
]
