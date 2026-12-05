"""Single inbound queue per conversation: the only way to wake the talker.

Every source (user chat, execution-agent batches, trigger results, watcher
alerts, heartbeat) becomes an ``InboundEvent``. One consumer task turns queued
events into talker turns, so at most one turn runs at a time.

Grouping rules:
- User messages are never delayed: if one is pending, a turn starts at once
  with everything pending.
- Otherwise the consumer waits an adaptive settle window so a burst of
  results becomes one turn: it closes after ``quiet_seconds`` with no new event
  (default 0.3 s), and never stays open longer than ``settle_seconds``
  (default 1.5 s). A lone result waits about 0.3 s; a burst still groups. A user
  message arriving during the window ends it early.
- Non-urgent events (low-urgency watcher alerts) never start a turn on their
  own; they ride along with the next turn that does start.
- Agent results wait for sibling work: if the only things queued are
  execution-agent results and another execution agent is still running, the
  turn waits for it (at most ``agent_wait_seconds``, default 10 s) so both
  results reach the talker together. Without this, a result that queued up
  during a user turn starts one talker turn, and a request that turn made to
  the same agent finishes a second later and starts another, so the user is
  told the same thing twice. A user message or any other event ends the wait.

Mid-turn steering: while a turn runs, ``drain_user_events()`` hands the running
turn any user messages that arrived since it started. Only the running turn may
drain; the consumer never sees events that were already taken.

Exactly-once handling: taking a batch, setting the turn flag, and clearing it
again all happen under one lock, and ``drain_user_events`` only runs while the
flag is set. So every event lands in exactly one place: a turn's starting
batch, a running turn's steering drain, or the queue for the next turn. A
message that arrives as a turn ends stays queued and starts the next turn.
If a turn fails after steering took user messages, the runtime hands them back
with ``requeue`` (once) so they are not silently dropped.
"""

from __future__ import annotations

import asyncio
import os
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Awaitable, Callable, List, Literal, Optional

from ...logging_config import logger
from ...utils.turn_context import turn_scope

EventKind = Literal["user", "agent", "trigger", "watcher", "heartbeat"]


def _now() -> datetime:
    return datetime.now(timezone.utc)


@dataclass
class InboundEvent:
    kind: EventKind
    text: str
    urgent: bool = True
    received_at: datetime = field(default_factory=_now)
    # Set once the event is written to the conversation log, so a requeued
    # event is not logged twice; ``attempts`` caps requeues at one.
    recorded: bool = False
    attempts: int = 0


TurnRunner = Callable[[List[InboundEvent]], Awaitable[None]]


async def _default_runner(events: List[InboundEvent]) -> None:
    from ...agents.interaction_agent.runtime import InteractionAgentRuntime

    runtime = InteractionAgentRuntime()
    await runtime.handle_events(events)


def _env_float(name: str, default: float) -> float:
    try:
        return float(os.getenv(name, str(default)))
    except ValueError:
        return default


def _default_settle() -> float:
    return _env_float("OPENPOKE_INBOX_SETTLE_SECONDS", 1.5)


def _default_quiet() -> float:
    return _env_float("OPENPOKE_INBOX_QUIET_SECONDS", 0.3)


def _default_agent_wait() -> float:
    return _env_float("OPENPOKE_INBOX_AGENT_WAIT_SECONDS", 10.0)


def _default_executions_running() -> int:
    """Execution agents the talker started that have not finished yet."""

    try:
        from ...agents.interaction_agent.tools import _EXECUTION_BATCH_MANAGER

        return len(_EXECUTION_BATCH_MANAGER.get_pending_executions())
    except Exception:  # pragma: no cover - defensive: never block a turn on this
        return 0


_AGENT_WAIT_POLL_SECONDS = 0.1


class Inbox:
    """Queue plus single consumer for one conversation."""

    def __init__(
        self,
        runner: Optional[TurnRunner] = None,
        settle_seconds: Optional[float] = None,
        quiet_seconds: Optional[float] = None,
        agent_wait_seconds: Optional[float] = None,
        executions_running: Optional[Callable[[], int]] = None,
    ) -> None:
        self._runner: TurnRunner = runner or _default_runner
        self.agent_wait_seconds = _default_agent_wait() if agent_wait_seconds is None else agent_wait_seconds
        self._executions_running = executions_running or _default_executions_running
        self.settle_seconds = _default_settle() if settle_seconds is None else settle_seconds
        quiet = _default_quiet() if quiet_seconds is None else quiet_seconds
        # The quiet gap can never exceed the window itself.
        self.quiet_seconds = max(0.0, min(quiet, self.settle_seconds))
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

    async def requeue(self, events: List[InboundEvent]) -> List[InboundEvent]:
        """Put events a failed turn had taken back at the front of the queue.

        Each event is requeued at most once, so a turn that keeps failing cannot
        loop forever. Returns the events that were dropped instead.
        """

        keep = [e for e in events if e.attempts < 1]
        dropped = [e for e in events if e.attempts >= 1]
        for e in keep:
            e.attempts += 1
        if keep:
            async with self._lock:
                self._pending = keep + self._pending
            self._wakeup.set()
            self._ensure_consumer()
        for e in dropped:
            logger.error("inbox event dropped after a failed retry", extra={"kind": e.kind})
        return dropped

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

    def _only_agent_results(self) -> bool:
        urgent = [e for e in self._pending if e.urgent]
        return bool(urgent) and all(e.kind == "agent" for e in urgent)

    async def _wait_for_running_agents(self) -> None:
        """Hold a results-only turn while sibling execution agents finish (capped)."""

        if self.agent_wait_seconds <= 0 or not self._only_agent_results():
            return
        # send_message_to_agent starts each execution as a task; give tasks the
        # last turn just created one loop step to register as running.
        await asyncio.sleep(0)
        if self._executions_running() <= 0:
            return
        loop = asyncio.get_running_loop()
        deadline = loop.time() + self.agent_wait_seconds
        while self._only_agent_results() and self._executions_running() > 0:
            remaining = deadline - loop.time()
            if remaining <= 0:
                logger.info("inbox: agent results waited the full cap; starting the turn")
                return
            # A finishing agent submits its result in the same event-loop step
            # that clears it from the running set, so polling cannot miss it.
            await self._wait_for_change(min(_AGENT_WAIT_POLL_SECONDS, remaining))

    async def _wait_for_change(self, timeout: Optional[float]) -> bool:
        """Wait for a submit; True if one arrived, False on timeout."""

        self._wakeup.clear()
        try:
            if timeout is None:
                await self._wakeup.wait()
            else:
                await asyncio.wait_for(self._wakeup.wait(), timeout)
            return True
        except asyncio.TimeoutError:
            return False

    async def _consume(self) -> None:
        while True:
            # Idle until there is something urgent (held alerts don't start turns).
            while not self._has_urgent():
                await self._wait_for_change(None)

            # Adaptive settle window for bursts: close after a quiet gap, never
            # later than settle_seconds; a user message cuts it short.
            if not self._has_user() and self.settle_seconds > 0:
                loop = asyncio.get_running_loop()
                deadline = loop.time() + self.settle_seconds
                while not self._has_user():
                    remaining = deadline - loop.time()
                    if remaining <= 0:
                        break
                    gap = min(self.quiet_seconds or remaining, remaining)
                    if not await self._wait_for_change(gap):
                        break  # quiet for a full gap: the burst is over

            await self._wait_for_running_agents()

            async with self._lock:
                batch = self._pending
                self._pending = []
                self._turn_running = bool(batch)
            if not batch:
                continue

            self.turns_started += 1
            try:
                # Everything the turn does, and every execution agent it spawns
                # (asyncio tasks copy the context), carries this turn id.
                with turn_scope():
                    await self._runner(batch)
            except Exception as exc:  # pragma: no cover - defensive
                logger.error("inbox turn failed", extra={"error": str(exc)})
            finally:
                # Same lock as taking a batch: steering can't drain after this
                # point, so anything still queued belongs to the next turn.
                async with self._lock:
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


async def requeue(events: List[InboundEvent]) -> List[InboundEvent]:
    return await get_inbox().requeue(events)
