"""In-memory, multi-account mail store with Gmail threading and delivery semantics."""

from __future__ import annotations

import json
import os
import threading
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Dict, Iterator, List, Optional, Sequence

from ...logging_config import logger
from .clock import Clock, SystemClock
from .models import (
    SYSTEM_LABELS,
    Attachment,
    Draft,
    Label,
    Mailbox,
    Message,
    StoreState,
    WireRecord,
    address_of,
    normalize_subject,
    split_addresses,
)

MESSAGE_ID_DOMAIN = "mail.gmail.mock"


@dataclass
class OutgoingMail:
    """Fields for a message about to be sent or saved as a draft."""

    sender: str
    to: List[str] = field(default_factory=list)
    cc: List[str] = field(default_factory=list)
    bcc: List[str] = field(default_factory=list)
    subject: str = ""
    text: Optional[str] = None
    html: Optional[str] = None
    attachments: List[Attachment] = field(default_factory=list)
    reply_to: Optional[str] = None
    in_reply_to: Optional[str] = None
    references: List[str] = field(default_factory=list)
    extra_headers: Dict[str, str] = field(default_factory=dict)

    @classmethod
    def from_message(cls, message: Message) -> "OutgoingMail":
        """Re-send an existing message (e.g. a draft) with the same headers and content."""

        return cls(
            sender=message.sender,
            to=list(message.to),
            cc=list(message.cc),
            bcc=list(message.bcc),
            subject=message.subject,
            text=message.text,
            html=message.html,
            attachments=list(message.attachments),
            reply_to=message.reply_to,
            in_reply_to=message.in_reply_to,
            references=list(message.references),
            extra_headers=dict(message.extra_headers),
        )


@dataclass
class SendResult:
    sent: Optional[Message]  # sender's SENT copy (None when the sender has no mock mailbox)
    delivered: Dict[str, Message]  # recipient address -> inbound copy in that mailbox
    wire: Optional[WireRecord]  # recipients outside the mock system


class MailStore:
    """Holds every mock mailbox. All public methods are thread-safe."""

    def __init__(self, clock: Optional[Clock] = None, path: Optional[Path] = None) -> None:
        self.clock = clock or SystemClock()
        self.path = path
        self.lock = threading.RLock()
        self.state = StoreState()
        self._save_timer: Optional[threading.Timer] = None
        if path is not None:
            self._load()

    # ------------------------------------------------------------------
    # Persistence
    # ------------------------------------------------------------------
    @contextmanager
    def mutate(self) -> Iterator[StoreState]:
        """Hold the lock for a change, then persist the new state."""

        with self.lock:
            yield self.state
            self.save()

    def save_soon(self, delay: float = 1.0) -> None:
        """Persist within ``delay`` seconds; bursts of calls share one write.

        For changes that do not go through ``mutate`` (the audit of read-only
        tool calls), so a busy agent does not rewrite the whole state per call.
        """

        if self.path is None:
            return
        with self.lock:
            if self._save_timer is not None:
                return
            timer = threading.Timer(delay, self._flush_soon)
            timer.daemon = True
            self._save_timer = timer
        timer.start()

    def _flush_soon(self) -> None:
        with self.lock:
            self._save_timer = None
        self.save()

    def save(self) -> None:
        if self.path is None:
            return
        with self.lock:
            try:
                self.path.parent.mkdir(parents=True, exist_ok=True)
                tmp = self.path.with_suffix(self.path.suffix + ".tmp")
                tmp.write_text(self.state.model_dump_json(), encoding="utf-8")
                os.replace(tmp, self.path)
            except Exception as exc:  # pragma: no cover - defensive
                logger.warning("Failed to persist mock Gmail state", extra={"path": str(self.path), "error": str(exc)})

    def _load(self) -> None:
        assert self.path is not None
        try:
            raw = self.path.read_text(encoding="utf-8")
        except FileNotFoundError:
            return
        try:
            self.state = StoreState.model_validate(json.loads(raw))
        except Exception as exc:  # pragma: no cover - defensive
            logger.warning("Mock Gmail state unreadable; starting empty", extra={"path": str(self.path), "error": str(exc)})
            self.state = StoreState()

    def reset(self) -> None:
        with self.mutate():
            self.state = StoreState()

    def snapshot(self) -> str:
        with self.lock:
            return self.state.model_dump_json()

    def restore(self, snapshot: str) -> None:
        with self.mutate():
            self.state = StoreState.model_validate_json(snapshot)

    # ------------------------------------------------------------------
    # Identifiers (Gmail-shaped and deterministic for a given clock)
    # ------------------------------------------------------------------
    def _next_counter(self) -> int:
        self.state.counter += 1
        return self.state.counter

    def new_message_id(self, at: Optional[datetime] = None) -> str:
        """16 hex chars, increasing with time, like real Gmail message ids."""

        moment = at or self.clock.now()
        millis = int(moment.timestamp() * 1000)
        return format((millis << 20) | (self._next_counter() & 0xFFFFF), "x").rjust(16, "0")

    def new_draft_id(self) -> str:
        return f"r{7_000_000_000_000_000_000 + self._next_counter()}"

    def new_attachment_id(self) -> str:
        return f"ANGjdJ_mock{self._next_counter():010d}"

    def new_rfc822_id(self) -> str:
        return f"<CAMOCK{self._next_counter():012d}@{MESSAGE_ID_DOMAIN}>"

    def new_connection_id(self) -> str:
        return f"ca_mock{self._next_counter():08d}"

    # ------------------------------------------------------------------
    # Mailboxes
    # ------------------------------------------------------------------
    def mailbox(self, email: str) -> Optional[Mailbox]:
        return self.state.mailboxes.get(address_of(email) or email.lower())

    def require_mailbox(self, email: str) -> Mailbox:
        box = self.mailbox(email)
        if box is None:
            raise KeyError(f"No mock mailbox for {email}")
        return box

    def ensure_mailbox(
        self,
        email: str,
        display_name: Optional[str] = None,
        signature: Optional[str] = None,
    ) -> Mailbox:
        key = address_of(email) or email.lower()
        with self.mutate():
            box = self.state.mailboxes.get(key)
            if box is None:
                box = Mailbox(email=key, display_name=display_name or "")
                for label_id in SYSTEM_LABELS:
                    box.labels[label_id] = Label(id=label_id, name=label_id, type="system")
                self.state.mailboxes[key] = box
            if display_name is not None:
                box.display_name = display_name
            if signature is not None:
                box.signature = signature
            return box

    def ensure_user_label(self, box: Mailbox, name: str) -> Label:
        for label in box.labels.values():
            if label.name.lower() == name.lower():
                return label
        label_id = f"Label_{self._next_counter()}"
        label = Label(id=label_id, name=name, type="user")
        box.labels[label_id] = label
        return label

    # ------------------------------------------------------------------
    # Messages & threading
    # ------------------------------------------------------------------
    def _bump_history(self, box: Mailbox) -> int:
        box.history_id += 1
        return box.history_id

    def _thread_for(self, box: Mailbox, message: Message, thread_hint: Optional[str]) -> str:
        """Gmail rule: join a thread only if it is referenced AND the subject matches."""

        subject_key = normalize_subject(message.subject)
        if thread_hint:
            thread = box.thread_messages(thread_hint)
            if thread and normalize_subject(thread[0].subject) == subject_key:
                return thread_hint
        referenced = [r for r in [*message.references, message.in_reply_to] if r]
        if referenced:
            by_rfc = {m.rfc822_id: m for m in box.messages.values()}
            for ref in reversed(referenced):
                parent = by_rfc.get(ref)
                if parent and normalize_subject(parent.subject) == subject_key:
                    return parent.thread_id
        return message.id

    def _insert(self, box: Mailbox, message: Message, thread_hint: Optional[str] = None) -> Message:
        message.thread_id = self._thread_for(box, message, thread_hint)
        message.history_id = self._bump_history(box)
        box.messages[message.id] = message
        return message

    def _build(self, mail: OutgoingMail, *, at: datetime, rfc822_id: str, labels: Sequence[str], keep_bcc: bool) -> Message:
        message_id = self.new_message_id(at)
        return Message(
            id=message_id,
            thread_id=message_id,
            rfc822_id=rfc822_id,
            sender=mail.sender,
            to=split_addresses(mail.to),
            cc=split_addresses(mail.cc),
            bcc=split_addresses(mail.bcc) if keep_bcc else [],
            reply_to=mail.reply_to,
            subject=mail.subject,
            text=mail.text,
            html=mail.html,
            attachments=[a.model_copy() for a in mail.attachments],
            label_ids=list(labels),
            internal_date=at,
            in_reply_to=mail.in_reply_to,
            references=list(mail.references),
            extra_headers=dict(mail.extra_headers),
        )

    def save_draft(self, owner: Mailbox, mail: OutgoingMail, *, thread_hint: Optional[str] = None) -> Draft:
        with self.mutate():
            at = self.clock.now()
            message = self._build(mail, at=at, rfc822_id=self.new_rfc822_id(), labels=["DRAFT"], keep_bcc=True)
            self._insert(owner, message, thread_hint)
            draft = Draft(id=self.new_draft_id(), message_id=message.id)
            owner.drafts[draft.id] = draft
            return draft

    def replace_draft(self, owner: Mailbox, draft_id: str, mail: OutgoingMail, thread_id: Optional[str] = None) -> Draft:
        """Give an existing draft new content. The draft id stays; its message id changes."""

        with self.mutate():
            draft = owner.drafts[draft_id]
            old = owner.messages.pop(draft.message_id)
            message = self._build(mail, at=self.clock.now(), rfc822_id=old.rfc822_id, labels=["DRAFT"], keep_bcc=True)
            if not thread_id:  # a new conversation, as Composio's rewrite of the draft does
                message.references, message.in_reply_to = [], None
            self._insert(owner, message, thread_id)
            draft.message_id = message.id
            return draft

    def delete_draft(self, owner: Mailbox, draft_id: str) -> bool:
        with self.mutate():
            draft = owner.drafts.pop(draft_id, None)
            if draft is None:
                return False
            owner.messages.pop(draft.message_id, None)
            self._bump_history(owner)
            return True

    def send(
        self,
        mail: OutgoingMail,
        *,
        thread_hint: Optional[str] = None,
        at: Optional[datetime] = None,
        inbound_labels: Sequence[str] = ("INBOX", "UNREAD", "CATEGORY_PERSONAL"),
        replace_message_id: Optional[str] = None,
    ) -> SendResult:
        """Send mail: SENT copy for the sender, inbound copies for mock recipients, wire for the rest."""

        with self.mutate():
            when = at or self.clock.now()
            rfc822_id = self.new_rfc822_id()
            sender_box = self.mailbox(mail.sender)

            sent: Optional[Message] = None
            if sender_box is not None:
                if replace_message_id:
                    sender_box.messages.pop(replace_message_id, None)
                sent = self._build(mail, at=when, rfc822_id=rfc822_id, labels=["SENT"], keep_bcc=True)
                self._insert(sender_box, sent, thread_hint)

            delivered: Dict[str, Message] = {}
            external: List[str] = []
            seen: set[str] = set()
            for raw in [*mail.to, *mail.cc, *mail.bcc]:
                for recipient in split_addresses([raw]):
                    addr = address_of(recipient)
                    if not addr or addr in seen:
                        continue
                    seen.add(addr)
                    box = self.mailbox(addr)
                    if box is None:
                        external.append(recipient)
                        continue
                    if sender_box is not None and box.email == sender_box.email and sent is not None:
                        sent.add_labels("INBOX")  # mail to yourself lands in your inbox once
                        delivered[addr] = sent
                        continue
                    copy = self._build(mail, at=when, rfc822_id=rfc822_id, labels=inbound_labels, keep_bcc=False)
                    if "SPAM" in copy.label_ids:
                        copy.remove_labels("INBOX")
                    delivered[addr] = self._insert(box, copy)

            wire: Optional[WireRecord] = None
            if external:
                wire = WireRecord(
                    rfc822_id=rfc822_id,
                    sender=mail.sender,
                    recipients=external,
                    subject=mail.subject,
                    text=mail.text,
                    html=mail.html,
                    attachment_filenames=[a.filename for a in mail.attachments],
                    sent_at=when,
                )
                self.state.wire.append(wire)
            return SendResult(sent=sent, delivered=delivered, wire=wire)

    def modify_labels(self, box: Mailbox, message_id: str, add: Sequence[str] = (), remove: Sequence[str] = ()) -> Message:
        with self.mutate():
            message = box.messages.get(message_id)
            if message is None:
                raise KeyError(message_id)
            message.add_labels(*add)
            message.remove_labels(*remove)
            message.history_id = self._bump_history(box)
            return message


__all__ = ["MailStore", "OutgoingMail", "SendResult", "MESSAGE_ID_DOMAIN"]
