"""Render mock messages as real MIME, Gmail API payloads, and Composio message bodies.

Using the stdlib `email` package means OpenPoke's parsing code sees exactly the
structure it would see from Gmail: multipart/alternative bodies, attachments
nested under multipart/mixed, base64url-encoded part data.
"""

from __future__ import annotations

import base64
import html as html_lib
import re
from email.message import EmailMessage
from email.policy import default as default_policy
from email.utils import format_datetime
from typing import Any, Dict, List, Optional

from .models import Message

_TAG_RE = re.compile(r"<[^>]+>")
_BLOCK_TAG_RE = re.compile(r"<\s*(br|/p|/div|/li|/tr|/h\d)\s*/?\s*>", re.IGNORECASE)


def b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).decode("ascii")


def html_to_text(value: str) -> str:
    text = _BLOCK_TAG_RE.sub("\n", value)
    text = _TAG_RE.sub("", text)
    text = html_lib.unescape(text)
    text = re.sub(r"[ \t]+", " ", text)
    return re.sub(r"\n{3,}", "\n\n", text).strip()


def text_to_html(value: str) -> str:
    """Composio's conversion when is_html=false: escape, then newlines -> <br/>."""

    return html_lib.escape(value).replace("\r\n", "\n").replace("\n", "<br/>")


def plain_text(message: Message) -> str:
    if message.text:
        return message.text
    if message.html:
        return html_to_text(message.html)
    return ""


def html_body(message: Message) -> str:
    """The message's HTML part, or its plain text rendered as HTML."""

    return message.html if message.html is not None else text_to_html(message.text or "")


def snippet(message: Message, limit: int = 200) -> str:
    collapsed = re.sub(r"\s+", " ", plain_text(message)).strip()
    return collapsed[:limit]


def build_email_message(message: Message, *, include_bcc: bool = True) -> EmailMessage:
    msg = EmailMessage(policy=default_policy)
    msg["From"] = message.sender
    if message.to:
        msg["To"] = ", ".join(message.to)
    if message.cc:
        msg["Cc"] = ", ".join(message.cc)
    if include_bcc and message.bcc:
        msg["Bcc"] = ", ".join(message.bcc)
    if message.reply_to:
        msg["Reply-To"] = message.reply_to
    msg["Subject"] = message.subject or ""
    msg["Date"] = format_datetime(message.internal_date)
    msg["Message-ID"] = message.rfc822_id
    if message.in_reply_to:
        msg["In-Reply-To"] = message.in_reply_to
    if message.references:
        msg["References"] = " ".join(message.references)
    for name, value in message.extra_headers.items():
        msg[name] = value

    if message.text is not None and message.html is not None:
        msg.set_content(message.text)
        msg.add_alternative(message.html, subtype="html")
    elif message.html is not None:
        msg.set_content(message.html, subtype="html")
    else:
        msg.set_content(message.text or "")

    for attachment in message.attachments:
        maintype, _, subtype = (attachment.mimetype or "application/octet-stream").partition("/")
        content = base64.b64decode(attachment.data_b64) if attachment.data_b64 else b""
        msg.add_attachment(
            content,
            maintype=maintype or "application",
            subtype=subtype or "octet-stream",
            filename=attachment.filename,
        )
    return msg


def raw_rfc822(message: Message) -> str:
    return b64url(build_email_message(message).as_bytes())


def size_estimate(message: Message) -> int:
    return len(build_email_message(message).as_bytes())


def gmail_payload(message: Message) -> Dict[str, Any]:
    """Return the Gmail API `payload` tree for a message (format=full)."""

    email_message = build_email_message(message)
    attachment_ids = {a.filename: a.attachment_id for a in message.attachments}
    return _part_to_payload(email_message, part_id="", attachment_ids=attachment_ids)


def _part_to_payload(part: EmailMessage, *, part_id: str, attachment_ids: Dict[str, str]) -> Dict[str, Any]:
    filename = part.get_filename() or ""
    node: Dict[str, Any] = {
        "partId": part_id,
        "mimeType": part.get_content_type(),
        "filename": filename,
        "headers": [{"name": k, "value": str(v)} for k, v in part.items()],
    }
    if part.is_multipart():
        node["body"] = {"size": 0}
        children = []
        for index, child in enumerate(part.iter_parts()):
            child_id = f"{part_id}.{index}" if part_id else str(index)
            children.append(_part_to_payload(child, part_id=child_id, attachment_ids=attachment_ids))
        node["parts"] = children
        return node

    content = part.get_payload(decode=True) or b""
    if filename:
        # Gmail returns attachment bodies by reference, not inline.
        node["body"] = {"size": len(content), "attachmentId": attachment_ids.get(filename, "")}
    else:
        node["body"] = {"size": len(content), "data": b64url(content)}
    return node


def iso_timestamp(message: Message) -> str:
    return message.internal_date.strftime("%Y-%m-%dT%H:%M:%SZ")


def internal_date_ms(message: Message) -> str:
    return str(int(message.internal_date.timestamp() * 1000))


def display_url(message: Message) -> str:
    return f"https://mail.google.com/mail/u/0/#all/{message.thread_id}"


def attachment_list(message: Message) -> List[Dict[str, Any]]:
    return [
        {
            "attachmentId": a.attachment_id,
            "filename": a.filename,
            "mimeType": a.mimetype,
            "size": a.size,
        }
        for a in message.attachments
    ]


def composio_message_body(
    message: Message,
    *,
    include_payload: bool = True,
    verbose: bool = True,
) -> Dict[str, Any]:
    """Composio's `MessageBody` shape (GMAIL_FETCH_EMAILS / GMAIL_LIST_DRAFTS)."""

    body: Dict[str, Any] = {
        "messageId": message.id,
        "threadId": message.thread_id,
        "messageTimestamp": iso_timestamp(message),
        "labelIds": list(message.label_ids),
        "subject": message.subject,
        "sender": message.sender,
        "to": ", ".join(message.to),
        "display_url": display_url(message),
    }
    if not verbose:
        return body
    text = plain_text(message)
    body["messageText"] = text
    body["preview"] = {"subject": message.subject, "body": snippet(message)}
    body["attachmentList"] = attachment_list(message)
    if include_payload:
        body["payload"] = gmail_payload(message)
    return body


def gmail_message_ref(message: Message) -> Dict[str, Any]:
    """Gmail API message resource as returned by send/reply/forward (id + labels)."""

    return {
        "id": message.id,
        "threadId": message.thread_id,
        "labelIds": list(message.label_ids),
        "display_url": display_url(message),
    }


def quote_block(original: Message, *, tz_label: str = "UTC") -> Dict[str, str]:
    """'On <date>, <sender> wrote:' reply quote, in text and HTML."""

    when = original.internal_date.strftime("%a, %b %d, %Y at %I:%M %p")
    header = f"On {when} {tz_label}, {original.sender} wrote:"
    quoted_text = "\n".join(f"> {line}" for line in plain_text(original).splitlines())
    original_html = html_body(original)
    return {
        "text": f"{header}\n{quoted_text}",
        "html": (
            f'<div class="gmail_quote"><div class="gmail_attr">{html_lib.escape(header)}</div>'
            f'<blockquote class="gmail_quote">{original_html}</blockquote></div>'
        ),
    }


def forward_block(original: Message) -> Dict[str, str]:
    lines = [
        "---------- Forwarded message ---------",
        f"From: {original.sender}",
        f"Date: {format_datetime(original.internal_date)}",
        f"Subject: {original.subject}",
        f"To: {', '.join(original.to)}",
    ]
    if original.cc:
        lines.append(f"Cc: {', '.join(original.cc)}")
    header_text = "\n".join(lines)
    original_html = html_body(original)
    return {
        "text": f"{header_text}\n\n{plain_text(original)}",
        "html": (
            '<div class="gmail_quote">'
            + "<br>".join(html_lib.escape(line) for line in lines)
            + f"<br><br>{original_html}</div>"
        ),
    }


def join_text(*parts: Optional[str]) -> str:
    return "\n\n".join(p for p in parts if p)


def join_html(*parts: Optional[str]) -> str:
    return "<br><br>".join(p for p in parts if p)


__all__ = [
    "b64url",
    "build_email_message",
    "composio_message_body",
    "display_url",
    "forward_block",
    "gmail_message_ref",
    "gmail_payload",
    "html_body",
    "html_to_text",
    "internal_date_ms",
    "iso_timestamp",
    "join_html",
    "join_text",
    "plain_text",
    "quote_block",
    "raw_rfc822",
    "size_estimate",
    "snippet",
    "text_to_html",
]
