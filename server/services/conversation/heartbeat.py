"""Gated heartbeat: lets the talker wake itself without costing anything when idle.

Every ``interval`` seconds (default 300, ``OPENPOKE_HEARTBEAT_SECONDS``; 0 = off):

- **Gate 1 (code only):** collect reasons to speak — held low-urgency alerts,
  an agent stalled past its expected time, a trigger due within 30 minutes, or
  pending work with no user message for a long time. No reasons -> stop. No
  event, no LLM call. A reason set identical to the last one that fired is also
  dropped, so a standing condition doesn't re-wake the talker every tick.
- **Gate 2 (Jev yes/no):** "is anything here worth telling the user now?"
  Below 0.6 -> stop. If Jev is unavailable (no key, ``OPENPOKE_JEV=off``,
  timeout) gate 1 alone decides.
- Only then a ``heartbeat`` event goes to the inbox. The talker turn defaults
  to ``wait`` (system prompt rule) and speaks only with something new.
"""

from __future__ import annotations

import asyncio
import os
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Awaitable, Callable, List, Optional

from ...logging_config import logger
from .inbox import InboundEvent, Inbox, get_inbox

GATE2_THRESHOLD = 0.6
STALL_SECONDS = 120.0  # execution agents time out at 90 s; past this one is stuck
TRIGGER_HORIZON = timedelta(minutes=30)
QUIET_USER = timedelta(hours=2)


def _now() -> datetime:
    return datetime.now(timezone.utc)


@dataclass
class Signals:
    held_alerts: List[str] = field(default_factory=list)
    stalled_agents: List[str] = field(default_factory=list)
    triggers_due_soon: List[str] = field(default_factory=list)
    pending_work: int = 0
    user_quiet: bool = False

    def reasons(self) -> List[str]:
        out: List[str] = []
        out += [f"held alert: {a}" for a in self.held_alerts]
        out += [f"agent stalled: {a}" for a in self.stalled_agents]
        out += [f"trigger due soon: {t}" for t in self.triggers_due_soon]
        if self.pending_work and self.user_quiet:
            out.append(f"{self.pending_work} pending executions and no user message for a while")
        return out


def collect_signals(inbox: Inbox, now: Optional[datetime] = None) -> Signals:
    """Gate-1 inputs, read from in-process state and the trigger store. No LLM."""

    now = now or _now()
    sig = Signals()
    sig.held_alerts = [e.text[:160] for e in inbox.pending() if not e.urgent]

    try:
        from ...agents.interaction_agent.tools import _EXECUTION_BATCH_MANAGER

        pending = _EXECUTION_BATCH_MANAGER.get_pending_executions()
    except Exception:  # pragma: no cover - defensive
        pending = []
    sig.pending_work = len(pending)
    sig.stalled_agents = [
        str(p["agent_name"]) for p in pending if float(p.get("elapsed_seconds", 0)) > STALL_SECONDS
    ]

    try:
        from ..triggers import get_trigger_service

        due = get_trigger_service().get_due_triggers(before=now + TRIGGER_HORIZON)
        sig.triggers_due_soon = [f"{t.agent_name} at {t.next_trigger}" for t in due]
    except Exception:  # pragma: no cover - defensive
        pass

    last = inbox.last_user_at
    sig.user_quiet = last is None or now - last > QUIET_USER
    return sig


async def _jev_gate(state: str) -> Optional[float]:
    from ..models import jev

    return await jev.yes_no(
        state,
        "Is anything here worth interrupting the user about right now?",
        yes_when="There is new, useful, time-sensitive information the user would want now.",
        no_when="Nothing new or actionable; it can wait until the user next talks.",
    )


class Heartbeat:
    def __init__(
        self,
        inbox: Optional[Inbox] = None,
        interval: Optional[float] = None,
        signals: Optional[Callable[[Inbox], Signals]] = None,
        gate2: Optional[Callable[[str], Awaitable[Optional[float]]]] = None,
    ) -> None:
        self._inbox = inbox
        if interval is None:
            try:
                interval = float(os.getenv("OPENPOKE_HEARTBEAT_SECONDS", "300"))
            except ValueError:
                interval = 300.0
        self.interval = interval
        self._signals = signals or collect_signals
        self._gate2 = gate2 or _jev_gate
        self._task: Optional[asyncio.Task] = None
        self._last_fired: Optional[tuple] = None
        # Counters for the benchmark: idle hours must show gate2_calls == 0.
        self.stats = {"ticks": 0, "gate1_pass": 0, "gate2_calls": 0, "fired": 0}

    @property
    def inbox(self) -> Inbox:
        return self._inbox or get_inbox()

    async def tick(self) -> bool:
        """One heartbeat. Returns True if a heartbeat event was submitted."""

        self.stats["ticks"] += 1
        inbox = self.inbox
        if inbox.turn_running:
            return False  # the talker is awake already
        reasons = self._signals(inbox).reasons()
        if not reasons:
            self._last_fired = None
            return False
        key = tuple(sorted(reasons))
        if key == self._last_fired:
            return False
        self.stats["gate1_pass"] += 1

        state = "Background state:\n" + "\n".join(f"- {r}" for r in reasons)
        self.stats["gate2_calls"] += 1
        p = await self._gate2(state)
        if p is not None and p < GATE2_THRESHOLD:
            self._last_fired = key  # same facts won't be re-asked next tick
            return False

        self._last_fired = key
        self.stats["fired"] += 1
        await inbox.submit(InboundEvent(kind="heartbeat", text=state))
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


_heartbeat: Optional[Heartbeat] = None


def get_heartbeat() -> Heartbeat:
    global _heartbeat
    if _heartbeat is None:
        _heartbeat = Heartbeat()
    return _heartbeat
