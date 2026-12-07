"""Email search task package."""

from .schemas import SEARCH_TOOL_NAME, TASK_TOOL_NAME, TaskEmailSearchPayload, build_schemas
from .tool import EmailSearchToolResult, GmailSearchEmail, build_registry, search_email

__all__ = [
    "SEARCH_TOOL_NAME",
    "TASK_TOOL_NAME",
    "EmailSearchToolResult",
    "GmailSearchEmail",
    "TaskEmailSearchPayload",
    "build_registry",
    "build_schemas",
    "search_email",
]
