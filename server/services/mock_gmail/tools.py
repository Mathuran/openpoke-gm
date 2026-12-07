"""Composio Gmail tool handlers backed by the mock MailStore.

Every handler receives arguments that already passed validation against the
snapshotted Composio input schema (see `schemas/`), and returns the `data`
section of Composio's `{"data", "error", "successful"}` envelope.
"""

from __future__ import annotations

import base64
import hashlib
import json
import zlib
from collections.abc import Callable
from dataclasses import dataclass, field
from email.utils import getaddresses, parseaddr
from functools import cache
from pathlib import Path
from typing import Any

from jsonschema import validators

from .compose import forward_mail, reply_mail, with_signature
from .mime import composio_message_body, display_url, gmail_message_ref, text_to_html
from .query import search, unknown_operators
from .records import Attachment, Contact, Mailbox, Message
from .store import MailStore, OutgoingMail

SCHEMA_DIR = Path(__file__).resolve().parent / "schemas"
NOT_FOUND = "Requested entity was not found."


class ToolError(Exception):
    """A failure Composio would report as `successful: false`."""


@dataclass
class ToolContext:
    store: MailStore
    mailbox: Mailbox
    warnings: list[str] = field(default_factory=list)


Handler = Callable[[ToolContext, dict[str, Any]], dict[str, Any]]


# ----------------------------------------------------------------------
# Schema validation
# ----------------------------------------------------------------------
@cache
def load_schema(slug: str) -> dict[str, Any]:
    path = SCHEMA_DIR / f"{slug}.json"
    return json.loads(path.read_text(encoding="utf-8"))


def validate_arguments(slug: str, arguments: dict[str, Any]) -> tuple[dict[str, Any], list[str], list[str]]:
    """Return (arguments with schema defaults applied, errors, unknown keys)."""

    schema = load_schema(slug)["input_schema"]
    properties = schema.get("properties", {})
    # OpenPoke's execute_gmail_tool adds user_id to every call; Composio ignores it where unused.
    unknown = sorted(k for k in arguments if k not in properties and k != "user_id")
    known = {k: v for k, v in arguments.items() if k in properties}

    errors: list[str] = []
    missing = [k for k in schema.get("required", []) if k not in known]
    if missing:
        errors.append(f"Following fields are missing: {set(missing)}")
    validator_cls = validators.validator_for(schema)
    validator = validator_cls(schema)
    for error in sorted(validator.iter_errors(known), key=lambda e: list(e.path)):
        if error.validator == "required":
            continue  # reported above, in Composio's wording
        location = ".".join(str(p) for p in error.path) or "<root>"
        errors.append(f"{location}: {error.message}")

    with_defaults = dict(known)
    for name, prop in properties.items():
        if name not in with_defaults and "default" in prop:
            with_defaults[name] = prop["default"]
    return with_defaults, errors, unknown


# ----------------------------------------------------------------------
# Helpers
# ----------------------------------------------------------------------
def check_user_id(mailbox: Mailbox, user_id: str | None) -> None:
    """Gmail's `user_id` must be 'me' or the mailbox's own address."""

    if (user_id or "me").strip().lower() not in ("me", mailbox.email):
        raise ToolError(f"Delegation denied for {mailbox.email}")


def _valid_address(value: str) -> bool:
    _, addr = parseaddr(value or "")
    return "@" in addr and "." in addr.split("@", 1)[1]


def _recipients(ctx: ToolContext, values: list[str], field_name: str) -> list[str]:
    result = []
    for value in values or []:
        if not value:
            continue
        if value.strip().lower() == "me":
            result.append(ctx.mailbox.email)
            continue
        if not _valid_address(value):
            raise ToolError(f"Invalid email address in {field_name}: {value!r}")
        result.append(value.strip())
    return result


def _addressees(ctx: ToolContext, args: dict[str, Any], *to_fields: str) -> tuple[list[str], list[str], list[str]]:
    """(to, cc, bcc) from the given 'To' argument names plus `cc`/`bcc`, validated."""

    to: list[str] = []
    for name in to_fields:
        value = args.get(name)
        to += _recipients(ctx, [value] if isinstance(value, str) else value or [], name)
    cc = _recipients(ctx, args.get("cc") or [], "cc")
    bcc = _recipients(ctx, args.get("bcc") or [], "bcc")
    return to, cc, bcc


def _signature(ctx: ToolContext, args: dict[str, Any]) -> str | None:
    return ctx.mailbox.signature if args.get("include_signature", True) else None


def _attachments(ctx: ToolContext, raw: Any) -> list[Attachment]:
    items = raw if isinstance(raw, list) else [raw] if isinstance(raw, dict) else []
    return [
        Attachment(
            attachment_id=ctx.store.new_attachment_id(),
            filename=item.get("name") or "attachment",
            mimetype=item.get("mimetype") or "application/octet-stream",
            s3key=item.get("s3key"),
        )
        for item in items
    ]


def _body(args: dict[str, Any], key: str) -> tuple[str | None, str | None]:
    body = args.get(key)
    if body is None:
        return None, None
    if args.get("is_html"):
        return None, body
    return body, text_to_html(body)


def _latest_delivered(box: Mailbox, thread_id: str) -> Message | None:
    delivered = [m for m in box.thread_messages(thread_id) if not m.has_label("DRAFT")]
    return delivered[-1] if delivered else None


def _encode_token(offset: int, key: str) -> str:
    raw = json.dumps({"o": offset, "k": key}).encode()
    return base64.urlsafe_b64encode(raw).decode().rstrip("=")


def _decode_token(token: str | None, key: str) -> int:
    if not token:
        return 0
    try:
        padded = token + "=" * (-len(token) % 4)
        payload = json.loads(base64.urlsafe_b64decode(padded))
        if payload.get("k") != key:
            raise ValueError("token/query mismatch")
        return int(payload["o"])
    except Exception as exc:
        raise ToolError(f"Invalid pageToken: {token!r}") from exc


def _paginate(items: list[Any], token: str | None, key: str, page_size: int) -> tuple[list[Any], str | None]:
    offset = _decode_token(token, key)
    page = items[offset : offset + page_size]
    next_offset = offset + page_size
    return page, (_encode_token(next_offset, key) if next_offset < len(items) else None)


def _key(*parts: Any) -> str:
    return hashlib.sha1(json.dumps(parts, sort_keys=True, default=str).encode(), usedforsecurity=False).hexdigest()[:12]


# ----------------------------------------------------------------------
# Profile & search
# ----------------------------------------------------------------------
def get_profile(ctx: ToolContext, args: dict[str, Any]) -> dict[str, Any]:
    box = ctx.mailbox
    return {
        "emailAddress": box.email,
        "messagesTotal": len(box.messages),
        "threadsTotal": len({m.thread_id for m in box.messages.values()}),
        "historyId": str(box.history_id),
        "display_url": "https://mail.google.com/mail/u/0/#inbox",
    }


def fetch_emails(ctx: ToolContext, args: dict[str, Any]) -> dict[str, Any]:
    query = args.get("query")
    for op in unknown_operators(query):
        ctx.warnings.append(f"Unknown search operator treated as text: {op}:")
    label_ids = args.get("label_ids") or []
    results = search(
        ctx.mailbox,
        query,
        now=ctx.store.clock.now(),
        label_ids=label_ids,
        include_spam_trash=bool(args.get("include_spam_trash")),
    )
    key = _key("fetch", query, label_ids, bool(args.get("include_spam_trash")))
    page, next_token = _paginate(results, args.get("page_token"), key, int(args.get("max_results") or 1))

    if args.get("ids_only"):
        messages = [{"messageId": m.id, "threadId": m.thread_id} for m in page]
    else:
        messages = [
            composio_message_body(
                m,
                include_payload=bool(args.get("include_payload", True)),
                verbose=bool(args.get("verbose", True)),
            )
            for m in page
        ]
    return {
        "messages": messages,
        "nextPageToken": next_token or "",
        "resultSizeEstimate": len(results),
    }


# ----------------------------------------------------------------------
# Drafts
# ----------------------------------------------------------------------
def create_email_draft(ctx: ToolContext, args: dict[str, Any]) -> dict[str, Any]:
    box = ctx.mailbox
    to, cc, bcc = _addressees(ctx, args, "recipient_email", "extra_recipients")
    text, html = _body(args, "body")
    attachments = _attachments(ctx, args.get("attachment"))

    thread_id = args.get("thread_id")
    parent = _latest_delivered(box, thread_id) if thread_id else None
    if parent is not None:
        mail = reply_mail(
            parent,
            sender=box.from_header,
            to=to,
            cc=cc,
            bcc=bcc,
            text=text,
            html=html,
            subject=args.get("subject") or None,
            signature=_signature(ctx, args),
            attachments=attachments,
            tz_label=args.get("timezone") or "UTC",
        )
    else:
        if thread_id:
            ctx.warnings.append(f"thread_id {thread_id} not found; draft created as a new thread")
        text, html = with_signature(text, html, _signature(ctx, args))
        mail = OutgoingMail(
            sender=box.from_header,
            to=to,
            cc=cc,
            bcc=bcc,
            subject=args.get("subject") or "",
            text=text,
            html=html,
            attachments=attachments,
        )
    draft = ctx.store.save_draft(box, mail, thread_hint=thread_id if parent is not None else None)
    return _draft_response(draft.id, box.messages[draft.message_id], gmail_message_ref)


def _require_draft(box, draft_id: str):
    draft = box.drafts.get(draft_id)
    if draft is None:
        raise ToolError(NOT_FOUND)
    return draft


def _draft_response(draft_id: str, message, render) -> dict[str, Any]:
    """``render`` shapes the message; its display_url belongs beside it, not inside."""

    body = render(message)
    body.pop("display_url", None)
    return {"id": draft_id, "message": body, "display_url": display_url(message)}


def update_draft(ctx: ToolContext, args: dict[str, Any]) -> dict[str, Any]:
    """Replace what is given; recipients, subject, body and attachments left out are kept.

    As on real Gmail, the draft stays in its conversation only if ``thread_id`` is given.
    """

    box = ctx.mailbox
    draft = _require_draft(box, args["draft_id"])
    mail = OutgoingMail.from_message(box.messages[draft.message_id])
    to, cc, bcc = _addressees(ctx, args, "recipient_email", "extra_recipients")
    mail.to, mail.cc, mail.bcc = to or mail.to, cc or mail.cc, bcc or mail.bcc
    mail.subject = args.get("subject") or mail.subject
    if args.get("body") is not None:
        text, html = _body(args, "body")
        mail.text, mail.html = with_signature(text, html, _signature(ctx, args))
    if args.get("attachment"):
        mail.attachments = _attachments(ctx, args.get("attachment"))
    message = box.messages[ctx.store.replace_draft(box, draft.id, mail, args.get("thread_id")).message_id]
    return _draft_response(draft.id, message, gmail_message_ref)


def get_draft(ctx: ToolContext, args: dict[str, Any]) -> dict[str, Any]:
    box = ctx.mailbox
    draft = _require_draft(box, args["draft_id"])
    return _draft_response(draft.id, box.messages[draft.message_id], composio_message_body)


def send_draft(ctx: ToolContext, args: dict[str, Any]) -> dict[str, Any]:
    box = ctx.mailbox
    with ctx.store.mutate():
        draft = _require_draft(box, args["draft_id"])
        message = box.messages[draft.message_id]
        if not message.recipients():
            raise ToolError("Draft has no recipients (To, Cc, or Bcc); add recipients before sending.")
        result = ctx.store.send(
            OutgoingMail.from_message(message), thread_hint=message.thread_id, replace_message_id=message.id
        )
        box.drafts.pop(draft.id, None)
    assert result.sent is not None
    return gmail_message_ref(result.sent)


def delete_draft(ctx: ToolContext, args: dict[str, Any]) -> dict[str, Any]:
    if not ctx.store.delete_draft(ctx.mailbox, args["draft_id"]):
        raise ToolError(NOT_FOUND)
    return {"success": True}


def list_drafts(ctx: ToolContext, args: dict[str, Any]) -> dict[str, Any]:
    box = ctx.mailbox
    drafts = sorted(
        box.drafts.values(),
        key=lambda d: (box.messages[d.message_id].internal_date, d.id),
        reverse=True,
    )
    page, next_token = _paginate(drafts, args.get("page_token"), _key("drafts"), int(args.get("max_results") or 1))
    entries = []
    for draft in page:
        message = box.messages[draft.message_id]
        if args.get("verbose"):
            body = composio_message_body(message)
            body.pop("display_url", None)
            entries.append({"id": draft.id, "message": body})
        else:
            entries.append({"id": draft.id, "message": {"id": message.id, "threadId": message.thread_id}})
    data: dict[str, Any] = {"drafts": entries, "display_url": "https://mail.google.com/mail/u/0/#drafts"}
    if next_token:
        data["next_page_token"] = next_token
    return data


# ----------------------------------------------------------------------
# Reply & forward
# ----------------------------------------------------------------------
def reply_to_thread(ctx: ToolContext, args: dict[str, Any]) -> dict[str, Any]:
    box = ctx.mailbox
    thread_id = args["thread_id"]
    for prefix in ("msg-f:", "thread-f:"):
        if thread_id.startswith(prefix):
            thread_id = thread_id[len(prefix) :]
    parent = _latest_delivered(box, thread_id)
    if parent is None:
        raise ToolError(f"Thread not found: {thread_id}")

    to, cc, bcc = _addressees(ctx, args, "recipient_email", "extra_recipients")
    if not (to or cc or bcc):
        raise ToolError("At least one of recipient_email, cc, or bcc must be provided.")

    text, html = _body(args, "message_body")
    mail = reply_mail(
        parent,
        sender=box.from_header,
        to=to,
        cc=cc,
        bcc=bcc,
        text=text,
        html=html,
        signature=_signature(ctx, args),
        attachments=_attachments(ctx, args.get("attachment")),
        tz_label=args.get("timezone") or "UTC",
    )
    result = ctx.store.send(mail, thread_hint=thread_id)
    assert result.sent is not None
    return gmail_message_ref(result.sent)


def forward_message(ctx: ToolContext, args: dict[str, Any]) -> dict[str, Any]:
    box = ctx.mailbox
    original = box.messages.get(args["message_id"])
    if original is None:
        raise ToolError(NOT_FOUND)
    to, cc, bcc = _addressees(ctx, args, "recipients")
    mail = forward_mail(
        original,
        sender=box.from_header,
        to=to,
        cc=cc,
        bcc=bcc,
        note=args.get("additional_text"),
        signature=_signature(ctx, args),
        new_attachment_id=ctx.store.new_attachment_id,
    )
    result = ctx.store.send(mail)
    assert result.sent is not None
    return gmail_message_ref(result.sent)


# ----------------------------------------------------------------------
# Contacts (Google People API shapes)
# ----------------------------------------------------------------------
_OTHER_CONTACT_FIELDS = {"emailAddresses", "metadata", "names", "phoneNumbers"}


def _person(contact: Contact, person_fields: str | None = None) -> dict[str, Any]:
    person: dict[str, Any] = {
        "resourceName": contact.resource_name,
        "etag": f"%Mock{zlib.crc32(contact.resource_name.encode()):08x}",
        "names": [
            {
                "displayName": contact.display_name,
                **({"givenName": contact.given_name} if contact.given_name else {}),
                **({"familyName": contact.family_name} if contact.family_name else {}),
            }
        ],
        "emailAddresses": [{"value": email} for email in contact.emails],
        "metadata": {
            "sources": [{"type": "OTHER_CONTACT" if contact.resource_name.startswith("otherContacts/") else "CONTACT"}]
        },
    }
    if contact.phones:
        person["phoneNumbers"] = [{"value": phone} for phone in contact.phones]
    if contact.organization:
        person["organizations"] = [{"name": contact.organization}]
    if person_fields:
        wanted = {f.strip() for f in person_fields.split(",") if f.strip()}
        person = {k: v for k, v in person.items() if k in wanted or k in ("resourceName", "etag")}
    return person


def other_contacts(box: Mailbox) -> list[Contact]:
    """People the user has corresponded with but not saved (Google's 'Other contacts')."""

    saved = {email.lower() for c in box.contacts.values() for email in c.emails}
    found: dict[str, Contact] = {}
    for message in sorted(box.messages.values(), key=lambda m: m.internal_date):
        for name, addr in getaddresses([message.sender, *message.to, *message.cc]):
            addr = addr.lower()
            if not addr or addr == box.email or addr in saved:
                continue
            resource = f"otherContacts/c{zlib.crc32(addr.encode())}"
            existing = found.get(addr)
            if existing is None or (name and not existing.display_name):
                found[addr] = Contact(resource_name=resource, display_name=name or "", emails=[addr])
    return sorted(found.values(), key=lambda c: (c.display_name or c.emails[0]).lower())


def _self_contact(box: Mailbox) -> Contact:
    return Contact(resource_name="people/me", display_name=box.display_name, emails=[box.email])


def get_contacts(ctx: ToolContext, args: dict[str, Any]) -> dict[str, Any]:
    box = ctx.mailbox
    saved = sorted(box.contacts.values(), key=lambda c: c.display_name.lower())
    others = other_contacts(box) if args.get("include_other_contacts") else []
    fields = args.get("person_fields")
    connections = [_person(c, fields) for c in [*saved, *others]]
    return {
        "connections": connections,
        "totalPeople": len(connections),
        "totalItems": len(connections),
        "regularContactsCount": len(saved),
        "otherContactsCount": len(others),
        "display_url": "https://contacts.google.com/",
    }


def get_people(ctx: ToolContext, args: dict[str, Any]) -> dict[str, Any]:
    box = ctx.mailbox
    fields = args.get("person_fields")
    if args.get("other_contacts"):
        others = other_contacts(box)
        page_size = int(args.get("page_size") or 100)
        page, next_token = _paginate(others, args.get("page_token"), _key("others"), page_size)
        payload: dict[str, Any] = {"otherContacts": [_person(c, fields) for c in page], "totalSize": len(others)}
        if next_token:
            payload["nextPageToken"] = next_token
        return {"other_contacts": payload, "people_data": {}, "display_url": "https://contacts.google.com/other"}

    resource = args.get("resource_name") or "people/me"
    if resource == "people/me":
        contact = _self_contact(box)
    else:
        contact = next((c for c in box.contacts.values() if c.resource_name == resource), None)
        if contact is None:
            raise ToolError(NOT_FOUND)
    return {
        "people_data": _person(contact, fields),
        "other_contacts": {},
        "display_url": "https://contacts.google.com/",
    }


def search_people(ctx: ToolContext, args: dict[str, Any]) -> dict[str, Any]:
    box = ctx.mailbox
    query = (args.get("query") or "").strip().lower()
    pool = list(box.contacts.values())
    if args.get("other_contacts", True):
        pool += other_contacts(box)

    def hit(contact: Contact) -> bool:
        if not query:
            return False
        tokens = [*contact.display_name.lower().split(), *(e.lower() for e in contact.emails), *contact.phones]
        tokens += [e.lower().split("@", 1)[0] for e in contact.emails]
        return any(t.startswith(query) for t in tokens) or query in contact.display_name.lower()

    page_size = min(int(args.get("page_size") or 10), 30)
    results = [{"person": _person(c, args.get("person_fields"))} for c in pool if hit(c)][:page_size]
    return {"results": results, "display_url": "https://contacts.google.com/"}


HANDLERS: dict[str, Handler] = {
    "GMAIL_GET_PROFILE": get_profile,
    "GMAIL_FETCH_EMAILS": fetch_emails,
    "GMAIL_CREATE_EMAIL_DRAFT": create_email_draft,
    "GMAIL_SEND_DRAFT": send_draft,
    "GMAIL_UPDATE_DRAFT": update_draft,
    "GMAIL_GET_DRAFT": get_draft,
    "GMAIL_DELETE_DRAFT": delete_draft,
    "GMAIL_LIST_DRAFTS": list_drafts,
    "GMAIL_REPLY_TO_THREAD": reply_to_thread,
    "GMAIL_FORWARD_MESSAGE": forward_message,
    "GMAIL_GET_CONTACTS": get_contacts,
    "GMAIL_GET_PEOPLE": get_people,
    "GMAIL_SEARCH_PEOPLE": search_people,
}


def contact_from(
    address: str, *, phone: str | None = None, organization: str | None = None, resource_id: int | None = None
) -> Contact:
    name, addr = parseaddr(address)
    given, _, family = name.partition(" ")
    resource = f"people/c{resource_id if resource_id is not None else zlib.crc32(addr.lower().encode())}"
    return Contact(
        resource_name=resource,
        display_name=name or addr,
        given_name=given or None,
        family_name=family or None,
        emails=[addr.lower()],
        phones=[phone] if phone else [],
        organization=organization,
    )


__all__ = [
    "HANDLERS",
    "NOT_FOUND",
    "ToolContext",
    "ToolError",
    "check_user_id",
    "contact_from",
    "load_schema",
    "other_contacts",
    "validate_arguments",
]
