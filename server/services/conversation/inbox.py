"""Single inbound queue per conversation: the only way to wake the talker.

Every source (user chat, execution-agent batches, trigger results, watcher
alerts, heartbeat) becomes an ``InboundEvent``. One consumer task turns queued
events into talker turns, so at most one turn runs at a time.

Grouping rules:
- User messages are never delayed: if one is pending, a turn starts at once
  with everything pending.
- Otherwise the consumer waits a settle window (``settle_seconds``) so a burst
  of results becomes one turn. A user message arriving during the window ends
  it early.
- Non-urgent events (low-urgency watcher alerts) never start a turn on their
  own; they ride along with the next turn that does start.

Mid-turn steering: while a turn runs, ``drain_user_events()`` hands the running
turn any user messages that arrived since it started. Only the running turn may
drain; the consumer never sees events that were already taken (one lock).
"""

from __future__ import annotations

import asyncio
import os
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Awaitable, Callable, List, Literal, Optional

from ...logging_config import logger

EventKind = Literal["user", "agent", "trigger", "watcher", "heartbeat"]


def _now() -> datetime:
    return datetime.now(timezone.utc)


@dataclass
class InboundEvent:
    kind: EventKind
    text: str
    urgent: bool = True
    received_at: datetime = field(default_factory=_now)


TurnRunner = Callable[[List[InboundEvent]], Awaitable[None]]


async def _default_runner(events: List[InboundEvent]) -> None:
    from ...agents.interaction_agent.runtime import InteractionAgentRuntime

    runtime = InteractionAgentRuntime()
    await runtime.handle_events(events)


def _default_settle() -> float:
    try:
        return float(os.getenv("OPENPOKE_INBOX_SETTLE_SECONDS", "1.5"))
    except ValueError:
        return 1.5


class Inbox:
    """Queue plus single consumer for one conversation."""

    def __init__(
        self,
        runner: Optional[TurnRunner] = None,
        settle_seconds: Optional[float] = None,
    ) -> None:
        self._runner: TurnRunner = runner or _default_runner
        self.settle_seconds = _default_settle() if settle_seconds is None else settle_seconds
        self._pending: List[InboundEvent] = []
        self._lock = asyncio.Lock()
        self._wakeup = asyncio.Event()
        self._consumer: Optional[asyncio.Task] = None
        self._turn_running = False
        self.turns_started = 0  # observability / benchmark counter
        self.last_user_at: Optional[datetime] = None

    # ---- producer side -------------------------------------------------
    async def submit(self, event: InboundEvent) -> None:
        if event.kind == "user":
            self.last_user_at = event.received_at
        async with self._lock:
            self._pending.append(event)
        self._wakeup.set()
        self._ensure_consumer()

    def _ensure_consumer(self) -> None:
        if self._consumer is None or self._consumer.done():
            self._consumer = asyncio.get_running_loop().create_task(
                self._consume(), name="conversation-inbox"
            )

    # ---- steering ------------------------------------------------------
    def drain_user_events(self) -> List[InboundEvent]:
        """Non-blocking: take pending user events. Only valid inside a running turn."""

        if not self._turn_running:
            return []
        # Lock-free is safe: all access happens on the event loop thread and
        # this function never awaits, so it cannot interleave with a locked block.
        taken = [e for e in self._pending if e.kind == "user"]
        if taken:
            self._pending = [e for e in self._pending if e.kind != "user"]
        return taken

    @property
    def turn_running(self) -> bool:
        return self._turn_running

    def pending(self) -> List[InboundEvent]:
        return list(self._pending)

    # ---- consumer ------------------------------------------------------
    def _has_user(self) -> bool:
        return any(e.kind == "user" for e in self._pending)

    def _has_urgent(self) -> bool:
        return any(e.urgent for e in self._pending)

    async def _wait_for_change(self, timeout: Optional[float]) -> None:
        self._wakeup.clear()
        try:
            if timeout is None:
                await self._wakeup.wait()
            else:
                await asyncio.wait_for(self._wakeup.wait(), timeout)
        except asyncio.TimeoutError:
            pass

    async def _consume(self) -> None:
        while True:
            # Idle until there is something urgent (held alerts don't start turns).
            while not self._has_urgent():
                await self._wait_for_change(None)

            # Settle window for bursts, cut short by a user message.
            if not self._has_user() and self.settle_seconds > 0:
                deadline = asyncio.get_running_loop().time() + self.settle_seconds
                while not self._has_user():
                    remaining = deadline - asyncio.get_running_loop().time()
                    if remaining <= 0:
                        break
                    await self._wait_for_change(remaining)

            async with self._lock:
                batch = self._pending
                self._pending = []
                self._turn_running = True
            if not batch:
                self._turn_running = False
                continue

            self.turns_started += 1
            try:
                await self._runner(batch)
            except Exception as exc:  # pragma: no cover - defensive
                logger.error("inbox turn failed", extra={"error": str(exc)})
            finally:
                self._turn_running = False

    async def close(self) -> None:
        if self._consumer is not None:
            self._consumer.cancel()
            try:
                await self._consumer
            except (asyncio.CancelledError, Exception):
                pass
            self._consumer = None


_inbox: Optional[Inbox] = None


def get_inbox() -> Inbox:
    global _inbox
    if _inbox is None:
        _inbox = Inbox()
    return _inbox


def set_inbox(inbox: Optional[Inbox]) -> None:
    """Replace the module inbox (tests, benchmark)."""

    global _inbox
    _inbox = inbox


async def submit(event: InboundEvent) -> None:
    await get_inbox().submit(event)


def drain_user_events() -> List[InboundEvent]:
    return get_inbox().drain_user_events()
