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
from dataclasses import dataclass, field
from email.utils import getaddresses, parseaddr
from functools import lru_cache
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

from jsonschema import validators

from .mime import (
    composio_message_body,
    display_url,
    forward_block,
    gmail_message_ref,
    join_html,
    join_text,
    quote_block,
    text_to_html,
)
from .models import Attachment, Contact, Mailbox, Message
from .query import search, unknown_operators
from .store import MailStore, OutgoingMail

SCHEMA_DIR = Path(__file__).resolve().parent / "schemas"
NOT_FOUND = "Requested entity was not found."


class ToolError(Exception):
    """A failure Composio would report as `successful: false`."""


@dataclass
class ToolContext:
    store: MailStore
    mailbox: Mailbox
    warnings: List[str] = field(default_factory=list)


Handler = Callable[[ToolContext, Dict[str, Any]], Dict[str, Any]]


# ----------------------------------------------------------------------
# Schema validation
# ----------------------------------------------------------------------
@lru_cache(maxsize=None)
def load_schema(slug: str) -> Dict[str, Any]:
    path = SCHEMA_DIR / f"{slug}.json"
    return json.loads(path.read_text(encoding="utf-8"))


def validate_arguments(slug: str, arguments: Dict[str, Any]) -> Tuple[Dict[str, Any], List[str], List[str]]:
    """Return (arguments with schema defaults applied, errors, unknown keys)."""

    schema = load_schema(slug)["input_schema"]
    properties = schema.get("properties", {})
    # OpenPoke's execute_gmail_tool adds user_id to every call; Composio ignores it where unused.
    unknown = sorted(k for k in arguments if k not in properties and k != "user_id")
    known = {k: v for k, v in arguments.items() if k in properties}

    errors: List[str] = []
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
def _check_user(ctx: ToolContext, args: Dict[str, Any]) -> None:
    user_id = (args.get("user_id") or "me").strip().lower()
    if user_id not in ("me", ctx.mailbox.email):
        raise ToolError(f"Delegation denied for {ctx.mailbox.email}")


def _valid_address(value: str) -> bool:
    _, addr = parseaddr(value or "")
    return "@" in addr and "." in addr.split("@", 1)[1]


def _recipients(ctx: ToolContext, values: List[str], field_name: str) -> List[str]:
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


def _attachments(ctx: ToolContext, raw: Any) -> List[Attachment]:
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


def _with_signature(ctx: ToolContext, args: Dict[str, Any], text: Optional[str], html: Optional[str]):
    signature = ctx.mailbox.signature
    if not signature or not args.get("include_signature", True):
        return text, html
    if text is not None and not text.rstrip().endswith(signature.strip()):
        text = f"{text}\n\n-- \n{signature}"
    if html is not None and signature not in html:
        html = f"{html}<br><br>-- <br>{text_to_html(signature)}"
    return text, html


def _body(args: Dict[str, Any], key: str) -> Tuple[Optional[str], Optional[str]]:
    body = args.get(key)
    if body is None:
        return None, None
    if args.get("is_html"):
        return None, body
    return body, text_to_html(body)


def _prefixed(prefix: str, subject: str) -> str:
    lowered = subject.strip().lower()
    if prefix == "Re:" and lowered.startswith("re:"):
        return subject
    if prefix == "Fwd:" and (lowered.startswith("fwd:") or lowered.startswith("fw:")):
        return subject
    return f"{prefix} {subject}".strip()


def _latest_delivered(box: Mailbox, thread_id: str) -> Optional[Message]:
    delivered = [m for m in box.thread_messages(thread_id) if not m.has_label("DRAFT")]
    return delivered[-1] if delivered else None


def _encode_token(offset: int, key: str) -> str:
    raw = json.dumps({"o": offset, "k": key}).encode()
    return base64.urlsafe_b64encode(raw).decode().rstrip("=")


def _decode_token(token: Optional[str], key: str) -> int:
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


def _paginate(items: List[Any], token: Optional[str], key: str, page_size: int) -> Tuple[List[Any], Optional[str]]:
    offset = _decode_token(token, key)
    page = items[offset : offset + page_size]
    next_offset = offset + page_size
    return page, (_encode_token(next_offset, key) if next_offset < len(items) else None)


def _key(*parts: Any) -> str:
    return hashlib.sha1(json.dumps(parts, sort_keys=True, default=str).encode()).hexdigest()[:12]


# ----------------------------------------------------------------------
# Profile & search
# ----------------------------------------------------------------------
def get_profile(ctx: ToolContext, args: Dict[str, Any]) -> Dict[str, Any]:
    _check_user(ctx, args)
    box = ctx.mailbox
    return {
        "emailAddress": box.email,
        "messagesTotal": len(box.messages),
        "threadsTotal": len({m.thread_id for m in box.messages.values()}),
        "historyId": str(box.history_id),
        "display_url": "https://mail.google.com/mail/u/0/#inbox",
    }


def fetch_emails(ctx: ToolContext, args: Dict[str, Any]) -> Dict[str, Any]:
    _check_user(ctx, args)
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
def create_email_draft(ctx: ToolContext, args: Dict[str, Any]) -> Dict[str, Any]:
    _check_user(ctx, args)
    box = ctx.mailbox
    to = _recipients(ctx, [args["recipient_email"]] if args.get("recipient_email") else [], "recipient_email")
    to += _recipients(ctx, args.get("extra_recipients") or [], "extra_recipients")
    cc = _recipients(ctx, args.get("cc") or [], "cc")
    bcc = _recipients(ctx, args.get("bcc") or [], "bcc")

    text, html = _body(args, "body")
    subject = args.get("subject") or ""
    in_reply_to: Optional[str] = None
    references: List[str] = []
    thread_hint: Optional[str] = None

    thread_id = args.get("thread_id")
    parent = _latest_delivered(box, thread_id) if thread_id else None
    if parent is not None:
        thread_hint = thread_id
        in_reply_to = parent.rfc822_id
        references = [*parent.references, parent.rfc822_id]
        if not subject:
            subject = _prefixed("Re:", parent.subject)
        quote = quote_block(parent, tz_label=args.get("timezone") or "UTC")
        text = join_text(text, quote["text"]) if text is not None else None
        html = join_html(html, quote["html"]) if html is not None else quote["html"]
    elif thread_id:
        ctx.warnings.append(f"thread_id {thread_id} not found; draft created as a new thread")

    text, html = _with_signature(ctx, args, text, html)
    mail = OutgoingMail(
        sender=box.from_header,
        to=to,
        cc=cc,
        bcc=bcc,
        subject=subject,
        text=text,
        html=html,
        attachments=_attachments(ctx, args.get("attachment")),
        in_reply_to=in_reply_to,
        references=references,
    )
    draft = ctx.store.save_draft(box, mail, thread_hint=thread_hint)
    message = box.messages[draft.message_id]
    ref = gmail_message_ref(message)
    ref.pop("display_url", None)
    return {"id": draft.id, "message": ref, "display_url": display_url(message)}


def send_draft(ctx: ToolContext, args: Dict[str, Any]) -> Dict[str, Any]:
    _check_user(ctx, args)
    box = ctx.mailbox
    with ctx.store.mutate():
        draft = box.drafts.get(args["draft_id"])
        if draft is None:
            raise ToolError(NOT_FOUND)
        message = box.messages[draft.message_id]
        if not message.recipients():
            raise ToolError("Draft has no recipients (To, Cc, or Bcc); add recipients before sending.")
        mail = OutgoingMail(
            sender=message.sender,
            to=message.to,
            cc=message.cc,
            bcc=message.bcc,
            subject=message.subject,
            text=message.text,
            html=message.html,
            attachments=message.attachments,
            reply_to=message.reply_to,
            in_reply_to=message.in_reply_to,
            references=message.references,
            extra_headers=message.extra_headers,
        )
        result = ctx.store.send(mail, thread_hint=message.thread_id, replace_message_id=message.id)
        box.drafts.pop(draft.id, None)
    assert result.sent is not None
    return gmail_message_ref(result.sent)


def delete_draft(ctx: ToolContext, args: Dict[str, Any]) -> Dict[str, Any]:
    _check_user(ctx, args)
    if not ctx.store.delete_draft(ctx.mailbox, args["draft_id"]):
        raise ToolError(NOT_FOUND)
    return {"success": True}


def list_drafts(ctx: ToolContext, args: Dict[str, Any]) -> Dict[str, Any]:
    _check_user(ctx, args)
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
    data: Dict[str, Any] = {"drafts": entries, "display_url": "https://mail.google.com/mail/u/0/#drafts"}
    if next_token:
        data["next_page_token"] = next_token
    return data


# ----------------------------------------------------------------------
# Reply & forward
# ----------------------------------------------------------------------
def reply_to_thread(ctx: ToolContext, args: Dict[str, Any]) -> Dict[str, Any]:
    _check_user(ctx, args)
    box = ctx.mailbox
    thread_id = args["thread_id"]
    for prefix in ("msg-f:", "thread-f:"):
        if thread_id.startswith(prefix):
            thread_id = thread_id[len(prefix):]
    parent = _latest_delivered(box, thread_id)
    if parent is None:
        raise ToolError(f"Thread not found: {thread_id}")

    to = _recipients(ctx, [args["recipient_email"]] if args.get("recipient_email") else [], "recipient_email")
    to += _recipients(ctx, args.get("extra_recipients") or [], "extra_recipients")
    cc = _recipients(ctx, args.get("cc") or [], "cc")
    bcc = _recipients(ctx, args.get("bcc") or [], "bcc")
    if not (to or cc or bcc):
        raise ToolError("At least one of recipient_email, cc, or bcc must be provided.")

    text, html = _body(args, "message_body")
    quote = quote_block(parent, tz_label=args.get("timezone") or "UTC")
    text = join_text(text, quote["text"]) if text is not None else None
    html = join_html(html, quote["html"])
    text, html = _with_signature(ctx, args, text, html)

    mail = OutgoingMail(
        sender=box.from_header,
        to=to,
        cc=cc,
        bcc=bcc,
        subject=_prefixed("Re:", parent.subject),
        text=text,
        html=html,
        attachments=_attachments(ctx, args.get("attachment")),
        in_reply_to=parent.rfc822_id,
        references=[*parent.references, parent.rfc822_id],
    )
    result = ctx.store.send(mail, thread_hint=thread_id)
    assert result.sent is not None
    return gmail_message_ref(result.sent)


def forward_message(ctx: ToolContext, args: Dict[str, Any]) -> Dict[str, Any]:
    _check_user(ctx, args)
    box = ctx.mailbox
    original = box.messages.get(args["message_id"])
    if original is None:
        raise ToolError(NOT_FOUND)
    to = _recipients(ctx, args.get("recipients") or [], "recipients")
    cc = _recipients(ctx, args.get("cc") or [], "cc")
    bcc = _recipients(ctx, args.get("bcc") or [], "bcc")

    block = forward_block(original)
    note = args.get("additional_text")
    text = join_text(note, block["text"])
    html = join_html(text_to_html(note) if note else None, block["html"])
    text, html = _with_signature(ctx, args, text, html)

    mail = OutgoingMail(
        sender=box.from_header,
        to=to,
        cc=cc,
        bcc=bcc,
        subject=_prefixed("Fwd:", original.subject),
        text=text,
        html=html,
        attachments=[
            a.model_copy(update={"attachment_id": ctx.store.new_attachment_id()}) for a in original.attachments
        ],
    )
    result = ctx.store.send(mail)
    assert result.sent is not None
    return gmail_message_ref(result.sent)


# ----------------------------------------------------------------------
# Contacts (Google People API shapes)
# ----------------------------------------------------------------------
_OTHER_CONTACT_FIELDS = {"emailAddresses", "metadata", "names", "phoneNumbers"}


def _person(contact: Contact, person_fields: Optional[str] = None) -> Dict[str, Any]:
    person: Dict[str, Any] = {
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
        "metadata": {"sources": [{"type": "OTHER_CONTACT" if contact.resource_name.startswith("otherContacts/") else "CONTACT"}]},
    }
    if contact.phones:
        person["phoneNumbers"] = [{"value": phone} for phone in contact.phones]
    if contact.organization:
        person["organizations"] = [{"name": contact.organization}]
    if person_fields:
        wanted = {f.strip() for f in person_fields.split(",") if f.strip()}
        person = {k: v for k, v in person.items() if k in wanted or k in ("resourceName", "etag")}
    return person


def other_contacts(box: Mailbox) -> List[Contact]:
    """People the user has corresponded with but not saved (Google's 'Other contacts')."""

    saved = {email.lower() for c in box.contacts.values() for email in c.emails}
    found: Dict[str, Contact] = {}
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


def get_contacts(ctx: ToolContext, args: Dict[str, Any]) -> Dict[str, Any]:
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


def get_people(ctx: ToolContext, args: Dict[str, Any]) -> Dict[str, Any]:
    box = ctx.mailbox
    fields = args.get("person_fields")
    if args.get("other_contacts"):
        others = other_contacts(box)
        page_size = int(args.get("page_size") or 100)
        page, next_token = _paginate(others, args.get("page_token"), _key("others"), page_size)
        payload: Dict[str, Any] = {"otherContacts": [_person(c, fields) for c in page], "totalSize": len(others)}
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
    return {"people_data": _person(contact, fields), "other_contacts": {}, "display_url": "https://contacts.google.com/"}


def search_people(ctx: ToolContext, args: Dict[str, Any]) -> Dict[str, Any]:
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


HANDLERS: Dict[str, Handler] = {
    "GMAIL_GET_PROFILE": get_profile,
    "GMAIL_FETCH_EMAILS": fetch_emails,
    "GMAIL_CREATE_EMAIL_DRAFT": create_email_draft,
    "GMAIL_SEND_DRAFT": send_draft,
    "GMAIL_DELETE_DRAFT": delete_draft,
    "GMAIL_LIST_DRAFTS": list_drafts,
    "GMAIL_REPLY_TO_THREAD": reply_to_thread,
    "GMAIL_FORWARD_MESSAGE": forward_message,
    "GMAIL_GET_CONTACTS": get_contacts,
    "GMAIL_GET_PEOPLE": get_people,
    "GMAIL_SEARCH_PEOPLE": search_people,
}


def contact_from(address: str, *, phone: Optional[str] = None, organization: Optional[str] = None, resource_id: Optional[int] = None) -> Contact:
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
    "contact_from",
    "load_schema",
    "other_contacts",
    "validate_arguments",
]
