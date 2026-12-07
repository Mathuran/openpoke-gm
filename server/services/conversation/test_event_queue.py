import asyncio

from server.services.conversation import event_queue as event_queue_module
from server.services.conversation.event_queue import EventQueue, InboundEvent


class Recorder:
    def __init__(self, event_queue_ref, hold=0.0):
        self.turns = []
        self.hold = hold
        self.event_queue_ref = event_queue_ref
        self.steered = []

    async def __call__(self, events):
        self.turns.append([(e.kind, e.text) for e in events])
        if self.hold:
            await asyncio.sleep(self.hold)
            self.steered.extend(e.text for e in self.event_queue_ref[0].drain_user_events())


def make(settle=0.05, hold=0.0):
    ref: list[EventQueue] = []
    rec = Recorder(ref, hold)
    event_queue = EventQueue(runner=rec, settle_seconds=settle)
    ref.append(event_queue)
    return event_queue, rec


async def test_burst_of_results_becomes_one_turn():
    event_queue, rec = make(settle=0.1)
    for i in range(10):
        await event_queue.submit(InboundEvent(kind="execution", text=f"r{i}"))
        await asyncio.sleep(0.005)
    await asyncio.sleep(0.3)
    assert len(rec.turns) == 1
    assert [t for _, t in rec.turns[0]] == [f"r{i}" for i in range(10)]
    await event_queue.close()


async def test_user_message_is_not_delayed_and_takes_pending_results():
    event_queue, rec = make(settle=5.0)
    await event_queue.submit(InboundEvent(kind="execution", text="result"))
    await asyncio.sleep(0.01)
    await event_queue.submit(InboundEvent(kind="user", text="hi"))
    await asyncio.sleep(0.05)  # far less than the 5 s settle window
    assert rec.turns == [[("execution", "result"), ("user", "hi")]]
    await event_queue.close()


async def test_only_one_turn_runs_at_a_time_and_order_is_kept():
    event_queue, rec = make(settle=0.0)
    active = 0
    peak = 0

    async def runner(events):
        nonlocal active, peak
        active += 1
        peak = max(peak, active)
        rec.turns.append([e.text for e in events])
        await asyncio.sleep(0.05)
        active -= 1

    event_queue._runner = runner
    await event_queue.submit(InboundEvent(kind="execution", text="a"))
    await asyncio.sleep(0.01)
    await event_queue.submit(InboundEvent(kind="execution", text="b"))
    await event_queue.submit(InboundEvent(kind="trigger", text="c"))
    await asyncio.sleep(0.2)
    assert peak == 1
    assert rec.turns == [["a"], ["b", "c"]]
    await event_queue.close()


async def test_non_urgent_alert_is_held_until_next_turn():
    event_queue, rec = make(settle=0.0)
    await event_queue.submit(InboundEvent(kind="watcher", text="fyi", urgent=False))
    await asyncio.sleep(0.05)
    assert rec.turns == []
    await event_queue.submit(InboundEvent(kind="user", text="hey"))
    await asyncio.sleep(0.05)
    assert rec.turns == [[("watcher", "fyi"), ("user", "hey")]]
    await event_queue.close()


async def test_running_turn_drains_user_messages_and_consumer_skips_them():
    event_queue, rec = make(settle=0.0, hold=0.05)
    await event_queue.submit(InboundEvent(kind="user", text="email Sam"))
    await asyncio.sleep(0.01)
    await event_queue.submit(InboundEvent(kind="user", text="no wait, it's Sarah"))
    await event_queue.submit(InboundEvent(kind="execution", text="late result"))
    await asyncio.sleep(0.2)
    assert rec.steered == ["no wait, it's Sarah"]
    # The steered message is not replayed; the result waits for the next turn.
    assert rec.turns == [[("user", "email Sam")], [("execution", "late result")]]
    await event_queue.close()


async def test_drain_outside_a_turn_returns_nothing():
    event_queue, _ = make(settle=10.0)
    event_queue._pending.append(InboundEvent(kind="user", text="x"))
    assert event_queue.drain_user_events() == []


# ---- R4: exactly-once handling ------------------------------------------


async def test_message_arriving_as_turn_ends_starts_next_turn():
    """A user message submitted after the turn's last steering drain is not lost."""

    event_queue, rec = make(settle=0.0)
    release = asyncio.Event()

    async def runner(events):
        rec.turns.append([e.text for e in events])
        if len(rec.turns) == 1:
            assert event_queue.drain_user_events() == []  # the turn's last drain
            # The message lands after that drain but before the turn ends.
            await event_queue.submit(InboundEvent(kind="user", text="late"))
            await release.wait()

    event_queue._runner = runner
    await event_queue.submit(InboundEvent(kind="user", text="first"))
    await asyncio.sleep(0.02)
    release.set()
    await asyncio.sleep(0.05)
    assert rec.turns == [["first"], ["late"]]
    await event_queue.close()


async def test_event_goes_to_exactly_one_place():
    """Drained by steering → never also in the next batch; and vice versa."""

    event_queue, rec = make(settle=0.0, hold=0.05)
    await event_queue.submit(InboundEvent(kind="execution", text="result"))
    await asyncio.sleep(0.01)
    await event_queue.submit(InboundEvent(kind="user", text="steer me"))
    await asyncio.sleep(0.15)
    assert rec.steered == ["steer me"]
    flat = [t for turn in rec.turns for _, t in turn]
    assert flat.count("steer me") == 0
    assert not event_queue.turn_running
    await event_queue.close()


async def test_drain_outside_a_turn_takes_nothing():
    event_queue, _ = make(settle=10.0)
    event_queue._pending.append(InboundEvent(kind="user", text="queued"))
    assert event_queue.drain_user_events() == []
    assert [e.text for e in event_queue.pending()] == ["queued"]


async def test_requeue_puts_events_back_once():
    event_queue, rec = make(settle=0.0)
    event = InboundEvent(kind="user", text="retry me")
    assert await event_queue.requeue([event]) == []
    await asyncio.sleep(0.05)
    assert rec.turns == [[("user", "retry me")]]
    # A second failure drops it instead of looping forever.
    assert await event_queue.requeue([event]) == [event]
    await asyncio.sleep(0.05)
    assert len(rec.turns) == 1
    await event_queue.close()


# ---- R10: adaptive settle window -----------------------------------------


async def test_lone_result_waits_only_the_quiet_gap():
    turns = []
    started = []

    async def runner(events):
        started.append(asyncio.get_running_loop().time())
        turns.append(events)

    event_queue = EventQueue(runner=runner, settle_seconds=1.5, quiet_seconds=0.05)
    t0 = asyncio.get_running_loop().time()
    await event_queue.submit(InboundEvent(kind="execution", text="lone"))
    await asyncio.sleep(0.3)
    assert len(turns) == 1
    assert started[0] - t0 < 0.3  # far below the 1.5 s cap
    await event_queue.close()


async def test_steady_burst_is_capped_by_settle_window():
    turns = []

    async def runner(events):
        turns.append([e.text for e in events])

    event_queue = EventQueue(runner=runner, settle_seconds=0.2, quiet_seconds=0.05)
    for i in range(12):  # one event every 30 ms, never a 50 ms gap, for 360 ms
        await event_queue.submit(InboundEvent(kind="execution", text=f"r{i}"))
        await asyncio.sleep(0.03)
    await asyncio.sleep(0.3)
    assert len(turns) >= 2  # the cap closed the window mid-burst
    assert [t for turn in turns for t in turn] == [f"r{i}" for i in range(12)]
    await event_queue.close()


def test_quiet_gap_never_exceeds_settle_window():
    assert EventQueue(settle_seconds=0.1, quiet_seconds=0.3).quiet_seconds == 0.1


class Running:
    """Stand-in for the interaction agent's batch manager: how many execution agents are still running."""

    def __init__(self, n=0):
        self.n = n

    def __call__(self, agents):
        return self.n


def build_with_agents(running, wait=1.0, settle=0.0):
    ref: list[EventQueue] = []
    rec = Recorder(ref)
    event_queue = EventQueue(runner=rec, settle_seconds=settle, agent_wait_seconds=wait, executions_running=running)
    ref.append(event_queue)
    return event_queue, rec


async def test_result_waits_for_a_running_sibling_so_the_interaction_agent_answers_once():
    # The demo bug: agent A's first result was queued while a user turn asked A
    # again. Each result then started its own turn and the user heard it twice.
    running = Running(1)
    event_queue, rec = build_with_agents(running)
    await event_queue.submit(InboundEvent(kind="execution", text="first result"))
    await asyncio.sleep(0.15)
    assert rec.turns == []  # held: A is still working on the second request
    running.n = 0
    await event_queue.submit(InboundEvent(kind="execution", text="second result"))
    await asyncio.sleep(0.1)
    assert rec.turns == [[("execution", "first result"), ("execution", "second result")]]
    await event_queue.close()


async def test_result_with_nothing_running_is_not_delayed():
    event_queue, rec = build_with_agents(Running(0), wait=5.0)
    await event_queue.submit(InboundEvent(kind="execution", text="r"))
    await asyncio.sleep(0.05)
    assert rec.turns == [[("execution", "r")]]
    await event_queue.close()


async def test_wait_is_capped():
    event_queue, rec = build_with_agents(Running(1), wait=0.2)  # the agent never finishes
    await event_queue.submit(InboundEvent(kind="execution", text="r"))
    await asyncio.sleep(0.1)
    assert rec.turns == []
    await asyncio.sleep(0.25)
    assert rec.turns == [[("execution", "r")]]
    await event_queue.close()


async def test_user_message_ends_the_wait():
    event_queue, rec = build_with_agents(Running(1), wait=5.0)
    await event_queue.submit(InboundEvent(kind="execution", text="r"))
    await asyncio.sleep(0.05)
    await event_queue.submit(InboundEvent(kind="user", text="hi"))
    await asyncio.sleep(0.15)
    assert rec.turns == [[("execution", "r"), ("user", "hi")]]
    await event_queue.close()


async def test_watcher_alert_is_not_held_by_running_agents():
    event_queue, rec = build_with_agents(Running(1), wait=5.0)
    await event_queue.submit(InboundEvent(kind="watcher", text="new mail"))
    await asyncio.sleep(0.05)
    assert rec.turns == [[("watcher", "new mail")]]
    await event_queue.close()


async def test_demo_sequence_with_the_real_batch_manager(monkeypatch):
    """Replays the duplicate-reply bug end to end with the real ExecutionBatchManager.

    1. A watcher turn asks agent A to research (fast).
    2. The user writes; during that user turn A's research result is queued, and
       the user turn asks A again (slower).
    3. Before the fix the queued result started one turn and the second result
       another. Now both reach the interaction agent in one turn.
    """

    from server.agents.execution_agent import batch_manager as bm
    from server.agents.execution_agent.runtime import ExecutionResult
    from server.services.conversation import event_queue as event_queue_mod

    delays = {"research": 0.05, "address": 0.3}

    class FakeRuntime:
        def __init__(self, agent_name):
            self.agent_name = agent_name

        async def execute(self, instructions):
            await asyncio.sleep(delays[instructions])
            return ExecutionResult(agent_name=self.agent_name, success=True, response=instructions)

    monkeypatch.setattr(bm, "ExecutionAgentRuntime", FakeRuntime)
    manager = bm.ExecutionBatchManager()
    tasks = []
    turns = []

    async def runner(events):
        turns.append([(e.kind, e.text) for e in events])
        if events[0].kind == "user":  # the user turn: A's first result lands meanwhile
            await asyncio.sleep(0.15)
            tasks.append(asyncio.create_task(manager.execute_agent("A", "address")))

    event_queue = EventQueue(
        runner=runner,
        settle_seconds=0.0,
        agent_wait_seconds=2.0,
        executions_running=lambda agents: sum(p["agent_name"] in agents for p in manager.get_pending_executions()),
    )
    monkeypatch.setattr(event_queue_mod, "_event_queue", event_queue)

    tasks.append(asyncio.create_task(manager.execute_agent("A", "research")))
    await event_queue.submit(InboundEvent(kind="user", text="reply to alice"))
    await asyncio.sleep(0.7)
    await asyncio.gather(*tasks)

    assert turns == [
        [("user", "reply to alice")],
        [("execution", "[SUCCESS] A: research"), ("execution", "[SUCCESS] A: address")],
    ]
    await event_queue.close()


# ---- waiting while the user is still writing -------------------------------


def writing(quiet=0.1, cap=1.0):
    rec = Recorder([None])
    return EventQueue(runner=rec, settle_seconds=0.0, user_quiet_seconds=quiet, max_hold_seconds=cap), rec


async def test_follow_up_within_the_quiet_time_joins_the_same_turn():
    event_queue, rec = writing(quiet=0.15)
    await event_queue.submit(InboundEvent(kind="user", text="one"))
    await asyncio.sleep(0.08)
    await event_queue.submit(InboundEvent(kind="user", text="two"))
    await asyncio.sleep(0.08)
    assert rec.turns == []  # the quiet time restarted with "two"
    await asyncio.sleep(0.2)
    assert rec.turns == [[("user", "one"), ("user", "two")]]
    await event_queue.close()


async def test_typing_holds_the_turn_past_the_quiet_time(monkeypatch):
    monkeypatch.setattr(event_queue_module, "TYPING_SECONDS", 0.2)
    event_queue, rec = writing(quiet=0.05)
    await event_queue.submit(InboundEvent(kind="user", text="one"))
    event_queue.note_typing()
    await asyncio.sleep(0.12)
    assert rec.turns == []
    await asyncio.sleep(0.2)
    assert rec.turns == [[("user", "one")]]
    await event_queue.close()


async def test_typing_cannot_hold_a_turn_past_the_cap():
    event_queue, rec = writing(quiet=0.05, cap=0.15)
    await event_queue.submit(InboundEvent(kind="user", text="one"))
    event_queue.note_typing()  # lasts TYPING_SECONDS, far longer than the cap
    await asyncio.sleep(0.3)
    assert rec.turns == [[("user", "one")]]
    await event_queue.close()


async def test_typing_also_holds_an_agent_result(monkeypatch):
    monkeypatch.setattr(event_queue_module, "TYPING_SECONDS", 0.2)
    event_queue, rec = writing()
    event_queue.note_typing()
    await event_queue.submit(InboundEvent(kind="execution", text="result"))
    await asyncio.sleep(0.1)
    assert rec.turns == []
    await asyncio.sleep(0.25)
    assert rec.turns == [[("execution", "result")]]
    await event_queue.close()
