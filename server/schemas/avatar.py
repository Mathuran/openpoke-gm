"""The avatar's event, as sent over the stream.

An ``AgentEvent`` is a signal for the UI only. It says what background work is going on (the execution
agents' LLM calls and tool calls) so the avatar can act it out. It is not an ``InboundEvent`` (nothing
here wakes the interaction agent), it is never put on the event queue, and it is not written to the activity feed.
web/lib/avatar/types.ts mirrors these types; test_avatar.py fails if the two drift apart.
"""

from __future__ import annotations

from typing import Literal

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
    tool: str | None = None  # internal name, used by the UI only to pick a pose; never shown
    label: str | None = None  # plain words for the caption
    text: str | None = None  # reserved: a reply to the user is not animated, so nothing sends it today
