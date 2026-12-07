"""Avatar events: what the background work looks like to the UI.

The avatar acts out what the execution agents (the background helpers) are doing, so it needs a feed
of small events. Replying to the user is not animated: the talker emits nothing, and a turn that
dispatches no helper leaves the avatar idle.

A stretch of background work runs from the first execution starting to the last one ending. Helpers
outlive the talker turn that started them and often overlap, so a counter (``executions_running``)
decides the edges: ``run_started`` goes out on 0 -> 1, and ``run_finished`` on 1 -> 0, or ``error``
instead when any execution in the stretch failed. (Elsewhere "run" means one agent's current request;
here it means the whole stretch, because that is what the avatar shows.)

``AvatarBus`` keeps the last ``HISTORY`` events in memory (nothing is written to disk) and fans each
new one out to the live streams. A stream that reconnects with ``Last-Event-ID`` is sent what it
missed; a first connection is sent only the current stretch, if one is going on.

Events carry a plain-words ``label`` and the internal ``tool`` name for picking a pose. Labels never
use the words the user does not see ("agent", "tool", "roster") and never mention the calendar:
OpenPoke reads email only. Nothing from an email or a tool's arguments goes into an event.

Mock mode (``OPENPOKE_AVATAR_MOCK=1``): while at least one stream is open, a scripted demo of
background work plays, through the same ``work_scope`` the real agents use.
"""

from __future__ import annotations

import asyncio
import itertools
import json
from collections import deque
from contextlib import contextmanager
from datetime import datetime, timezone
from typing import AsyncIterator, Awaitable, Callable, Deque, Dict, Iterator, List, Optional

from ..logging_config import logger
from ..models.avatar import AgentEvent, AgentEventType

HISTORY = 200  # events kept for replay
SUBSCRIBER_QUEUE = 100  # a stream that cannot keep up loses its oldest events
PING_SECONDS = 15.0  # idle streams send a comment this often, so proxies keep them open
POLL_SECONDS = 1.0  # how often an idle stream checks that the browser is still there

# Plain words for the caption, by tool. A tool missing here still gets DEFAULT_TOOL_LABEL.
TOOL_LABELS: Dict[str, str] = {
    "task_email_search": "Searching your inbox…",
    "gmail_fetch_emails": "Searching your inbox…",
    "gmail_search_people": "Looking up contacts…",
    "gmail_get_contacts": "Looking up contacts…",
    "gmail_get_people": "Looking up contacts…",
    "gmail_list_drafts": "Checking your drafts…",
    "gmail_create_draft": "Drafting an email…",
    "gmail_update_draft": "Editing a draft…",
    "gmail_delete_draft": "Removing a draft…",
    "gmail_execute_draft": "Sending an email…",
    "gmail_reply_to_thread": "Replying to an email…",
    "gmail_forward_email": "Forwarding an email…",
    "createTrigger": "Setting a reminder…",
    "updateTrigger": "Updating a reminder…",
    "listTriggers": "Checking your reminders…",
    "search_agent_history": "Checking earlier work…",
}
DEFAULT_TOOL_LABEL = "Working on it…"
EVENT_LABELS: Dict[str, str] = {
    "run_started": "Getting started…",
    "thinking": "Thinking it over…",
    "run_finished": "All done",
    "error": "That didn't work",
}


def label_for(tool: Optional[str]) -> str:
    """The caption for a tool call; never the raw tool name."""

    return TOOL_LABELS.get(tool or "", DEFAULT_TOOL_LABEL)


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


class WorkScope:
    """Handle yielded by ``work_scope``; call ``fail()`` when the work did not succeed."""

    def __init__(self) -> None:
        self.failed = False

    def fail(self) -> None:
        self.failed = True


class AvatarBus:
    """Ring buffer of recent events plus the live streams."""

    def __init__(self, history: int = HISTORY, mock_step_seconds: float = 1.6) -> None:
        self._events: Deque[AgentEvent] = deque(maxlen=history)
        self._ids = itertools.count(1)
        self._subscribers: List[asyncio.Queue] = []
        self.executions_running = 0
        self._failed = False  # an execution in the current stretch failed
        self.mock_step_seconds = mock_step_seconds
        self._mock_viewers = 0
        self._mock_task: Optional[asyncio.Task] = None

    # -- emitting ----------------------------------------------------------------------------
    def emit(
        self,
        type: AgentEventType,
        tool: Optional[str] = None,
        label: Optional[str] = None,
        text: Optional[str] = None,
    ) -> Optional[AgentEvent]:
        """Add an event and send it to every stream. Never raises: the avatar must not break a turn."""

        try:
            if label is None:
                label = label_for(tool) if type in ("tool_started", "tool_finished") else EVENT_LABELS.get(type)
            event = AgentEvent(id=str(next(self._ids)), ts=_now(), type=type, tool=tool, label=label, text=text)
            self._events.append(event)
            for queue in list(self._subscribers):
                self._deliver(queue, event)
            return event
        except Exception:  # pragma: no cover - defensive
            logger.exception("avatar event failed", extra={"type": type})
            return None

    @staticmethod
    def _deliver(queue: asyncio.Queue, event: AgentEvent) -> None:
        try:
            queue.put_nowait(event)
        except asyncio.QueueFull:
            try:
                queue.get_nowait()  # drop the oldest
            except asyncio.QueueEmpty:  # pragma: no cover - raced with the reader
                pass
            queue.put_nowait(event)

    # -- the stretch of work -----------------------------------------------------------------
    def work_started(self) -> None:
        """One execution began. The first one of a stretch emits ``run_started``."""

        self.executions_running += 1
        if self.executions_running == 1:
            self._failed = False
            self.emit("run_started")

    def work_finished(self, failed: bool = False) -> None:
        """One execution ended. The last one of a stretch emits ``run_finished``, or ``error``."""

        if self.executions_running == 0:  # unbalanced call: ignore rather than go negative
            return
        self._failed = self._failed or failed
        self.executions_running -= 1
        if self.executions_running == 0:
            self.emit("error" if self._failed else "run_finished")

    @contextmanager
    def work_scope(self) -> Iterator[WorkScope]:
        """Bracket one execution. An exception counts as a failure; a cancellation does not."""

        scope = WorkScope()
        self.work_started()
        try:
            yield scope
        except asyncio.CancelledError:
            raise
        except BaseException:
            scope.fail()
            raise
        finally:
            self.work_finished(failed=scope.failed)

    # -- reading -----------------------------------------------------------------------------
    def events_after(self, last_id: Optional[int]) -> List[AgentEvent]:
        """What a stream sends first. After a reconnect: everything newer than ``last_id``. On a first
        connection: the current stretch of work (from its ``run_started``), or nothing when idle."""

        events = list(self._events)
        if last_id is not None:
            return [e for e in events if int(e.id) > last_id]
        if self.executions_running == 0:
            return []
        start = max((i for i, e in enumerate(events) if e.type == "run_started"), default=0)
        return events[start:]

    @contextmanager
    def subscribe(self) -> Iterator[asyncio.Queue]:
        queue: asyncio.Queue = asyncio.Queue(maxsize=SUBSCRIBER_QUEUE)
        self._subscribers.append(queue)
        try:
            yield queue
        finally:
            if queue in self._subscribers:
                self._subscribers.remove(queue)

    @property
    def last_id(self) -> int:
        return int(self._events[-1].id) if self._events else 0

    @property
    def subscriber_count(self) -> int:
        return len(self._subscribers)

    # -- mock mode ---------------------------------------------------------------------------
    def mock_attach(self) -> None:
        """A stream opened in mock mode. The demo plays while at least one stream is open."""

        self._mock_viewers += 1
        if self._mock_task is None or self._mock_task.done():
            self._mock_task = asyncio.create_task(self._play_mock())

    def mock_detach(self) -> None:
        self._mock_viewers = max(0, self._mock_viewers - 1)
        if self._mock_viewers == 0 and self._mock_task is not None:
            self._mock_task.cancel()
            self._mock_task = None

    async def _beat(self, steps: float = 1.0) -> None:
        await asyncio.sleep(self.mock_step_seconds * steps)

    async def _play_mock(self) -> None:
        """Endless scripted demo: look up mail and contacts, draft, finish; every third time one fails."""

        n = 0
        try:
            while True:
                n += 1
                with self.work_scope() as work:
                    await self._beat()
                    self.emit("thinking")
                    await self._beat()
                    for tool in ("task_email_search", "gmail_get_contacts"):
                        self.emit("tool_started", tool=tool)
                        await self._beat(1.5)
                        self.emit("tool_finished", tool=tool)
                    if n % 3 == 0:
                        work.fail()
                    else:
                        self.emit("thinking")
                        await self._beat()
                        self.emit("tool_started", tool="gmail_create_draft")
                        await self._beat(1.5)
                        self.emit("tool_finished", tool="gmail_create_draft")
                await self._beat(3)
        except asyncio.CancelledError:
            raise  # work_scope has already closed any stretch the demo had open


_bus: Optional[AvatarBus] = None


def get_avatar_bus() -> AvatarBus:
    global _bus
    if _bus is None:
        _bus = AvatarBus()
    return _bus


def set_avatar_bus(bus: Optional[AvatarBus]) -> None:
    """Replace the module bus (tests)."""

    global _bus
    _bus = bus


def sse_frame(event: AgentEvent) -> str:
    return f"id: {event.id}\ndata: {json.dumps(event.model_dump(exclude_none=True), separators=(',', ':'))}\n\n"


def _parse_id(value: Optional[str]) -> Optional[int]:
    try:
        return int(value) if value is not None and value.strip() else None
    except ValueError:
        return None


async def event_stream(
    bus: AvatarBus,
    after: Optional[str],
    is_disconnected: Callable[[], Awaitable[bool]],
    mock: bool = False,
    ping_seconds: float = PING_SECONDS,
    poll_seconds: float = POLL_SECONDS,
) -> AsyncIterator[str]:
    """Server-sent events for one browser. Ends when the browser goes away; always unsubscribes."""

    if mock:
        bus.mock_attach()
    try:
        with bus.subscribe() as queue:  # subscribe before reading history, so nothing falls in the gap
            last_sent = _parse_id(after)
            for event in bus.events_after(last_sent):
                last_sent = int(event.id)
                yield sse_frame(event)
            idle = 0.0
            while True:
                try:
                    event = await asyncio.wait_for(queue.get(), timeout=poll_seconds)
                except asyncio.TimeoutError:
                    if await is_disconnected():
                        return
                    idle += poll_seconds
                    if idle >= ping_seconds:
                        idle = 0.0
                        yield ": ping\n\n"
                    continue
                idle = 0.0
                if last_sent is not None and int(event.id) <= last_sent:
                    continue  # already sent from history
                last_sent = int(event.id)
                yield sse_frame(event)
                if await is_disconnected():
                    return
    except Exception:
        logger.exception("avatar stream failed")
        failure = AgentEvent(id=str(bus.last_id + 1), ts=_now(), type="error", label=EVENT_LABELS["error"])
        yield sse_frame(failure)
    finally:
        if mock:
            bus.mock_detach()


__all__ = [
    "AvatarBus",
    "DEFAULT_TOOL_LABEL",
    "EVENT_LABELS",
    "TOOL_LABELS",
    "WorkScope",
    "event_stream",
    "get_avatar_bus",
    "label_for",
    "set_avatar_bus",
    "sse_frame",
]
