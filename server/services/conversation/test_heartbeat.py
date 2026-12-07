import asyncio
from datetime import UTC

from server.services.conversation.event_queue import EventQueue, InboundEvent
from server.services.conversation.heartbeat import Heartbeat, Signals


def make(signals, p=0.9):
    turns = []

    async def runner(events):
        turns.append([e.kind for e in events])

    event_queue = EventQueue(runner=runner, settle_seconds=0.0)
    calls = []

    async def gate2(state):
        calls.append(state)
        return p

    hb = Heartbeat(event_queue=event_queue, interval=0, signals=lambda _i: signals, gate2=gate2)
    return hb, event_queue, turns, calls


async def test_idle_hour_makes_zero_llm_calls():
    hb, event_queue, turns, calls = make(Signals(user_quiet=True))
    for _ in range(12):  # one idle hour at 5-minute ticks
        assert await hb.tick() is False
    await asyncio.sleep(0.01)
    assert calls == [] and turns == []
    assert hb.stats["gate2_calls"] == 0


async def test_gate1_pass_and_gate2_yes_fires_heartbeat_turn():
    hb, event_queue, turns, calls = make(Signals(stalled_agents=["Email Alice"]))
    assert await hb.tick() is True
    await asyncio.sleep(0.01)
    assert len(calls) == 1 and "Email Alice" in calls[0]
    assert turns == [["heartbeat"]]
    await event_queue.close()


async def test_gate2_no_stops_and_same_facts_are_not_reasked():
    hb, event_queue, turns, calls = make(Signals(triggers_due_soon=["X at 10:00"]), p=0.2)
    assert await hb.tick() is False
    assert await hb.tick() is False
    assert len(calls) == 1 and turns == []


async def test_jev_unavailable_falls_back_to_gate1():
    hb, event_queue, turns, calls = make(Signals(held_alerts=["fyi"]), p=None)
    assert await hb.tick() is True
    await event_queue.close()


async def test_held_alert_rides_along_with_heartbeat():
    hb, event_queue, turns, _ = make(Signals(held_alerts=["fyi"]))
    await event_queue.submit(InboundEvent(kind="watcher", text="fyi", urgent=False))
    await hb.tick()
    await asyncio.sleep(0.01)
    assert turns == [["watcher", "heartbeat"]]
    await event_queue.close()


async def test_pending_work_alone_needs_quiet_user():
    assert Signals(pending_work=2, user_quiet=False).reasons() == []
    assert Signals(pending_work=2, user_quiet=True).reasons()


# ---- R2: fire only on new reasons; R11: don't interrupt a live conversation


class MutableSignals:
    def __init__(self, **kw):
        self.sig = Signals(**kw)

    def __call__(self, _event_queue):
        return self.sig


def build_mutable(p=0.9, **kw):
    hb, event_queue, turns, calls = make(Signals(), p=p)
    sig = MutableSignals(**kw)
    hb._signals = sig
    return hb, event_queue, turns, calls, sig


async def test_standing_condition_fires_once():
    hb, event_queue, turns, calls, _ = build_mutable(held_alerts=["fyi"])
    assert await hb.tick() is True
    for _ in range(11):
        assert await hb.tick() is False
    assert len(calls) == 1
    assert hb.stats["skipped_seen"] == 11
    await event_queue.close()


async def test_shrinking_state_does_not_refire_but_new_reason_does():
    hb, event_queue, turns, calls, sig = build_mutable(held_alerts=["a", "b"])
    assert await hb.tick() is True
    sig.sig = Signals(held_alerts=["a"])  # one alert cleared: nothing new
    assert await hb.tick() is False
    sig.sig = Signals(held_alerts=["a"], stalled_agents=["Email Alice"])
    assert await hb.tick() is True
    assert len(calls) == 2
    await event_queue.close()


async def test_reason_that_clears_and_returns_is_new_again():
    hb, event_queue, turns, calls, sig = build_mutable(stalled_agents=["X"])
    assert await hb.tick() is True
    sig.sig = Signals()
    assert await hb.tick() is False
    sig.sig = Signals(stalled_agents=["X"])
    assert await hb.tick() is True
    await event_queue.close()


async def test_pending_count_change_is_not_new():
    hb, event_queue, turns, calls, sig = build_mutable(pending_work=2, user_quiet=True)
    assert await hb.tick() is True
    sig.sig = Signals(pending_work=3, user_quiet=True)
    assert await hb.tick() is False
    await event_queue.close()


async def test_recent_user_message_suppresses_heartbeat():
    from datetime import datetime, timedelta

    hb, event_queue, turns, calls, _ = build_mutable(held_alerts=["fyi"])
    event_queue.last_user_at = datetime.now(UTC) - timedelta(minutes=1)
    assert await hb.tick() is False
    assert calls == [] and hb.stats["skipped_live"] == 1
    event_queue.last_user_at = datetime.now(UTC) - timedelta(minutes=10)
    assert await hb.tick() is True
    await event_queue.close()


async def test_jev_gate_times_out_to_none(monkeypatch):
    from server.services.conversation import heartbeat as hbmod
    from server.services.models import jev

    async def slow(*_a, **_k):
        await asyncio.sleep(5)

    monkeypatch.setattr(jev, "yes_no", slow)
    monkeypatch.setattr(hbmod, "JEV_GATE_TIMEOUT", 0.05)
    assert await hbmod._jev_gate("state") is None


def _signals_with_triggers(monkeypatch, triggers):
    from types import SimpleNamespace

    from server.services import trigger as trig
    from server.services.conversation.heartbeat import collect_signals

    monkeypatch.setattr(trig, "get_trigger_service", lambda: SimpleNamespace(get_due_triggers=lambda before: triggers))
    return collect_signals(EventQueue(runner=None, settle_seconds=0.0))


def test_recurring_trigger_is_not_a_reason(monkeypatch):
    # Each occurrence of a recurring trigger used to read as a new reason (fire time in
    # the text): one Jev call (or interaction agent turn) per occurrence while the user was idle.
    from types import SimpleNamespace

    every5 = SimpleNamespace(
        id=1, agent_name="Standup", next_fire_at="2026-12-05T10:00:00Z", recurrence_rule="FREQ=MINUTELY;INTERVAL=5"
    )
    assert _signals_with_triggers(monkeypatch, [every5]).triggers_due_soon == []


def test_one_shot_trigger_reason_is_keyed_by_id_not_time(monkeypatch):
    from types import SimpleNamespace

    first = SimpleNamespace(id=7, agent_name="Dentist", next_fire_at="2026-12-05T10:00:00Z", recurrence_rule=None)
    moved = SimpleNamespace(id=7, agent_name="Dentist", next_fire_at="2026-12-05T10:05:00Z", recurrence_rule=None)
    assert _signals_with_triggers(monkeypatch, [first]).triggers_due_soon == ["Dentist (trigger 7)"]
    assert _signals_with_triggers(monkeypatch, [moved]).triggers_due_soon == ["Dentist (trigger 7)"]


def test_stall_threshold_is_reachable_before_the_execution_timeout():
    from server.agents.execution_agent.batch_manager import ExecutionBatchManager
    from server.services.conversation.heartbeat import STALL_SECONDS

    assert ExecutionBatchManager().timeout_seconds > STALL_SECONDS
