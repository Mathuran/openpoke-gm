"""LLM-powered classifier for determining important Gmail emails."""

from __future__ import annotations

import json
from typing import Any

from ...config import get_settings
from ...openrouter_client import OpenRouterError, request_chat_completion
from .processing import ProcessedEmail


class Importance(str):
    """The summary to surface, carrying whether it is time-sensitive.

    A ``str`` so callers (and test doubles) that only want the summary text keep
    working; the watcher reads ``urgent`` (plain strings count as urgent).
    """

    urgent: bool = True

    def __new__(cls, summary: str, urgent: bool = True) -> Importance:
        obj = super().__new__(cls, summary)
        obj.urgent = urgent
        return obj


_TOOL_NAME = "mark_email_importance"
_TOOL_SCHEMA: dict[str, Any] = {
    "type": "function",
    "function": {
        "name": _TOOL_NAME,
        "description": (
            "Decide whether an email should be proactively surfaced to the user and, "
            "if so, provide a natural-language summary explaining why."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "important": {
                    "type": "boolean",
                    "description": (
                        "Set to true only when the email requires timely attention, a decision, "
                        "coordination, or contains critical security information (e.g. OTPs)."
                    ),
                },
                "summary": {
                    "type": "string",
                    "description": (
                        "Concise 2-3 sentence summary highlighting sender, topic, and the "
                        "specific action or urgency for the user. Only include when important=true."
                    ),
                },
                "urgent": {
                    "type": "boolean",
                    "description": (
                        "Only when important=true. True when it is time-sensitive and the user "
                        "should hear about it now (OTP or login code, meeting or interview "
                        "starting soon, outage, deadline today, a reply someone is waiting on). "
                        "False for FYI: worth knowing, but fine to mention with the next "
                        "message (shipping update, an approval that can wait, a non-urgent decision)."
                    ),
                },
            },
            "required": ["important"],
            "additionalProperties": False,
        },
    },
}

_SYSTEM_PROMPT = (
    "You review incoming Gmail messages and decide whether they warrant an immediate proactive "
    "notification to the user. Only mark an email as important if it materially affects the "
    "user's plans, requires a prompt decision or action, is a security-sensitive OTP or login "
    "notice, or contains high-priority updates (e.g. interviews, meeting changes). Ignore "
    "order confirmations, routine marketing, newsletters, generic receipts, and low-impact "
    "status notifications. When important, craft a brief summary that will be forwarded to the "
    "user describing what happened and why it matters, and set urgent: true only if the user "
    "should hear it right away (time-sensitive), false if it is FYI that can wait for the next "
    "message."
)


def _format_email_payload(email: ProcessedEmail) -> str:
    attachments = ", ".join(email.attachment_filenames) if email.attachment_filenames else "None"
    labels = ", ".join(email.label_ids) if email.label_ids else "None"
    header_lines = [
        f"Sender: {email.sender}",
        f"Recipient: {email.recipient}",
        f"Subject: {email.subject}",
        f"Received (user timezone): {email.timestamp.isoformat()}",
        f"Thread ID: {email.thread_id or 'None'}",
        f"Labels: {labels}",
        f"Has attachments: {'Yes' if email.has_attachments else 'No'}",
        f"Attachment filenames: {attachments}",
    ]

    body = email.clean_text or "(empty body)"
    if len(body) > MAX_CLASSIFIED_BODY_CHARS:
        body = body[:MAX_CLASSIFIED_BODY_CHARS] + "\n[... the rest of the mail is left out]"
    return "Email Metadata:\n" + "\n".join(header_lines) + "\n\nCleaned Body:\n" + body


# The classifier decides from the start of a mail; a long one is cut so it cannot cost an unbounded prompt.
MAX_CLASSIFIED_BODY_CHARS = 20_000


class ClassificationError(RuntimeError):
    """The classifier could not decide (LLM error, no key, an unusable answer). Not the same as "not important"."""


async def classify_email_importance(email: ProcessedEmail) -> Importance | None:
    """Return the summary (an ``Importance`` str with ``.urgent``) when the email
    should be surfaced; None when it is not important. One LLM call decides both.

    Raises ``ClassificationError`` when it could not decide, so the caller can try again instead of treating the mail
    as seen."""

    settings = get_settings()
    api_key = settings.openrouter_api_key
    model = settings.email_classifier_model

    if not api_key:
        raise ClassificationError("OpenRouter API key missing")

    user_payload = _format_email_payload(email)
    messages = [{"role": "user", "content": user_payload}]

    try:
        response = await request_chat_completion(
            model=model,
            messages=messages,
            system=_SYSTEM_PROMPT,
            api_key=api_key,
            tools=[_TOOL_SCHEMA],
        )
    except OpenRouterError as exc:
        raise ClassificationError(f"LLM call failed: {exc}") from exc
    except Exception as exc:  # pragma: no cover - defensive
        raise ClassificationError(f"unexpected error: {exc}") from exc

    choice = (response.get("choices") or [{}])[0]
    message = choice.get("message") or {}
    tool_calls = message.get("tool_calls") or []

    for tool_call in tool_calls:
        function_block = tool_call.get("function") or {}
        if function_block.get("name") != _TOOL_NAME:
            continue

        raw_arguments = function_block.get("arguments")
        arguments = _coerce_arguments(raw_arguments)
        if arguments is None:
            raise ClassificationError("the importance tool returned invalid arguments")

        important = bool(arguments.get("important"))
        summary = arguments.get("summary")

        if not important:
            return None

        if not isinstance(summary, str) or not summary.strip():
            raise ClassificationError("the importance tool marked the email important without a summary")

        # Missing or non-boolean urgency counts as urgent: never hold what might be time-sensitive.
        urgent = arguments.get("urgent")
        return Importance(summary.strip(), urgent if isinstance(urgent, bool) else True)

    raise ClassificationError("the model did not call the importance tool")


def _coerce_arguments(raw: Any) -> dict[str, Any] | None:
    if raw is None:
        return {}
    if isinstance(raw, dict):
        return raw
    if isinstance(raw, str):
        if not raw.strip():
            return {}
        try:
            parsed = json.loads(raw)
        except json.JSONDecodeError:
            return None
        return parsed if isinstance(parsed, dict) else None
    return None


__all__ = ["ClassificationError", "Importance", "classify_email_importance"]
