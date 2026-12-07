"""The tool schema the search_email task's own LLM sees for fetching Gmail messages.

The call itself is made by ``tool.py`` (``execute_gmail_tool``); this module only holds the schema, which is not
exposed as a public tool to execution agents.
"""

from __future__ import annotations

# Schema for the internal LLM to call gmail_fetch_emails
GMAIL_FETCH_EMAILS_SCHEMA = {
    "type": "function",
    "function": {
        "name": "gmail_fetch_emails",
        "description": "Search Gmail and retrieve matching messages",
        "parameters": {
            "type": "object",
            "properties": {
                "query": {
                    "type": "string",
                    "description": "Gmail search query (same syntax as Gmail UI).",
                },
                "max_results": {
                    "type": "integer",
                    "description": "Maximum number of emails to return. Default: 10. Use higher values (20-50) only when absolutely necessary for comprehensive searches like 'all important emails this month'.",
                    "minimum": 1,
                    "maximum": 100,
                },
                "include_spam_trash": {
                    "type": "boolean",
                    "description": "Include spam and trash messages. Default: false.",
                },
            },
            "additionalProperties": False,
        },
    },
}


__all__ = [
    "GMAIL_FETCH_EMAILS_SCHEMA",
]
