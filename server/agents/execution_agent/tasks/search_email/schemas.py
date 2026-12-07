"""Schemas for the email search task tools."""

from __future__ import annotations

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from server import wire

TASK_TOOL_NAME = wire.SEARCH_EMAIL
SEARCH_TOOL_NAME = "gmail_fetch_emails"
COMPLETE_TOOL_NAME = "return_search_results"

_SCHEMAS: list[dict[str, Any]] = [
    {
        "type": "function",
        "function": {
            "name": TASK_TOOL_NAME,
            "description": "Expand a raw Gmail search request into multiple targeted queries and return relevant emails.",
            "parameters": {
                "type": "object",
                "properties": {
                    "search_query": {
                        "type": "string",
                        "description": "Raw search request describing the emails to find.",
                    },
                },
                "required": ["search_query"],
                "additionalProperties": False,
            },
        },
    }
]


class GmailSearchEmail(BaseModel):
    """Clean email representation with enhanced content processing."""

    model_config = ConfigDict(extra="ignore", frozen=True)

    # Core identifiers
    id: str  # message_id from Gmail API
    thread_id: str | None = None
    query: str  # The search query that found this email

    # Email metadata
    subject: str
    sender: str
    recipient: str  # to field
    timestamp: datetime
    label_ids: list[str] = Field(default_factory=list)

    # Clean content (primary field for LLM consumption)
    clean_text: str  # Processed, readable email content

    # Attachment information
    has_attachments: bool = False
    attachment_count: int = 0
    attachment_filenames: list[str] = Field(default_factory=list)


class EmailSearchToolResult(BaseModel):
    """Structured payload for each tool-call response."""

    status: Literal["success", "error"]
    query: str | None = None
    result_count: int | None = None
    next_page_token: str | None = None
    messages: list[GmailSearchEmail] = Field(default_factory=list)
    error: str | None = None


class TaskEmailSearchPayload(BaseModel):
    """Envelope for the final email selection."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    emails: list[GmailSearchEmail]


_COMPLETION_SCHEMAS: list[dict[str, Any]] = [
    {
        "type": "function",
        "function": {
            "name": COMPLETE_TOOL_NAME,
            "description": "Return the final list of relevant Gmail message ids that match the search criteria.",
            "parameters": {
                "type": "object",
                "properties": {
                    "message_ids": {
                        "type": "array",
                        "description": "List of Gmail message ids deemed relevant.",
                        "items": {"type": "string"},
                    },
                },
                "required": ["message_ids"],
                "additionalProperties": False,
            },
        },
    }
]


def build_completion_schema() -> dict[str, Any]:
    return _COMPLETION_SCHEMAS[0]


def build_schemas() -> list[dict[str, Any]]:
    """Return the JSON schema for the email search task."""

    return _SCHEMAS


__all__ = [
    "COMPLETE_TOOL_NAME",
    "SEARCH_TOOL_NAME",
    "TASK_TOOL_NAME",
    "EmailSearchToolResult",
    "GmailSearchEmail",
    "TaskEmailSearchPayload",
    "build_completion_schema",
    "build_schemas",
]
