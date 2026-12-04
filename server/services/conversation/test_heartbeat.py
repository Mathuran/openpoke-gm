import asyncio

from server.services.conversation.heartbeat import Heartbeat, Signals
from server.services.conversation.inbox import InboundEvent, Inbox


def make(signals, p=0.9):
    turns = []

    async def runner(events):
        turns.append([e.kind for e in events])

    inbox = Inbox(runner=runner, settle_seconds=0.0)
    calls = []

    async def gate2(state):
        calls.append(state)
        return p

    hb = Heartbeat(inbox=inbox, interval=0, signals=lambda _i: signals, gate2=gate2)
    return hb, inbox, turns, calls


async def test_idle_hour_makes_zero_llm_calls():
    hb, inbox, turns, calls = make(Signals(user_quiet=True))
    for _ in range(12):  # one idle hour at 5-minute ticks
        assert await hb.tick() is False
    await asyncio.sleep(0.01)
    assert calls == [] and turns == []
    assert hb.stats["gate2_calls"] == 0


async def test_gate1_pass_and_gate2_yes_fires_heartbeat_turn():
    hb, inbox, turns, calls = make(Signals(stalled_agents=["Email Alice"]))
    assert await hb.tick() is True
    await asyncio.sleep(0.01)
    assert len(calls) == 1 and "Email Alice" in calls[0]
    assert turns == [["heartbeat"]]
    await inbox.close()


async def test_gate2_no_stops_and_same_facts_are_not_reasked():
    hb, inbox, turns, calls = make(Signals(triggers_due_soon=["X at 10:00"]), p=0.2)
    assert await hb.tick() is False
    assert await hb.tick() is False
    assert len(calls) == 1 and turns == []


async def test_jev_unavailable_falls_back_to_gate1():
    hb, inbox, turns, calls = make(Signals(held_alerts=["fyi"]), p=None)
    assert await hb.tick() is True
    await inbox.close()


async def test_held_alert_rides_along_with_heartbeat():
    hb, inbox, turns, _ = make(Signals(held_alerts=["fyi"]))
    await inbox.submit(InboundEvent(kind="watcher", text="fyi", urgent=False))
    await hb.tick()
    await asyncio.sleep(0.01)
    assert turns == [["watcher", "heartbeat"]]
    await inbox.close()


async def test_pending_work_alone_needs_quiet_user():
    assert Signals(pending_work=2, user_quiet=False).reasons() == []
    assert Signals(pending_work=2, user_quiet=True).reasons()
