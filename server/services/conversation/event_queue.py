"""Single inbound queue per conversation: the only way to wake the interaction agent.

Every source (user chat, execution-agent batches, trigger results, watcher
alerts, heartbeat) becomes an ``InboundEvent``. One consumer task turns queued
events into interaction agent turns, so at most one turn runs at a time.

Grouping rules:
- A turn does not start while the user is still writing: it waits until
  ``user_quiet_seconds`` (default 1 s) have passed since their last message and
  no typing signal is live (``note_typing``, which lasts ``TYPING_SECONDS``),
  but never longer than ``max_hold_seconds`` (default 10 s). Quick follow-ups
  then reach the interaction agent together. ``user_quiet_seconds=0`` turns this off.
  A message that arrives while a turn runs is not held (see steering below).
- Without a user message pending, the consumer waits an adaptive settle window so a burst of
  results becomes one turn: it closes after ``quiet_seconds`` with no new event
  (default 0.3 s), and never stays open longer than ``settle_seconds``
  (default 1.5 s). A lone result waits about 0.3 s; a burst still groups. A user
  message arriving during the window ends it early.
- Non-urgent events (low-urgency watcher alerts) never start a turn on their
  own; they ride along with the next turn that does start.
- Agent results wait for follow-up work: if the only things queued are
  execution-agent results and one of those agents is working again, the
  turn waits for it (at most ``agent_wait_seconds``, default 10 s) so both
  results reach the interaction agent together. Without this, a result that queued up
  during a user turn starts one interaction agent turn, and a request that turn made to
  the same agent finishes a second later and starts another, so the user is
  told the same thing twice. Other agents' work is not waited for, so unrelated
  answers go out as they are ready. A user message or any other event ends the
  wait.

Mid-turn steering: while a turn runs, ``drain_user_events()`` hands the running
turn any user messages that arrived since it started. Only the running turn may
drain; the consumer never sees events that were already taken.

Taking events: taking a batch, setting the turn flag, and clearing it again all
happen under one lock, and ``drain_user_events`` only runs while the flag is set.
So every event is taken exactly once: by a turn's starting batch, by a running
turn's steering drain, or it stays queued for the next turn.

Failed turns: this is not exactly-once processing. The runtime uses ``requeue``
to retry, once, only what no tool has acted on: the starting events if the turn
ran no tool, and each steered message that no tool ran after. When it gives
something up, including after a second failure, it tells the user.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Literal

from ...config import env
from ...logging_config import logger
from ...utils.turn_context import turn_scope

EventKind = Literal["user", "execution", "trigger", "watcher", "heartbeat"]


def _now() -> datetime:
    return datetime.now(UTC)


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
    agents: tuple = ()  # for results: the execution agents that produced them


TurnRunner = Callable[[list[InboundEvent]], Awaitable[None]]


async def _default_runner(events: list[InboundEvent]) -> None:
    from ...agents.interaction_agent.runtime import InteractionAgentRuntime

    runtime = InteractionAgentRuntime()
    await runtime.handle_events(events)


def _env_float(name: str, default: float, *, legacy: str) -> float:
    try:
        return float(env(name, str(default), legacy=legacy))
    except ValueError:
        return default


def _default_settle() -> float:
    return _env_float("OPENPOKE_EVENT_QUEUE_SETTLE_SECONDS", 1.5, legacy="OPENPOKE_INBOX_SETTLE_SECONDS")


def _default_quiet() -> float:
    return _env_float("OPENPOKE_EVENT_QUEUE_QUIET_SECONDS", 0.3, legacy="OPENPOKE_INBOX_QUIET_SECONDS")


def _default_agent_wait() -> float:
    return _env_float("OPENPOKE_EVENT_QUEUE_AGENT_WAIT_SECONDS", 10.0, legacy="OPENPOKE_INBOX_AGENT_WAIT_SECONDS")


def _default_user_quiet() -> float:
    return _env_float("OPENPOKE_EVENT_QUEUE_USER_QUIET_SECONDS", 1.0, legacy="OPENPOKE_INBOX_USER_QUIET_SECONDS")


# How long one typing signal counts for; the web app sends one a second while keys are pressed.
TYPING_SECONDS = 2.0


def _default_executions_running(agents: set) -> int:
    """Runs the interaction agent started, for these agents, that have not finished yet."""

    try:
        from ...agents.interaction_agent.tools import _EXECUTION_BATCH_MANAGER

        pending = _EXECUTION_BATCH_MANAGER.get_pending_executions()
        return sum(1 for p in pending if not agents or p["agent_name"] in agents)
    except Exception:  # pragma: no cover - defensive: never block a turn on this
        return 0


_AGENT_WAIT_POLL_SECONDS = 0.1


class EventQueue:
    """Queue plus single consumer for one conversation."""

    def __init__(
        self,
        runner: TurnRunner | None = None,
        settle_seconds: float | None = None,
        quiet_seconds: float | None = None,
        agent_wait_seconds: float | None = None,
        executions_running: Callable[[set], int] | None = None,
        user_quiet_seconds: float | None = None,
        max_hold_seconds: float = 10.0,
    ) -> None:
        self.user_quiet_seconds = _default_user_quiet() if user_quiet_seconds is None else user_quiet_seconds
        self.max_hold_seconds = max_hold_seconds
        self._typing_until = 0.0  # event-loop time
        self._user_quiet_until = 0.0  # event-loop time
        self._runner: TurnRunner = runner or _default_runner
        self.agent_wait_seconds = _default_agent_wait() if agent_wait_seconds is None else agent_wait_seconds
        self._executions_running = executions_running or _default_executions_running
        self.settle_seconds = _default_settle() if settle_seconds is None else settle_seconds
        quiet = _default_quiet() if quiet_seconds is None else quiet_seconds
        # The quiet gap can never exceed the window itself.
        self.quiet_seconds = max(0.0, min(quiet, self.settle_seconds))
        self._pending: list[InboundEvent] = []
        self._lock = asyncio.Lock()
        self._wakeup = asyncio.Event()
        self._consumer: asyncio.Task | None = None
        self._turn_running = False
        self.turns_started = 0  # observability / benchmark counter
        self.last_user_at: datetime | None = None

    # ---- producer side -------------------------------------------------
    async def submit(self, event: InboundEvent) -> None:
        if event.kind == "user":
            self.last_user_at = event.received_at
            self._user_quiet_until = asyncio.get_running_loop().time() + self.user_quiet_seconds
            self._typing_until = 0.0  # the message they were typing has arrived
        async with self._lock:
            self._pending.append(event)
        self._wakeup.set()
        self._ensure_consumer()

    def _ensure_consumer(self) -> None:
        if self._consumer is None or self._consumer.done():
            self._consumer = asyncio.get_running_loop().create_task(self._consume(), name="event-queue")

    def note_typing(self) -> None:
        """The user is writing: hold the next turn for ``TYPING_SECONDS`` more."""

        self._typing_until = asyncio.get_running_loop().time() + TYPING_SECONDS

    # ---- steering ------------------------------------------------------
    def drain_user_events(self) -> list[InboundEvent]:
        """Non-blocking: take pending user events. Only valid inside a running turn."""

        if not self._turn_running:
            return []
        # Lock-free is safe: all access happens on the event loop thread and
        # this function never awaits, so it cannot interleave with a locked block.
        taken = [e for e in self._pending if e.kind == "user"]
        if taken:
            self._pending = [e for e in self._pending if e.kind != "user"]
        return taken

    async def requeue(self, events: list[InboundEvent]) -> list[InboundEvent]:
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
            logger.error("event dropped after a failed retry", extra={"kind": e.kind})
        return dropped

    @property
    def turn_running(self) -> bool:
        return self._turn_running

    def pending(self) -> list[InboundEvent]:
        return list(self._pending)

    # ---- consumer ------------------------------------------------------
    def _has_user(self) -> bool:
        return any(e.kind == "user" for e in self._pending)

    def _has_urgent(self) -> bool:
        return any(e.urgent for e in self._pending)

    def _only_agent_results(self) -> bool:
        urgent = [e for e in self._pending if e.urgent]
        return bool(urgent) and all(e.kind == "execution" for e in urgent)

    def _queued_agents(self) -> set:
        return {name for e in self._pending for name in e.agents}

    async def _wait_for_running_agents(self) -> None:
        """Hold a results-only turn while the agents whose results are queued still have work running (capped)."""

        if self.agent_wait_seconds <= 0 or not self._only_agent_results():
            return
        # send_message_to_agent starts each execution as a task; give tasks the
        # last turn just created one loop step to register as running.
        await asyncio.sleep(0)
        if self._executions_running(self._queued_agents()) <= 0:
            return
        loop = asyncio.get_running_loop()
        deadline = loop.time() + self.agent_wait_seconds
        while self._only_agent_results() and self._executions_running(self._queued_agents()) > 0:
            remaining = deadline - loop.time()
            if remaining <= 0:
                logger.info("event queue: agent results waited the full cap; starting the turn")
                return
            # A finishing agent submits its result in the same event-loop step
            # that clears it from the running set, so polling cannot miss it.
            await self._wait_for_change(min(_AGENT_WAIT_POLL_SECONDS, remaining))

    async def _wait_for_user_to_finish(self) -> None:
        """Hold the next turn while the user is still writing (capped)."""

        if self.user_quiet_seconds <= 0:
            return
        loop = asyncio.get_running_loop()
        deadline = loop.time() + self.max_hold_seconds
        while True:
            now = loop.time()
            until = self._typing_until
            if self._has_user():
                until = max(until, self._user_quiet_until)
            remaining = min(until, deadline) - now
            if remaining <= 0:
                return
            await self._wait_for_change(remaining)

    async def _wait_for_change(self, timeout: float | None) -> bool:
        """Wait for a submit; True if one arrived, False on timeout."""

        self._wakeup.clear()
        try:
            if timeout is None:
                await self._wakeup.wait()
            else:
                await asyncio.wait_for(self._wakeup.wait(), timeout)
            return True
        except TimeoutError:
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
            await self._wait_for_user_to_finish()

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
                logger.error("event queue turn failed", extra={"error": str(exc)})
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


_event_queue: EventQueue | None = None


def get_event_queue() -> EventQueue:
    global _event_queue
    if _event_queue is None:
        _event_queue = EventQueue()
    return _event_queue


def set_event_queue(event_queue: EventQueue | None) -> None:
    """Replace the module event queue (tests, benchmark)."""

    global _event_queue
    _event_queue = event_queue


async def submit(event: InboundEvent) -> None:
    await get_event_queue().submit(event)


def drain_user_events() -> list[InboundEvent]:
    return get_event_queue().drain_user_events()


async def requeue(events: list[InboundEvent]) -> list[InboundEvent]:
    return await get_event_queue().requeue(events)
