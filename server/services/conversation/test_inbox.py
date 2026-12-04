import asyncio

from server.services.conversation.inbox import InboundEvent, Inbox


class Recorder:
    def __init__(self, inbox_ref, hold=0.0):
        self.turns = []
        self.hold = hold
        self.inbox_ref = inbox_ref
        self.steered = []

    async def __call__(self, events):
        self.turns.append([(e.kind, e.text) for e in events])
        if self.hold:
            await asyncio.sleep(self.hold)
            self.steered.extend(e.text for e in self.inbox_ref[0].drain_user_events())


def make(settle=0.05, hold=0.0):
    ref = []
    rec = Recorder(ref, hold)
    inbox = Inbox(runner=rec, settle_seconds=settle)
    ref.append(inbox)
    return inbox, rec


async def test_burst_of_results_becomes_one_turn():
    inbox, rec = make(settle=0.1)
    for i in range(10):
        await inbox.submit(InboundEvent(kind="agent", text=f"r{i}"))
        await asyncio.sleep(0.005)
    await asyncio.sleep(0.3)
    assert len(rec.turns) == 1
    assert [t for _, t in rec.turns[0]] == [f"r{i}" for i in range(10)]
    await inbox.close()


async def test_user_message_is_not_delayed_and_takes_pending_results():
    inbox, rec = make(settle=5.0)
    await inbox.submit(InboundEvent(kind="agent", text="result"))
    await asyncio.sleep(0.01)
    await inbox.submit(InboundEvent(kind="user", text="hi"))
    await asyncio.sleep(0.05)  # far less than the 5 s settle window
    assert rec.turns == [[("agent", "result"), ("user", "hi")]]
    await inbox.close()


async def test_only_one_turn_runs_at_a_time_and_order_is_kept():
    inbox, rec = make(settle=0.0)
    active = 0
    peak = 0

    async def runner(events):
        nonlocal active, peak
        active += 1
        peak = max(peak, active)
        rec.turns.append([e.text for e in events])
        await asyncio.sleep(0.05)
        active -= 1

    inbox._runner = runner
    await inbox.submit(InboundEvent(kind="agent", text="a"))
    await asyncio.sleep(0.01)
    await inbox.submit(InboundEvent(kind="agent", text="b"))
    await inbox.submit(InboundEvent(kind="trigger", text="c"))
    await asyncio.sleep(0.2)
    assert peak == 1
    assert rec.turns == [["a"], ["b", "c"]]
    await inbox.close()


async def test_non_urgent_alert_is_held_until_next_turn():
    inbox, rec = make(settle=0.0)
    await inbox.submit(InboundEvent(kind="watcher", text="fyi", urgent=False))
    await asyncio.sleep(0.05)
    assert rec.turns == []
    await inbox.submit(InboundEvent(kind="user", text="hey"))
    await asyncio.sleep(0.05)
    assert rec.turns == [[("watcher", "fyi"), ("user", "hey")]]
    await inbox.close()


async def test_running_turn_drains_user_messages_and_consumer_skips_them():
    inbox, rec = make(settle=0.0, hold=0.05)
    await inbox.submit(InboundEvent(kind="user", text="email Sam"))
    await asyncio.sleep(0.01)
    await inbox.submit(InboundEvent(kind="user", text="no wait, it's Sarah"))
    await inbox.submit(InboundEvent(kind="agent", text="late result"))
    await asyncio.sleep(0.2)
    assert rec.steered == ["no wait, it's Sarah"]
    # The steered message is not replayed; the result waits for the next turn.
    assert rec.turns == [[("user", "email Sam")], [("agent", "late result")]]
    await inbox.close()


async def test_drain_outside_a_turn_returns_nothing():
    inbox, _ = make(settle=10.0)
    inbox._pending.append(InboundEvent(kind="user", text="x"))
    assert inbox.drain_user_events() == []


# ---- R4: exactly-once handling ------------------------------------------


async def test_message_arriving_as_turn_ends_starts_next_turn():
    """A user message submitted after the turn's last steering drain is not lost."""

    inbox, rec = make(settle=0.0)
    release = asyncio.Event()

    async def runner(events):
        rec.turns.append([e.text for e in events])
        if len(rec.turns) == 1:
            assert inbox.drain_user_events() == []  # the turn's last drain
            # The message lands after that drain but before the turn ends.
            await inbox.submit(InboundEvent(kind="user", text="late"))
            await release.wait()

    inbox._runner = runner
    await inbox.submit(InboundEvent(kind="user", text="first"))
    await asyncio.sleep(0.02)
    release.set()
    await asyncio.sleep(0.05)
    assert rec.turns == [["first"], ["late"]]
    await inbox.close()


async def test_event_goes_to_exactly_one_place():
    """Drained by steering → never also in the next batch; and vice versa."""

    inbox, rec = make(settle=0.0, hold=0.05)
    await inbox.submit(InboundEvent(kind="agent", text="result"))
    await asyncio.sleep(0.01)
    await inbox.submit(InboundEvent(kind="user", text="steer me"))
    await asyncio.sleep(0.15)
    assert rec.steered == ["steer me"]
    flat = [t for turn in rec.turns for _, t in turn]
    assert flat.count("steer me") == 0
    assert not inbox.turn_running
    await inbox.close()


async def test_drain_outside_a_turn_takes_nothing():
    inbox, _ = make(settle=10.0)
    inbox._pending.append(InboundEvent(kind="user", text="queued"))
    assert inbox.drain_user_events() == []
    assert [e.text for e in inbox.pending()] == ["queued"]


async def test_requeue_puts_events_back_once():
    inbox, rec = make(settle=0.0)
    event = InboundEvent(kind="user", text="retry me")
    assert await inbox.requeue([event]) == []
    await asyncio.sleep(0.05)
    assert rec.turns == [[("user", "retry me")]]
    # A second failure drops it instead of looping forever.
    assert await inbox.requeue([event]) == [event]
    await asyncio.sleep(0.05)
    assert len(rec.turns) == 1
    await inbox.close()


# ---- R10: adaptive settle window -----------------------------------------


async def test_lone_result_waits_only_the_quiet_gap():
    turns = []
    started = []

    async def runner(events):
        started.append(asyncio.get_running_loop().time())
        turns.append(events)

    inbox = Inbox(runner=runner, settle_seconds=1.5, quiet_seconds=0.05)
    t0 = asyncio.get_running_loop().time()
    await inbox.submit(InboundEvent(kind="agent", text="lone"))
    await asyncio.sleep(0.3)
    assert len(turns) == 1
    assert started[0] - t0 < 0.3  # far below the 1.5 s cap
    await inbox.close()


async def test_steady_burst_is_capped_by_settle_window():
    turns = []

    async def runner(events):
        turns.append([e.text for e in events])

    inbox = Inbox(runner=runner, settle_seconds=0.2, quiet_seconds=0.05)
    for i in range(12):  # one event every 30 ms, never a 50 ms gap, for 360 ms
        await inbox.submit(InboundEvent(kind="agent", text=f"r{i}"))
        await asyncio.sleep(0.03)
    await asyncio.sleep(0.3)
    assert len(turns) >= 2  # the cap closed the window mid-burst
    assert [t for turn in turns for t in turn] == [f"r{i}" for i in range(12)]
    await inbox.close()


def test_quiet_gap_never_exceeds_settle_window():
    assert Inbox(settle_seconds=0.1, quiet_seconds=0.3).quiet_seconds == 0.1
