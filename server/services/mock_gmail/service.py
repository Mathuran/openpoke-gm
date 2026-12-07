"""MockGmail: the facade that owns the store, connections, tool execution and simulation."""

from __future__ import annotations

import base64
import json
import mimetypes
import threading
import time
import uuid
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from email.utils import parseaddr
from pathlib import Path
from typing import Any

from ...logging_config import logger
from ...utils.turn_context import current_turn
from .clock import Clock, DurationLike, SystemClock, parse_duration
from .compose import forward_mail, reply_mail
from .query import search
from .records import (
    AUDIT_CAP,
    AUDIT_PREVIEW_CHARS,
    CATEGORY_ALIASES,
    Attachment,
    AuditRecord,
    Connection,
    Mailbox,
    Message,
    WireRecord,
    address_of,
)
from .store import MailStore, OutgoingMail
from .tools import HANDLERS, ToolContext, ToolError, check_user_id, contact_from, validate_arguments

TOOLKIT_SLUG = "gmail"


class MockGmailNotConnectedError(RuntimeError):
    """Raised like the Composio SDK does when a user has no active Gmail connection."""


@dataclass
class AuditEntry:
    at: datetime
    slug: str
    user_id: str
    arguments: dict[str, Any]
    successful: bool
    error: str | None = None
    warnings: list[str] = field(default_factory=list)
    data: Any = None
    id: str = field(default_factory=lambda: "gm_" + uuid.uuid4().hex[:16])
    wall: float = field(default_factory=time.time)
    turn: str | None = field(default_factory=current_turn)

    def to_record(self) -> AuditRecord:
        preview: str | None = None
        if self.data is not None:
            try:
                preview = json.dumps(self.data, default=str)
            except Exception:  # pragma: no cover - defensive
                preview = str(self.data)
            if len(preview) > AUDIT_PREVIEW_CHARS:
                preview = preview[:AUDIT_PREVIEW_CHARS] + "…"
        return AuditRecord(
            id=self.id,
            at=self.at,
            wall=self.wall,
            slug=self.slug,
            user_id=self.user_id,
            arguments=self.arguments,
            successful=self.successful,
            error=self.error,
            warnings=list(self.warnings),
            data_preview=preview,
            turn=self.turn,
        )

    @classmethod
    def from_record(cls, record: AuditRecord) -> AuditEntry:
        """A persisted call, after a restart (only a preview of its result survives)."""

        return cls(
            at=record.at,
            slug=record.slug,
            user_id=record.user_id,
            arguments=dict(record.arguments),
            successful=record.successful,
            error=record.error,
            warnings=list(record.warnings),
            data=None,
            id=record.id,
            wall=record.wall,
            turn=record.turn,
        )


AttachmentSpec = Attachment | dict[str, Any] | tuple
When = datetime | DurationLike | None


class MockGmail:
    """A local, multi-account Gmail that speaks Composio's tool protocol."""

    def __init__(
        self,
        *,
        user_email: str = "me@openpoke.test",
        user_name: str = "OpenPoke Tester",
        clock: Clock | None = None,
        state_path: Path | None = None,
        strict: bool = False,
        auto_connect: bool = True,
        public_url: str = "http://localhost:8001",
    ) -> None:
        self.store = MailStore(clock or SystemClock(), state_path)
        self.strict = strict
        self.auto_connect = auto_connect
        self.public_url = public_url.rstrip("/")
        self.user = self.store.ensure_mailbox(user_email, user_name).email
        # Every tool call this process made, plus the persisted ones from before
        # a restart. The store keeps the last AUDIT_CAP of them on disk.
        self.audit: list[AuditEntry] = [AuditEntry.from_record(r) for r in self.store.state.audit]
        self._audit_lock = threading.Lock()

    # ------------------------------------------------------------------
    # Basics
    # ------------------------------------------------------------------
    @property
    def clock(self) -> Clock:
        return self.store.clock

    def mailbox(self, email: str | None = None) -> Mailbox:
        return self.store.require_mailbox(email or self.user)

    def reset(self, *, keep_connections: bool = True) -> None:
        """Wipe all mail; recreate the user's mailbox."""

        user_box = self.mailbox()
        connections = dict(self.store.state.connections) if keep_connections else {}
        self.store.reset()
        self.store.ensure_mailbox(user_box.email, user_box.display_name, user_box.signature)
        with self.store.mutate() as state:
            state.connections.update(connections)
        with self._audit_lock:
            self.audit.clear()

    def clear_audit(self) -> None:
        """Forget every recorded tool call, in memory and on disk (chat history reset)."""

        with self._audit_lock:
            self.audit.clear()
        with self.store.mutate() as state:
            state.audit.clear()

    def audit_records(self) -> list[AuditRecord]:
        """The persisted audit (last AUDIT_CAP calls), oldest first."""

        with self.store.lock:
            return list(self.store.state.audit)

    def _persist_audit(self, entry: AuditEntry) -> None:
        try:
            record = entry.to_record()
            with self.store.lock:
                audit = self.store.state.audit
                audit.append(record)
                if len(audit) > AUDIT_CAP:
                    del audit[: len(audit) - AUDIT_CAP]
            self.store.save_soon()
        except Exception as exc:  # pragma: no cover - the audit never breaks a tool call
            logger.warning("mock gmail audit persist failed: %s", exc)

    # ------------------------------------------------------------------
    # Connections (Composio connected accounts)
    # ------------------------------------------------------------------
    def link(self, user_id: str, auth_config_id: str | None = None) -> Connection:
        with self.store.mutate() as state:
            if user_id in state.disconnected_user_ids:
                state.disconnected_user_ids.remove(user_id)
            connection = Connection(
                id=self.store.new_connection_id(),
                user_id=user_id,
                mailbox_email=self.user,
                status="ACTIVE" if self.auto_connect else "INITIATED",
                auth_config_id=auth_config_id,
                created_at=self.clock.now(),
            )
            state.connections[connection.id] = connection
            return connection

    def consent_url(self, connection_id: str) -> str:
        return f"{self.public_url}/api/v1/mock-gmail/oauth/consent?connection_id={connection_id}"

    def activate(self, connection_id: str) -> Connection:
        with self.store.mutate() as state:
            connection = state.connections.get(connection_id)
            if connection is None:
                raise KeyError(connection_id)
            connection.status = "ACTIVE"
            return connection

    def connection(self, connection_id: str) -> Connection | None:
        return self.store.state.connections.get(connection_id)

    def connections(
        self, user_ids: Sequence[str] | None = None, statuses: Sequence[str] | None = None
    ) -> list[Connection]:
        if self.auto_connect:
            for user_id in user_ids or []:
                self._auto_connection(user_id)
        wanted_status = {s.upper() for s in statuses or []}
        return [
            c
            for c in self.store.state.connections.values()
            if (not user_ids or c.user_id in user_ids) and (not wanted_status or c.status in wanted_status)
        ]

    def disconnect(self, connection_id: str) -> bool:
        with self.store.mutate() as state:
            connection = state.connections.pop(connection_id, None)
            if connection is None:
                return False
            still_connected = any(c.user_id == connection.user_id for c in state.connections.values())
            if not still_connected and connection.user_id not in state.disconnected_user_ids:
                state.disconnected_user_ids.append(connection.user_id)
            return True

    def _auto_connection(self, user_id: str) -> Connection | None:
        state = self.store.state
        for connection in state.connections.values():
            if connection.user_id == user_id and connection.status == "ACTIVE":
                return connection
        if not self.auto_connect or not user_id or user_id in state.disconnected_user_ids:
            return None
        return self.link(user_id, auth_config_id="mock-auto-connect")

    def mailbox_for_user(self, user_id: str) -> Mailbox:
        connection = self._auto_connection(user_id)
        if connection is None:
            raise MockGmailNotConnectedError(
                f"No connected account found for user ID {user_id} for toolkit {TOOLKIT_SLUG}"
            )
        return self.mailbox(connection.mailbox_email)

    # ------------------------------------------------------------------
    # Tool execution (what MockComposio.tools.execute calls)
    # ------------------------------------------------------------------
    def execute(self, slug: str, user_id: str, arguments: dict[str, Any] | None = None) -> dict[str, Any]:
        arguments = dict(arguments or {})
        box = self.mailbox_for_user(user_id)  # raises like the SDK when not connected
        entry = AuditEntry(at=self.clock.now(), slug=slug, user_id=user_id, arguments=arguments, successful=False)

        try:
            handler = HANDLERS.get(slug)
            if handler is None:
                raise ToolError(f"Tool {slug} is not implemented by the mock Gmail backend")
            check_user_id(box, arguments.get("user_id"))
            prepared, errors, unknown = validate_arguments(slug, arguments)
            if unknown:
                entry.warnings.append(f"Arguments not in Composio's schema: {', '.join(unknown)}")
                if self.strict and [k for k in unknown if k != "user_id"]:
                    errors.append(f"Unknown arguments: {', '.join(unknown)}")
            if errors:
                raise ToolError("Invalid request data provided\n- " + "\n- ".join(errors))
            ctx = ToolContext(store=self.store, mailbox=box)
            data = handler(ctx, prepared)
            entry.warnings.extend(ctx.warnings)
            entry.successful, entry.data = True, data
            envelope = {"data": data, "error": None, "successful": True}
        except ToolError as exc:
            entry.error = str(exc)
            envelope = {"data": {}, "error": str(exc), "successful": False}

        for warning in entry.warnings:
            logger.warning("mock gmail: %s (%s)", warning, slug)
        with self._audit_lock:
            self.audit.append(entry)
        self._persist_audit(entry)
        return envelope

    def calls(self, slug: str | None = None) -> list[AuditEntry]:
        with self._audit_lock:
            return [e for e in self.audit if slug is None or e.slug == slug]

    # ------------------------------------------------------------------
    # Simulating the outside world
    # ------------------------------------------------------------------
    def correspondent(self, address: str, *, signature: str | None = None) -> str:
        """Create (or update) a simulated person with their own mailbox. Returns their address."""

        name, addr = parseaddr(address)
        return self.store.ensure_mailbox(addr, name or None, signature).email

    def add_contact(
        self, address: str, *, phone: str | None = None, organization: str | None = None, owner: str | None = None
    ) -> None:
        box = self.mailbox(owner)
        with self.store.mutate():
            contact = contact_from(
                address, phone=phone, organization=organization, resource_id=self.store._next_counter()
            )
            box.contacts[contact.resource_name] = contact

    def _when(self, at: When) -> datetime:
        if at is None:
            return self.clock.now()
        if isinstance(at, datetime):
            return at
        return self.clock.now() + parse_duration(at)

    def _from_header(self, address: str) -> str:
        box = self.store.mailbox(address)
        name, _ = parseaddr(address)
        if box is not None and not name:
            return box.from_header
        return address

    def _attachments(self, specs: Iterable[AttachmentSpec] | None) -> list[Attachment]:
        result = []
        for spec in specs or []:
            if isinstance(spec, Attachment):
                result.append(spec)
                continue
            if isinstance(spec, tuple):
                spec = {"filename": spec[0], "content": spec[1], **({"mimetype": spec[2]} if len(spec) > 2 else {})}
            content = spec.get("content", b"")
            if isinstance(content, str):
                content = content.encode()
            filename = spec["filename"]
            mimetype = spec.get("mimetype") or mimetypes.guess_type(filename)[0] or "application/octet-stream"
            result.append(
                Attachment(
                    attachment_id=self.store.new_attachment_id(),
                    filename=filename,
                    mimetype=mimetype,
                    size=len(content),
                    data_b64=base64.b64encode(content).decode(),
                )
            )
        return result

    def deliver(
        self,
        *,
        frm: str,
        subject: str,
        text: str | None = None,
        html: str | None = None,
        to: Sequence[str] | None = None,
        cc: Sequence[str] = (),
        bcc: Sequence[str] = (),
        attachments: Iterable[AttachmentSpec] | None = None,
        category: str = "primary",
        labels: Sequence[str] = (),
        unread: bool = True,
        spam: bool = False,
        at: When = None,
        headers: dict[str, str] | None = None,
        in_reply_to: Message | None = None,
    ) -> Message:
        """Mail arrives from `frm` (a correspondent or any outside address). Returns the user's copy."""

        recipients = list(to) if to else [self.mailbox().from_header]
        references: list[str] = []
        if in_reply_to is not None:
            references = [*in_reply_to.references, in_reply_to.rfc822_id]
        mail = OutgoingMail(
            sender=self._from_header(frm),
            to=recipients,
            cc=list(cc),
            bcc=list(bcc),
            subject=subject,
            text=text,
            html=html,
            attachments=self._attachments(attachments),
            in_reply_to=in_reply_to.rfc822_id if in_reply_to is not None else None,
            references=references,
            extra_headers=dict(headers or {}),
        )
        return self._send_inbound(mail, category=category, labels=labels, unread=unread, spam=spam, at=at)

    def _send_inbound(
        self,
        mail: OutgoingMail,
        *,
        category: str = "primary",
        labels: Sequence[str] = (),
        unread: bool = True,
        spam: bool = False,
        at: When = None,
        thread_hint: str | None = None,
    ) -> Message:
        system = [l.upper() for l in labels if l.upper() in self.mailbox().labels]
        user_labels = [l for l in labels if l.upper() not in self.mailbox().labels]
        inbound = ["INBOX", CATEGORY_ALIASES.get(category.lower(), "CATEGORY_PERSONAL"), *system]
        if unread:
            inbound.append("UNREAD")
        if spam:
            inbound.append("SPAM")
        with self.store.mutate():
            result = self.store.send(mail, thread_hint=thread_hint, at=self._when(at), inbound_labels=inbound)
            for copy in result.delivered.values():
                if user_labels:
                    box = self.store.require_mailbox(self._owner_of(copy))
                    for name in user_labels:
                        copy.add_labels(self.store.ensure_user_label(box, name).id)
        copy = result.delivered.get(self.user)
        if copy is None:
            copy = next(iter(result.delivered.values()), None) or result.sent
        if copy is None:
            raise ValueError("Message had no mock recipients")
        return copy

    def _owner_of(self, message: Message) -> str:
        for email, box in self.store.state.mailboxes.items():
            if box.messages.get(message.id) is message:
                return email
        raise KeyError(message.id)

    def _find(self, message_or_id: Message | str, owner: str | None = None) -> Message:
        message_id = message_or_id.id if isinstance(message_or_id, Message) else message_or_id
        box = self.mailbox(owner)
        message = box.messages.get(message_id)
        if message is None:
            thread = box.thread_messages(message_id)  # allow passing a thread id
            if not thread:
                raise KeyError(f"No message or thread {message_id} in {box.email}")
            message = thread[-1]
        return message

    def reply(
        self,
        *,
        as_: str,
        to_message: Message | str,
        text: str | None = None,
        html: str | None = None,
        reply_all: bool = False,
        attachments: Iterable[AttachmentSpec] | None = None,
        at: When = None,
    ) -> Message:
        """A correspondent replies to a message (or the latest message of a thread) in the user's mailbox."""

        target = self._find(to_message)
        correspondent_addr = address_of(as_)
        to = list(target.to) if address_of(target.sender) == correspondent_addr else [target.sender]
        cc = [
            a
            for a in [*target.to, *target.cc]
            if reply_all and address_of(a) not in (correspondent_addr, *map(address_of, to))
        ]

        correspondent_box = self.store.mailbox(correspondent_addr)
        mail = reply_mail(
            target,
            sender=self._from_header(as_),
            to=to,
            cc=cc,
            text=text,
            html=html,
            signature=correspondent_box.signature if correspondent_box else None,
            attachments=self._attachments(attachments),
        )
        hint = None
        if correspondent_box is not None:
            own = next((m for m in correspondent_box.messages.values() if m.rfc822_id == target.rfc822_id), None)
            hint = own.thread_id if own else None
        return self._send_inbound(mail, at=at, thread_hint=hint)

    def forward(
        self,
        *,
        as_: str,
        message: Message | str,
        to: Sequence[str] | None = None,
        note: str | None = None,
        at: When = None,
    ) -> Message:
        """A correspondent forwards a message (from the user's mailbox) to the user, or to `to`."""

        correspondent_box = self.store.mailbox(address_of(as_))
        mail = forward_mail(
            self._find(message),
            sender=self._from_header(as_),
            to=list(to) if to else [self.mailbox().from_header],
            note=note,
            signature=correspondent_box.signature if correspondent_box else None,
            new_attachment_id=self.store.new_attachment_id,
        )
        return self._send_inbound(mail, at=at)

    def mark(
        self,
        message: Message | str,
        *,
        read: bool | None = None,
        starred: bool | None = None,
        important: bool | None = None,
        archived: bool | None = None,
        spam: bool | None = None,
        trash: bool | None = None,
        add_labels: Sequence[str] = (),
        remove_labels: Sequence[str] = (),
        owner: str | None = None,
    ) -> Message:
        """Act on a message as its owner would in the Gmail UI."""

        box = self.mailbox(owner)
        target = self._find(message, owner)
        add: list[str] = []
        remove: list[str] = []
        if read is not None:
            (remove if read else add).append("UNREAD")
        if starred is not None:
            (add if starred else remove).append("STARRED")
        if important is not None:
            (add if important else remove).append("IMPORTANT")
        if archived is not None:
            (remove if archived else add).append("INBOX")
        if spam is not None:
            (add if spam else remove).append("SPAM")
            if spam:
                remove.append("INBOX")
        if trash is not None:
            (add if trash else remove).append("TRASH")
        with self.store.mutate():
            for name in add_labels:
                add.append(name.upper() if name.upper() in box.labels else self.store.ensure_user_label(box, name).id)
            for name in remove_labels:
                label = next((l for l in box.labels.values() if l.name.lower() == name.lower() or l.id == name), None)
                if label:
                    remove.append(label.id)
            return self.store.modify_labels(box, target.id, add=add, remove=remove)

    # ------------------------------------------------------------------
    # Inspection
    # ------------------------------------------------------------------
    def messages(
        self, query: str | None = None, *, owner: str | None = None, include_spam_trash: bool = True
    ) -> list[Message]:
        return search(self.mailbox(owner), query, now=self.clock.now(), include_spam_trash=include_spam_trash)

    def thread(self, thread_id: str, *, owner: str | None = None) -> list[Message]:
        return self.mailbox(owner).thread_messages(thread_id)

    def drafts(self, *, owner: str | None = None) -> list[Message]:
        box = self.mailbox(owner)
        return [box.messages[d.message_id] for d in box.drafts.values()]

    @property
    def wire(self) -> list[WireRecord]:
        return list(self.store.state.wire)

    # ------------------------------------------------------------------
    # Seed data
    # ------------------------------------------------------------------
    def seed_demo(self) -> None:
        """A small realistic mailbox for manual testing (all addresses on .test domains)."""

        alice = self.correspondent("Alice Chen <alice@acme.test>", signature="Alice Chen\nFinance, Acme Corp")
        self.add_contact("Alice Chen <alice@acme.test>", phone="+1 416 555 0134", organization="Acme Corp")
        self.add_contact("Carol Nguyen <carol@partner.test>", organization="Partner Labs")
        me = self.mailbox().from_header

        invoice = self.deliver(
            frm=alice,
            subject="Q4 invoice is overdue",
            text="Hi,\n\nInvoice #4471 for $12,400 was due on the 25th. Could you confirm when payment will go out?\n\nThanks,\nAlice",
            html="<p>Hi,</p><p>Invoice <b>#4471</b> for $12,400 was due on the 25th. Could you confirm when payment will go out?</p><p>Thanks,<br>Alice</p>",
            attachments=[("invoice-4471.pdf", b"%PDF-1.4 mock invoice\n", "application/pdf")],
            labels=["IMPORTANT"],
            at="-2d",
        )
        self.mark(invoice, read=True)
        user_reply = self.store.send(
            OutgoingMail(
                sender=me,
                to=[f"Alice Chen <{alice}>"],
                subject="Re: Q4 invoice is overdue",
                text="Hi Alice, checking with our AP team and will get back to you tomorrow.",
                in_reply_to=invoice.rfc822_id,
                references=[invoice.rfc822_id],
            ),
            thread_hint=invoice.thread_id,
            at=self._when("-1d"),
        ).sent
        assert user_reply is not None
        self.reply(as_=alice, to_message=user_reply, text="Thanks — any update? Our books close Friday.", at="-3h")

        self.deliver(
            frm="Bob Martinez <bob@example.test>",
            subject="Lunch Thursday?",
            text="Hey! Are you free for lunch Thursday at 12:30? Thinking the ramen place on King.\n\nBob",
            at="-5h",
        )
        self.deliver(
            frm="The Weekly Byte <news@weeklybyte.test>",
            subject="This week: 10 tools for faster Python",
            html="<html><body><h1>The Weekly Byte</h1><p>Ten tools that make Python faster, plus a deep dive on async.</p>"
            '<p><a href="https://weeklybyte.test/issue/212?utm_source=email">Read online</a></p>'
            "<footer>Unsubscribe from these emails.</footer></body></html>",
            category="promotions",
            headers={"List-Id": "<weekly.weeklybyte.test>", "List-Unsubscribe": "<https://weeklybyte.test/u>"},
            at="-1d",
        )
        self.deliver(
            frm="Code Host <notifications@codehost.test>",
            subject="[openpoke] CI failed on main",
            text="The workflow 'tests' failed on commit 5b5f635.\nView the run: https://codehost.test/openpoke/actions/1",
            category="updates",
            at="-30m",
        )
        self.deliver(
            frm="Prize Center <winner@lottery-prizes.test>",
            subject="You have WON $1,000,000!!!",
            text="Click here to claim your prize now.",
            spam=True,
            at="-6h",
        )
        reminder = self.deliver(
            frm="Smile Dental <reminders@clinic.test>",
            subject="Appointment reminder: Dec 10, 9:00 AM",
            text="This is a reminder of your dental cleaning on Dec 10 at 9:00 AM. Reply C to confirm.",
            category="updates",
            at="-2d",
        )
        self.mark(reminder, read=True)


__all__ = ["AuditEntry", "MockGmail", "MockGmailNotConnectedError"]
