"""Fold a finished execution run back into the agent's directory card.

Shared by both ways an agent runs: the interaction agent's
``send_message_to_agent`` and the trigger scheduler. Without the trigger path,
a recurring agent's card would never learn from its own runs.
"""

from __future__ import annotations

from typing import Any

from ..conversation import get_conversation_log
from . import get_agent_directory, get_execution_agent_log_store

_GROUNDING_USER_MESSAGES = 200


def alias_grounding(agent_name: str, instructions: str) -> list[str]:
    """The user's own words an alias must come from: instructions sent to this
    agent plus recent user messages. Never tool output or email bodies."""
    texts = [instructions]
    try:
        texts += [p for tag, _, p in get_execution_agent_log_store().iter_entries(agent_name) if tag == "agent_request"]
    except Exception:
        pass
    try:
        users = [p for tag, _, p in get_conversation_log().iter_entries() if tag == "user_message"]
        texts += users[-_GROUNDING_USER_MESSAGES:]
    except Exception:
        pass
    return texts


def record_execution_result(agent_name: str, instructions: str, result: Any) -> None:
    """Update the card from a successful ``ExecutionResult`` (no-op on failure).

    Entities are read from the tool *arguments* (recipient addresses, subjects),
    not the tool names: names like ``gmail_send`` carry no entity.
    """
    if not getattr(result, "success", False):
        return
    get_agent_directory().record_result(
        agent_name,
        result.response or "",
        list(getattr(result, "tool_args", None) or []),
        grounding=alias_grounding(agent_name, instructions),
    )
