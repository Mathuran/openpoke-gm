"""Shared Gmail email normalization and cleaning utilities."""

from __future__ import annotations

import base64
import html
import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from bs4 import BeautifulSoup

from ...logging_config import logger
from ...utils.timezones import convert_to_user_timezone

# The cleaner is plain synchronous Python: its regexes are quadratic in the length of one line, and rewriting links in
# the HTML tree is quadratic in the number of links. A hostile or merely huge mail (Gmail allows 25 MB) would hold the
# interpreter for minutes, so a body is cut to this many characters before it is cleaned.
MAX_BODY_CHARS = 100_000
_SPAN = r".{0,1000}?"  # a bounded "anything": the noise phrases are short, so a longer gap is not the same phrase


def find_part_text(part: Any, mime_type: str) -> str | None:
    """Depth-first search of a Gmail payload tree for the first inline part of `mime_type`.

    Handles single-part messages (body on the root), multipart/alternative, and
    alternatives nested under multipart/mixed (messages with attachments).
    """

    if not isinstance(part, dict):
        return None
    if (part.get("mimeType") or "").lower() == mime_type and not part.get("filename"):
        data = (part.get("body") or {}).get("data")
        if isinstance(data, str) and data:
            decoded = _decode_base64url(data)
            if decoded is not None:
                return decoded
    for child in part.get("parts") or []:
        found = find_part_text(child, mime_type)
        if found:
            return found
    return None


def _cut(body: str | None) -> str | None:
    return body[:MAX_BODY_CHARS] if body and len(body) > MAX_BODY_CHARS else body


def _decode_base64url(data: str) -> str | None:
    try:
        padded = data + "=" * (-len(data) % 4)
        return base64.urlsafe_b64decode(padded).decode("utf-8", errors="replace")
    except Exception:
        return None


class EmailTextCleaner:
    """Clean and extract readable text from Gmail API email responses."""

    def __init__(self, max_url_length: int = 60) -> None:
        self.max_url_length = max_url_length
        self.remove_elements = [
            "style",
            "script",
            "meta",
            "link",
            "title",
            "head",
            "noscript",
            "iframe",
            "embed",
            "object",
            "img",
        ]
        self.noise_elements = [
            "footer",
            "header",
            ".footer",
            ".header",
            '[class*="footer"]',
            '[class*="header"]',
            '[class*="tracking"]',
            '[class*="pixel"]',
            '[style*="display:none"]',
            '[style*="display: none"]',
        ]

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------
    # Extract and clean email content from Gmail API message payload
    def clean_email_content(self, message: dict[str, Any]) -> str:
        """Return cleaned plain-text representation of a Gmail message."""

        html_content = _cut(self._extract_html_body(message))
        text_content = _cut(self._extract_plain_body(message))

        if html_content:
            return self.clean_html_email(html_content)
        if text_content:
            return self.post_process_text(text_content)
        return ""

    # Clean HTML email content by removing unwanted elements and extracting text
    def clean_html_email(self, html_content: str) -> str:
        try:
            soup = BeautifulSoup(html_content, "html.parser")

            for element_type in self.remove_elements:
                for element in soup.find_all(element_type):
                    element.decompose()

            for selector in self.noise_elements:
                try:
                    for element in soup.select(selector):
                        element.decompose()
                except Exception as exc:  # pragma: no cover - defensive
                    logger.debug(
                        "Failed to remove element via selector",
                        extra={"selector": selector, "error": str(exc)},
                    )

            for link in soup.find_all("a"):
                href = link.get("href", "")
                text = link.get_text(strip=True)

                if href:
                    display_url = self.truncate_url(href)

                    if text and text != href and not self.is_url_like(text):
                        link.replace_with(f"{text} ({display_url})")
                    elif text and text != href:
                        link.replace_with(f"[Link: {display_url}]")
                    else:
                        link.replace_with(f"[Link: {display_url}]")

            text = soup.get_text(separator="\n", strip=True)
            return self.post_process_text(text)

        except Exception as exc:  # pragma: no cover - defensive
            logger.error("Error cleaning HTML email", extra={"error": str(exc)})
            return self.fallback_text_extraction(html_content)

    def truncate_url(self, url: str) -> str:
        if not url or len(url) <= self.max_url_length:
            return url

        url = self.remove_tracking_params(url)
        if len(url) <= self.max_url_length:
            return url
        return f"{url[: self.max_url_length]}..."

    def remove_tracking_params(self, url: str) -> str:
        try:
            from urllib.parse import parse_qs, urlencode, urlparse, urlunparse

            parsed = urlparse(url)
            if not parsed.query:
                return url

            tracking_params = {
                "utm_source",
                "utm_medium",
                "utm_campaign",
                "gclid",
                "fbclid",
                "ref",
                "trk",
            }

            query_params = parse_qs(parsed.query, keep_blank_values=False)
            cleaned_params = {key: value for key, value in query_params.items() if key.lower() not in tracking_params}

            new_query = urlencode(cleaned_params, doseq=True)
            new_parsed = parsed._replace(query=new_query)
            return urlunparse(new_parsed)

        except Exception as exc:  # pragma: no cover - defensive
            logger.debug(
                "Failed to strip tracking params",
                extra={"error": str(exc), "url": url},
            )
            return url

    def is_url_like(self, text: str) -> bool:
        if not text:
            return False
        lowered = text.lower()
        if lowered.startswith(("http://", "https://", "www.", "ftp://")):
            return True
        return "." in lowered and " " not in lowered and len(lowered.split(".")) >= 2

    def post_process_text(self, text: str) -> str:
        text = html.unescape(text)
        text = re.sub(r"\n\s*\n\s*\n", "\n\n", text)
        text = re.sub(r"[ \t]+", " ", text)
        text = re.sub(r"\n ", "\n", text)

        noise_patterns = [
            rf"View this email in your browser{_SPAN}\n",
            rf"If you can't see this email{_SPAN}\n",
            rf"This is a system-generated email{_SPAN}\n",
            rf"Please do not reply to this email{_SPAN}\n",
            rf"Unsubscribe{_SPAN}preferences{_SPAN}\n",
            rf"© \d{{4}}{_SPAN}All rights reserved{_SPAN}\n",
            rf"\[Image:{_SPAN}\]",
            r"\[Image\]",
            rf"<image>{_SPAN}</image>",
            r"\(image\)",
            r"\(Image\)",
            rf"Image: {_SPAN}\n",
            rf"Alt text: {_SPAN}\n",
        ]

        for pattern in noise_patterns:
            text = re.sub(pattern, "", text, flags=re.IGNORECASE)

        text = re.sub(r"\n{3,}", "\n\n", text)
        return text.strip()

    def fallback_text_extraction(self, html_content: str) -> str:
        stripped = re.sub(r"<[^>]+>", " ", html_content)
        stripped = re.sub(r"\s+", " ", stripped)
        return self.post_process_text(stripped)

    def _extract_html_body(self, message: dict[str, Any]) -> str | None:
        return find_part_text(message.get("payload"), "text/html") or message.get("htmlBody")

    def _extract_plain_body(self, message: dict[str, Any]) -> str | None:
        return (
            find_part_text(message.get("payload"), "text/plain")
            or message.get("textBody")
            or message.get("messageText")
        )

    def extract_attachment_info(self, attachments: Iterable[Any]) -> tuple[bool, int, list[str]]:
        filenames: list[str] = []
        count = 0
        for item in attachments or []:
            if isinstance(item, dict):
                filename = item.get("filename") or item.get("name")
                if filename:
                    filenames.append(str(filename))
                    count += 1
        return bool(count), count, filenames


@dataclass(frozen=True)
class ProcessedEmail:
    """Normalized Gmail message representation."""

    id: str
    thread_id: str | None
    query: str
    subject: str
    sender: str
    recipient: str
    timestamp: datetime
    label_ids: list[str]
    clean_text: str
    has_attachments: bool
    attachment_count: int
    attachment_filenames: list[str]


# ----------------------------------------------------------------------
# Helpers shared across modules
# ----------------------------------------------------------------------


# Parse Gmail timestamp string into timezone-aware datetime object
def parse_gmail_timestamp(raw: str | None) -> datetime | None:
    if not raw:
        return None

    try:
        normalized = raw.replace("Z", "+00:00") if raw.endswith("Z") else raw
        dt = datetime.fromisoformat(normalized)
        return convert_to_user_timezone(dt)
    except ValueError:
        return None


# Convert raw Gmail API message into a clean ProcessedEmail object
def build_processed_email(
    message: dict[str, Any],
    *,
    query: str,
    cleaner: EmailTextCleaner | None = None,
) -> ProcessedEmail | None:
    message_id = (message.get("messageId") or message.get("id") or "").strip()
    if not message_id:
        logger.warning("Skipping email with missing message ID")
        return None

    cleaner = cleaner or EmailTextCleaner()

    timestamp = parse_gmail_timestamp(message.get("messageTimestamp"))
    if not timestamp:
        logger.warning("Email missing timestamp; using current time", extra={"message_id": message_id})
        timestamp = convert_to_user_timezone(datetime.now(UTC))

    try:
        clean_text = cleaner.clean_email_content(message)
    except Exception as exc:  # pragma: no cover - defensive
        logger.error(
            "Failed to clean email content",
            extra={"message_id": message_id, "error": str(exc)},
        )
        clean_text = "Error processing email content"

    attachments = message.get("attachmentList", [])
    has_attachments, attachment_count, attachment_filenames = cleaner.extract_attachment_info(attachments)

    thread_id = message.get("threadId") or message.get("thread_id")
    subject = message.get("subject") or "No Subject"
    sender = message.get("sender") or "Unknown Sender"
    recipient = message.get("to") or "Unknown Recipient"
    label_ids = list(message.get("labelIds") or [])

    return ProcessedEmail(
        id=message_id,
        thread_id=thread_id,
        query=query,
        subject=subject,
        sender=sender,
        recipient=recipient,
        timestamp=timestamp,
        label_ids=label_ids,
        clean_text=clean_text,
        has_attachments=has_attachments,
        attachment_count=attachment_count,
        attachment_filenames=attachment_filenames,
    )


# Convert multiple raw Gmail messages into ProcessedEmail objects
def build_processed_emails(
    messages: Sequence[dict[str, Any]],
    *,
    query: str,
    cleaner: EmailTextCleaner | None = None,
) -> list[ProcessedEmail]:
    processed: list[ProcessedEmail] = []
    for message in messages:
        if not isinstance(message, dict):
            continue
        email = build_processed_email(message, query=query, cleaner=cleaner)
        if email is not None:
            processed.append(email)
    return processed


# Parse Composio Gmail API response and extract clean email data with pagination
def parse_gmail_fetch_response(
    raw_result: Any,
    *,
    query: str,
    cleaner: EmailTextCleaner | None = None,
) -> tuple[list[ProcessedEmail], str | None]:
    """Convert Composio Gmail fetch payload into processed email models."""

    emails: list[ProcessedEmail] = []
    next_page: str | None = None

    containers = [raw_result] if isinstance(raw_result, dict) else (raw_result if isinstance(raw_result, list) else [])

    for container in containers:
        if not isinstance(container, dict):
            continue

        messages_block: Sequence[Any] | None = None

        data_section = container.get("data")
        if isinstance(data_section, dict):
            token = data_section.get("nextPageToken")
            if isinstance(token, str) and not next_page:
                next_page = token
            candidate = data_section.get("messages")
            if isinstance(candidate, list):
                messages_block = candidate

        if messages_block is None:
            candidate = container.get("messages")
            if isinstance(candidate, list):
                messages_block = candidate

        if not messages_block:
            continue

        for message in messages_block:
            if not isinstance(message, dict):
                continue
            processed = build_processed_email(message, query=query, cleaner=cleaner)
            if processed:
                emails.append(processed)

    return emails, next_page


__all__ = [
    "EmailTextCleaner",
    "ProcessedEmail",
    "build_processed_email",
    "build_processed_emails",
    "convert_to_user_timezone",
    "parse_gmail_fetch_response",
    "parse_gmail_timestamp",
]
