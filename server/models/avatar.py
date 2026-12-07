"""The avatar's event, as sent over the stream.

An ``AgentEvent`` is a signal for the UI only. It says what background work is going on (the execution
agents' LLM calls and tool calls) so the avatar can act it out. It is not an ``InboundEvent`` (nothing
here wakes the talker), it is never queued to the inbox, and it is not written to the activity feed.
web/lib/avatar/types.ts mirrors these types; test_avatar.py fails if the two drift apart.
"""

from __future__ import annotations

from typing import Literal, Optional

from pydantic import BaseModel

AgentEventType = Literal[
    "run_started",
    "thinking",
    "tool_started",
    "tool_finished",
    "text_delta",
    "run_finished",
    "error",
]


class AgentEvent(BaseModel):
    id: str  # decimal counter; the stream's Last-Event-ID
    ts: str  # ISO-8601 UTC, like the activity feed's rows
    type: AgentEventType
    tool: Optional[str] = None  # internal name, used by the UI only to pick a pose; never shown
    label: Optional[str] = None  # plain words for the caption
    text: Optional[str] = None  # reserved: a reply to the user is not animated, so nothing sends it today
