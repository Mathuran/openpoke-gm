"""Build replies and forwards. Shared by the Composio tool handlers and the simulator,
so mail from OpenPoke and mail from simulated people is shaped the same way."""

from __future__ import annotations

from typing import Callable, Optional, Sequence, Tuple

from .mime import forward_block, join_html, join_text, quote_block, text_to_html
from .models import Attachment, Message
from .store import OutgoingMail

Body = Tuple[Optional[str], Optional[str]]  # (text, html)


def reply_subject(subject: str) -> str:
    return subject if subject.strip().lower().startswith("re:") else f"Re: {subject}".strip()


def forward_subject(subject: str) -> str:
    lowered = subject.strip().lower()
    return subject if lowered.startswith(("fwd:", "fw:")) else f"Fwd: {subject}".strip()


def html_for(text: Optional[str], html: Optional[str]) -> Optional[str]:
    """The HTML part to send: explicit HTML, or plain text converted the way Composio does."""

    if html is not None:
        return html
    return text_to_html(text) if text else None


def with_signature(text: Optional[str], html: Optional[str], signature: Optional[str]) -> Body:
    """Append a Gmail-style signature ('-- ' separator) unless the body already ends with it."""

    if not signature:
        return text, html
    sig_text = f"-- \n{signature}"
    sig_html = f"-- <br>{text_to_html(signature)}"
    if text is None and html is None:
        return sig_text, sig_html
    if text is not None and not text.rstrip().endswith(signature.strip()):
        text = join_text(text, sig_text)
    if html is not None and signature not in html:
        html = join_html(html, sig_html)
    return text, html


def reply_mail(
    parent: Message,
    *,
    sender: str,
    to: Sequence[str],
    cc: Sequence[str] = (),
    bcc: Sequence[str] = (),
    text: Optional[str] = None,
    html: Optional[str] = None,
    subject: Optional[str] = None,
    signature: Optional[str] = None,
    attachments: Sequence[Attachment] = (),
    tz_label: str = "UTC",
) -> OutgoingMail:
    """A reply to `parent`: Re: subject, body + signature, then the quoted parent, threading headers."""

    text, html = with_signature(text, html_for(text, html), signature)
    quote = quote_block(parent, tz_label=tz_label)
    return OutgoingMail(
        sender=sender,
        to=list(to),
        cc=list(cc),
        bcc=list(bcc),
        subject=subject or reply_subject(parent.subject),
        text=join_text(text, quote["text"]) if text is not None else None,
        html=join_html(html, quote["html"]),
        attachments=list(attachments),
        in_reply_to=parent.rfc822_id,
        references=[*parent.references, parent.rfc822_id],
    )


def forward_mail(
    original: Message,
    *,
    sender: str,
    to: Sequence[str],
    cc: Sequence[str] = (),
    bcc: Sequence[str] = (),
    note: Optional[str] = None,
    signature: Optional[str] = None,
    new_attachment_id: Callable[[], str],
) -> OutgoingMail:
    """A forward of `original`: Fwd: subject, note + signature, the forwarded block, copied attachments."""

    note_text, note_html = with_signature(note, html_for(note, None), signature)
    block = forward_block(original)
    return OutgoingMail(
        sender=sender,
        to=list(to),
        cc=list(cc),
        bcc=list(bcc),
        subject=forward_subject(original.subject),
        text=join_text(note_text, block["text"]),
        html=join_html(note_html, block["html"]),
        attachments=[a.model_copy(update={"attachment_id": new_attachment_id()}) for a in original.attachments],
    )


__all__ = ["forward_mail", "forward_subject", "html_for", "reply_mail", "reply_subject", "with_signature"]
