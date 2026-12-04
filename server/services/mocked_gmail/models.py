"""Data model for the mock Gmail backend (mirrors Gmail's own semantics)."""

from __future__ import annotations

import re
from datetime import datetime
from email.utils import formataddr, getaddresses, parseaddr
from typing import Any, Dict, List, Optional

from pydantic import BaseModel, Field

# System labels Gmail creates for every mailbox.
SYSTEM_LABELS: Dict[str, str] = {
    "INBOX": "INBOX",
    "SENT": "SENT",
    "DRAFT": "DRAFT",
    "SPAM": "SPAM",
    "TRASH": "TRASH",
    "UNREAD": "UNREAD",
    "STARRED": "STARRED",
    "IMPORTANT": "IMPORTANT",
    "CHAT": "CHAT",
    "CATEGORY_PERSONAL": "CATEGORY_PERSONAL",
    "CATEGORY_SOCIAL": "CATEGORY_SOCIAL",
    "CATEGORY_PROMOTIONS": "CATEGORY_PROMOTIONS",
    "CATEGORY_UPDATES": "CATEGORY_UPDATES",
    "CATEGORY_FORUMS": "CATEGORY_FORUMS",
}

CATEGORY_ALIASES: Dict[str, str] = {
    "primary": "CATEGORY_PERSONAL",
    "personal": "CATEGORY_PERSONAL",
    "social": "CATEGORY_SOCIAL",
    "promotions": "CATEGORY_PROMOTIONS",
    "updates": "CATEGORY_UPDATES",
    "forums": "CATEGORY_FORUMS",
}

_SUBJECT_PREFIX_RE = re.compile(r"^\s*((re|fwd?|aw|wg)\s*(\[\d+\])?\s*:\s*)+", re.IGNORECASE)


def normalize_subject(subject: Optional[str]) -> str:
    """Strip Re:/Fwd: prefixes and collapse whitespace (Gmail's threading key)."""

    stripped = _SUBJECT_PREFIX_RE.sub("", subject or "")
    return re.sub(r"\s+", " ", stripped).strip().lower()


def address_of(value: str) -> str:
    """Return the bare, lower-cased address from 'Name <addr>' or 'addr'."""

    return parseaddr(value or "")[1].strip().lower()


def split_addresses(values: Optional[List[str]]) -> List[str]:
    """Expand a list that may contain comma-separated header values into single entries."""

    result: List[str] = []
    for name, addr in getaddresses([v for v in (values or []) if v]):
        if addr:
            result.append(formataddr((name, addr)) if name else addr)
    return result


class Attachment(BaseModel):
    attachment_id: str
    filename: str
    mimetype: str = "application/octet-stream"
    size: int = 0
    data_b64: Optional[str] = None  # standard base64 of the content, if we have it
    s3key: Optional[str] = None  # Composio upload reference, when created through a tool


class Message(BaseModel):
    id: str
    thread_id: str
    rfc822_id: str
    sender: str
    to: List[str] = Field(default_factory=list)
    cc: List[str] = Field(default_factory=list)
    bcc: List[str] = Field(default_factory=list)
    reply_to: Optional[str] = None
    subject: str = ""
    text: Optional[str] = None
    html: Optional[str] = None
    attachments: List[Attachment] = Field(default_factory=list)
    label_ids: List[str] = Field(default_factory=list)
    internal_date: datetime
    in_reply_to: Optional[str] = None
    references: List[str] = Field(default_factory=list)
    extra_headers: Dict[str, str] = Field(default_factory=dict)
    history_id: int = 0

    def has_label(self, label_id: str) -> bool:
        return label_id in self.label_ids

    def add_labels(self, *label_ids: str) -> None:
        for label_id in label_ids:
            if label_id not in self.label_ids:
                self.label_ids.append(label_id)

    def remove_labels(self, *label_ids: str) -> None:
        self.label_ids = [lid for lid in self.label_ids if lid not in label_ids]

    def recipients(self) -> List[str]:
        return [*self.to, *self.cc, *self.bcc]


class Draft(BaseModel):
    id: str
    message_id: str


class Label(BaseModel):
    id: str
    name: str
    type: str = "user"  # "system" | "user"


class Contact(BaseModel):
    resource_name: str
    display_name: str
    given_name: Optional[str] = None
    family_name: Optional[str] = None
    emails: List[str] = Field(default_factory=list)
    phones: List[str] = Field(default_factory=list)
    organization: Optional[str] = None


class Mailbox(BaseModel):
    email: str
    display_name: str = ""
    signature: Optional[str] = None
    messages: Dict[str, Message] = Field(default_factory=dict)
    drafts: Dict[str, Draft] = Field(default_factory=dict)
    labels: Dict[str, Label] = Field(default_factory=dict)
    contacts: Dict[str, Contact] = Field(default_factory=dict)
    history_id: int = 1000

    @property
    def from_header(self) -> str:
        return formataddr((self.display_name, self.email)) if self.display_name else self.email

    def thread_messages(self, thread_id: str) -> List[Message]:
        msgs = [m for m in self.messages.values() if m.thread_id == thread_id]
        return sorted(msgs, key=lambda m: (m.internal_date, m.id))


class Connection(BaseModel):
    id: str
    user_id: str
    mailbox_email: str
    status: str = "INITIATED"  # INITIATED -> ACTIVE; deleted connections are removed
    auth_config_id: Optional[str] = None
    created_at: datetime


class WireRecord(BaseModel):
    """A copy of mail that 'left' the mock system (recipient has no mock mailbox)."""

    rfc822_id: str
    sender: str
    recipients: List[str]
    subject: str
    text: Optional[str] = None
    html: Optional[str] = None
    attachment_filenames: List[str] = Field(default_factory=list)
    sent_at: datetime


AUDIT_CAP = 2_000  # persisted audit records kept in the store (oldest dropped first)
AUDIT_PREVIEW_CHARS = 4_000  # tool result kept per persisted record


class AuditRecord(BaseModel):
    """One tool call against the mock, as persisted (the live ``AuditEntry`` keeps the full result)."""

    id: str
    at: datetime  # mock clock (may be simulated)
    wall: float = 0.0  # real time.time(), for ordering against other logs
    slug: str
    user_id: str
    arguments: Dict[str, Any] = Field(default_factory=dict)
    successful: bool = False
    error: Optional[str] = None
    warnings: List[str] = Field(default_factory=list)
    data_preview: Optional[str] = None
    turn: Optional[str] = None  # talker turn the call ran under, when known


class StoreState(BaseModel):
    mailboxes: Dict[str, Mailbox] = Field(default_factory=dict)
    connections: Dict[str, Connection] = Field(default_factory=dict)
    disconnected_user_ids: List[str] = Field(default_factory=list)
    wire: List[WireRecord] = Field(default_factory=list)
    audit: List[AuditRecord] = Field(default_factory=list)
    counter: int = 0


__all__ = [
    "AUDIT_CAP",
    "Attachment",
    "AuditRecord",
    "CATEGORY_ALIASES",
    "Connection",
    "Contact",
    "Draft",
    "Label",
    "Mailbox",
    "Message",
    "StoreState",
    "SYSTEM_LABELS",
    "WireRecord",
    "address_of",
    "normalize_subject",
    "split_addresses",
]
