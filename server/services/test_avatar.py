"""Avatar bus: events, the stretch-of-work counter, replay, the stream and mock mode."""

from __future__ import annotations

import asyncio
import json

import pytest

from server import wire
from server.agents.execution_agent.tools.registry import build_tool_schemas
from server.services import avatar
from server.services.avatar import AvatarBus, event_stream, label_for


@pytest.fixture
def bus():
    bus = AvatarBus(mock_step_seconds=0)
    avatar.set_avatar_bus(bus)
    yield bus
    avatar.set_avatar_bus(None)


def types(bus):
    return [e.type for e in bus.events_after(0)]


def never_gone():
    async def check():
        return False

    return check


def test_events_get_increasing_ids_a_timestamp_and_default_labels(bus):
    a = bus.emit("thinking")
    b = bus.emit("tool_started", tool=wire.SEARCH_EMAIL)
    assert (a.id, b.id) == ("1", "2")
    assert a.ts.endswith("+00:00") and a.label == "Thinking it over…"
    assert b.label == "Searching your inbox…" and b.tool == wire.SEARCH_EMAIL


def test_the_ring_buffer_keeps_only_the_newest_events():
    bus = AvatarBus(history=3)
    for _ in range(5):
        bus.emit("thinking")
    assert [e.id for e in bus.events_after(0)] == ["3", "4", "5"]


def test_overlapping_executions_make_one_run(bus):
    bus.work_started()
    bus.work_started()
    bus.work_finished()
    assert types(bus) == ["run_started"]  # one still working
    bus.work_finished()
    assert types(bus) == ["run_started", "run_finished"]


def test_one_failure_in_the_run_ends_it_with_error_and_the_next_run_starts_clean(bus):
    bus.work_started()
    bus.work_started()
    bus.work_finished(failed=True)
    bus.work_finished()
    assert types(bus) == ["run_started", "error"]
    bus.work_started()
    bus.work_finished()
    assert types(bus)[-2:] == ["run_started", "run_finished"]


def test_work_scope_closes_on_an_exception_with_error_and_reraises(bus):
    with pytest.raises(ValueError):
        with bus.work_scope():
            raise ValueError("boom")
    assert types(bus) == ["run_started", "error"] and bus.executions_running == 0


def test_work_scope_fail_marks_the_run_failed(bus):
    with bus.work_scope() as work:
        work.fail()
    assert types(bus) == ["run_started", "error"]


def test_a_cancelled_scope_is_closed_but_not_an_error(bus):
    with pytest.raises(asyncio.CancelledError):
        with bus.work_scope():
            raise asyncio.CancelledError()
    assert types(bus) == ["run_started", "run_finished"] and bus.executions_running == 0


def test_an_unbalanced_finish_is_ignored(bus):
    bus.work_finished()
    assert types(bus) == [] and bus.executions_running == 0


def test_replay_after_an_id_and_the_first_connection(bus):
    assert bus.events_after(None) == []  # idle: nothing to show a new viewer
    bus.work_started()
    bus.emit("thinking")
    bus.emit("tool_started", tool="gmail_get_contacts")
    assert [e.type for e in bus.events_after(None)] == ["run_started", "thinking", "tool_started"]  # the current run
    assert [e.id for e in bus.events_after(2)] == ["3"]
    bus.work_finished()
    assert bus.events_after(None) == []  # finished: a new viewer starts idle


def test_a_new_viewer_gets_only_the_current_run(bus):
    with bus.work_scope():
        bus.emit("thinking")
    bus.work_started()
    bus.emit("thinking")
    assert [e.id for e in bus.events_after(None)] == ["4", "5"]


def test_a_slow_stream_loses_its_oldest_events_not_the_newest(bus):
    with bus.subscribe() as queue:
        for _ in range(avatar.SUBSCRIBER_QUEUE + 5):
            bus.emit("thinking")
        assert queue.qsize() == avatar.SUBSCRIBER_QUEUE
        assert queue.get_nowait().id == "6" and bus.subscriber_count == 1
    assert bus.subscriber_count == 0


# -- labels --------------------------------------------------------------------------------------
def test_every_tool_an_execution_agent_can_call_has_its_own_label():
    names = {s["function"]["name"] for s in build_tool_schemas()}
    assert names and names <= set(avatar.TOOL_LABELS), names - set(avatar.TOOL_LABELS)


def test_an_unknown_tool_gets_a_plain_label_not_its_name():
    assert label_for("brand_new_tool") == avatar.DEFAULT_TOOL_LABEL and label_for(None) == avatar.DEFAULT_TOOL_LABEL


def test_no_caption_uses_words_the_user_does_not_see():
    words = ("agent", "tool", "calendar")
    captions = [*avatar.TOOL_LABELS.values(), avatar.DEFAULT_TOOL_LABEL, *avatar.EVENT_LABELS.values()]
    for caption in captions:
        assert not any(w in caption.lower() for w in words), caption


# -- the stream ----------------------------------------------------------------------------------
async def read(stream, n):
    return [await asyncio.wait_for(stream.__anext__(), 2) for _ in range(n)]


def parse(frame):
    lines = frame.strip().splitlines()
    return {"id": lines[0].removeprefix("id: "), **json.loads(lines[1].removeprefix("data: "))}


async def test_a_reconnect_gets_what_it_missed_then_live_events_without_repeats(bus):
    for _ in range(3):
        bus.emit("thinking")
    stream = event_stream(bus, after="1", is_disconnected=never_gone(), poll_seconds=0.01)
    first = await read(stream, 2)
    assert [parse(f)["id"] for f in first] == ["2", "3"]
    bus.emit("tool_started", tool="gmail_list_drafts")
    live = parse((await read(stream, 1))[0])
    assert live["id"] == "4" and live["label"] == "Checking your drafts…" and "text" not in live
    await stream.aclose()
    assert bus.subscriber_count == 0


async def test_an_idle_stream_sends_pings_and_stops_when_the_browser_is_gone(bus):
    gone = False

    async def is_gone():
        return gone

    stream = event_stream(bus, after=None, is_disconnected=is_gone, ping_seconds=0.03, poll_seconds=0.01)
    assert (await read(stream, 1))[0] == ": ping\n\n"
    assert bus.subscriber_count == 1
    gone = True
    with pytest.raises(StopAsyncIteration):
        await asyncio.wait_for(stream.__anext__(), 2)
    assert bus.subscriber_count == 0


async def test_closing_a_stream_unsubscribes_even_mid_run(bus):
    bus.work_started()
    stream = event_stream(bus, after=None, is_disconnected=never_gone(), poll_seconds=0.01)
    await read(stream, 1)
    await stream.aclose()
    assert bus.subscriber_count == 0


async def test_mock_mode_plays_whole_runs_that_end_in_run_finished_or_error_and_stops_with_the_viewer(bus):
    stream = event_stream(bus, after=None, is_disconnected=never_gone(), mock=True, poll_seconds=0.01)
    seen: list[dict] = []
    while not {"run_finished", "error"} <= {e["type"] for e in seen}:
        seen.append(parse((await read(stream, 1))[0]))
    await stream.aclose()
    assert bus._mock_task is None  # the demo does not outlive its viewers
    for i, event in enumerate(seen):
        if event["type"] == "run_started":
            nxt = [e["type"] for e in seen[i + 1 :] if e["type"] in ("run_started", "run_finished", "error")]
            assert not nxt or nxt[0] in ("run_finished", "error")  # always closed before the next one opens
    await asyncio.sleep(0.01)  # let the cancelled demo close the run it had open
    assert bus.executions_running == 0 and bus.events_after(0)[-1].type in ("run_finished", "error")


async def test_without_a_viewer_in_mock_mode_nothing_plays(bus):
    await asyncio.sleep(0.05)
    assert bus._mock_task is None and bus.events_after(0) == []
