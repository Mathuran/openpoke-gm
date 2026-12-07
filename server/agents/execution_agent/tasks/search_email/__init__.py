"""Email search task package."""

from .schemas import SEARCH_TOOL_NAME, TASK_TOOL_NAME, TaskEmailSearchPayload, get_schemas
from .tool import EmailSearchToolResult, GmailSearchEmail, build_registry, task_email_search

__all__ = [
    "SEARCH_TOOL_NAME",
    "TASK_TOOL_NAME",
    "EmailSearchToolResult",
    "GmailSearchEmail",
    "TaskEmailSearchPayload",
    "build_registry",
    "get_schemas",
    "task_email_search",
]
