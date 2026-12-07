"""Gated heartbeat: lets the interaction agent wake itself without costing anything when idle.

Every ``interval`` seconds (default 300, ``OPENPOKE_HEARTBEAT_SECONDS``; 0 = off):

- **Gate 1 (code only):** collect reasons to speak — held low-urgency alerts,
  an agent stalled past its expected time, a trigger due within 30 minutes, or
  pending work with no user message for a long time. No reasons -> stop. No
  event, no LLM call. The heartbeat keeps a fingerprint of the reasons it
  already acted on (fired or Jev said no) and goes on only if the current state
  holds a reason that isn't in it, so a standing condition, or one that only
  shrinks, never re-wakes the interaction agent. A reason that clears and later comes back
  counts as new.
- It also stays quiet while a turn is running or when the user wrote in the
  last few minutes (``RECENT_USER``): don't interrupt a live conversation.
- **Gate 2 (Jev yes/no):** "is anything here worth telling the user now?"
  Below 0.6 -> stop. If Jev is unavailable (no key, ``OPENPOKE_JEV=off``,
  timeout) gate 1 alone decides.
- Only then a ``heartbeat`` event goes to the event queue. The interaction agent turn defaults
  to ``wait`` (system prompt rule) and speaks only with something new.
"""

from __future__ import annotations

import asyncio
import os
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta

from ...logging_config import logger
from .event_queue import EventQueue, InboundEvent, get_event_queue

GATE2_THRESHOLD = 0.6
STALL_SECONDS = 60.0  # execution agents time out at 90 s (batch_manager); a run past 60 s is slow.
# It used to be 120 s, which no run can reach: the timeout removes it from the pending list first.
TRIGGER_HORIZON = timedelta(minutes=30)
QUIET_USER = timedelta(hours=2)
RECENT_USER = timedelta(minutes=5)


def _now() -> datetime:
    return datetime.now(UTC)


@dataclass
class Signals:
    held_alerts: list[str] = field(default_factory=list)
    stalled_agents: list[str] = field(default_factory=list)
    triggers_due_soon: list[str] = field(default_factory=list)
    pending_work: int = 0
    user_quiet: bool = False

    def reasons(self) -> list[str]:
        out: list[str] = []
        out += [f"held alert: {a}" for a in self.held_alerts]
        out += [f"agent stalled: {a}" for a in self.stalled_agents]
        out += [f"trigger due soon: {t}" for t in self.triggers_due_soon]
        if self.pending_work and self.user_quiet:
            # No count in the text: the reason must stay the same string while
            # the condition holds, or the fingerprint would see it as new.
            out.append("pending executions and no user message for a while")
        return out


def collect_signals(event_queue: EventQueue, now: datetime | None = None) -> Signals:
    """Gate-1 inputs, read from in-process state and the trigger store. No LLM."""

    now = now or _now()
    sig = Signals()
    sig.held_alerts = [e.text[:160] for e in event_queue.pending() if not e.urgent]

    try:
        from ...agents.interaction_agent.tools import _EXECUTION_BATCH_MANAGER

        pending = _EXECUTION_BATCH_MANAGER.get_pending_executions()
    except Exception:  # pragma: no cover - defensive
        pending = []
    sig.pending_work = len(pending)
    sig.stalled_agents = [str(p["agent_name"]) for p in pending if float(p.get("elapsed_seconds", 0)) > STALL_SECONDS]

    try:
        from ..triggers import get_trigger_service

        due = get_trigger_service().get_due_triggers(before=now + TRIGGER_HORIZON)
        # One-shot triggers only, keyed by id, never by fire time. A recurring
        # trigger is routine (it reports when it fires), and with its next fire
        # time in the text each occurrence looked new to the fingerprint: one Jev
        # call, or with Jev off one interaction agent turn, per occurrence even when idle.
        sig.triggers_due_soon = [
            f"{t.agent_name} (trigger {t.id})" for t in due if not getattr(t, "recurrence_rule", None)
        ]
    except Exception:  # pragma: no cover - defensive
        pass

    last = event_queue.last_user_at
    sig.user_quiet = last is None or now - last > QUIET_USER
    return sig


JEV_GATE_TIMEOUT = 1.5  # total, not per HTTP phase


async def _jev_gate(state: str) -> float | None:
    from ..models import jev

    try:
        return await asyncio.wait_for(
            jev.yes_no(
                state,
                "Is anything here worth interrupting the user about right now?",
                yes_when="There is new, useful, time-sensitive information the user would want now.",
                no_when="Nothing new or actionable; it can wait until the user next talks.",
            ),
            JEV_GATE_TIMEOUT,
        )
    except TimeoutError:
        return None  # same as Jev unavailable: gate 1 decides


class Heartbeat:
    def __init__(
        self,
        event_queue: EventQueue | None = None,
        interval: float | None = None,
        signals: Callable[[EventQueue], Signals] | None = None,
        gate2: Callable[[str], Awaitable[float | None]] | None = None,
    ) -> None:
        self._event_queue = event_queue
        if interval is None:
            try:
                interval = float(os.getenv("OPENPOKE_HEARTBEAT_SECONDS", "300"))
            except ValueError:
                interval = 300.0
        self.interval = interval
        self._signals = signals or collect_signals
        self._gate2 = gate2 or _jev_gate
        self._task: asyncio.Task | None = None
        # Fingerprint: reasons already acted on (fired, or Jev said not worth it).
        self._seen: frozenset = frozenset()
        # Counters for the benchmark: idle hours must show gate2_calls == 0.
        self.stats = {
            "ticks": 0,
            "gate1_pass": 0,
            "gate2_calls": 0,
            "fired": 0,
            "skipped_live": 0,
            "skipped_seen": 0,
        }

    @property
    def event_queue(self) -> EventQueue:
        return self._event_queue or get_event_queue()

    async def tick(self) -> bool:
        """One heartbeat. Returns True if a heartbeat event was submitted."""

        self.stats["ticks"] += 1
        event_queue = self.event_queue
        last_user = event_queue.last_user_at
        if event_queue.turn_running or (last_user is not None and _now() - last_user < RECENT_USER):
            # The interaction agent is awake or the user is mid-conversation: don't interrupt.
            self.stats["skipped_live"] += 1
            return False
        current = frozenset(self._signals(event_queue).reasons())
        # Forget reasons that cleared, so one that comes back later is new again.
        self._seen = self._seen & current
        if not current:
            return False
        if not (current - self._seen):
            self.stats["skipped_seen"] += 1
            return False
        self.stats["gate1_pass"] += 1

        reasons = sorted(current)
        state = "Background state:\n" + "\n".join(f"- {r}" for r in reasons)
        self.stats["gate2_calls"] += 1
        p = await self._gate2(state)
        self._seen = current  # acted on: same facts won't be re-asked next tick
        if p is not None and p < GATE2_THRESHOLD:
            return False

        self.stats["fired"] += 1
        await event_queue.submit(InboundEvent(kind="heartbeat", text=state))
        logger.info("heartbeat fired", extra={"reasons": len(reasons), "p": p})
        return True

    async def _run(self) -> None:
        while True:
            await asyncio.sleep(self.interval)
            try:
                await self.tick()
            except Exception as exc:  # pragma: no cover - defensive
                logger.error("heartbeat tick failed", extra={"error": str(exc)})

    async def start(self) -> None:
        if self.interval <= 0 or (self._task and not self._task.done()):
            return
        self._task = asyncio.get_running_loop().create_task(self._run(), name="heartbeat")

    async def stop(self) -> None:
        if self._task:
            self._task.cancel()
            try:
                await self._task
            except (asyncio.CancelledError, Exception):
                pass
            self._task = None


_heartbeat: Heartbeat | None = None


def get_heartbeat() -> Heartbeat:
    global _heartbeat
    if _heartbeat is None:
        _heartbeat = Heartbeat()
    return _heartbeat
