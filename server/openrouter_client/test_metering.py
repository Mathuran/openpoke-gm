"""LLM metering: always-on trace, turn ids, prompt sidecar cap, bounded memory, never raising."""

import asyncio
import json

import pytest

from server.openrouter_client import client as oc
from server.openrouter_client import metering
from server.openrouter_client.metering import PROMPT_CAP_BYTES, Meter, cap_messages
from server.services.conversation.event_queue import EventQueue, InboundEvent
from server.utils.turn_context import current_turn, turn_scope

# server/conftest.py points the trace at a temp dir for the session; these tests check the
# real lookup (``data_dir()`` read at write time), so they restore it.
REAL_DATA_DIR = metering._data_dir

# Fields the benchmark's traces.jsonl had before this change; they must all stay.
BENCH_FIELDS = {
    "purpose",
    "model",
    "started",
    "ended",
    "prompt_tokens",
    "completion_tokens",
    "cached_tokens",
    "cost_usd",
    "cost_source",
    "prompt_chars",
    "n_messages",
    "n_tools",
    "tool_calls",
    "reply",
    "error",
    "latency",
}

RESPONSE = {
    "choices": [{"message": {"content": "hi", "tool_calls": [{"function": {"name": "wait", "arguments": "{}"}}]}}],
    "usage": {"prompt_tokens": 10, "completion_tokens": 2, "cost": 0.001},
}


def lines(path):
    return [json.loads(line) for line in path.read_text().splitlines()]


@pytest.fixture(autouse=True)
def real_data_dir(monkeypatch):
    monkeypatch.setattr(metering, "_data_dir", REAL_DATA_DIR)


@pytest.fixture
def data(tmp_path, monkeypatch):
    monkeypatch.setenv("OPENPOKE_DATA_DIR", str(tmp_path))
    return tmp_path


def call(meter, messages=None, module="server.agents.interaction_agent.runtime", response=RESPONSE):
    record = meter.begin(
        "anthropic/claude-haiku-5.5", {"messages": messages or [{"role": "user", "content": "hi"}]}, module
    )
    meter.end(record, response)
    return record


def test_default_mode_traces_to_data_dir_resolved_at_write_time(tmp_path, monkeypatch):
    meter = Meter()
    meter.enable_default()  # like import time, before OPENPOKE_DATA_DIR is known
    monkeypatch.setenv("OPENPOKE_DATA_DIR", str(tmp_path))
    with turn_scope("t_1"):
        record = call(meter)

    (trace,) = lines(tmp_path / "llm_trace.jsonl")
    assert set(trace) >= BENCH_FIELDS
    assert trace["id"] == record.id and trace["id"].startswith("llm_")
    assert trace["turn"] == "t_1" and trace["ts"] > 1.7e9
    assert trace["purpose"] == "interaction" and trace["cost_usd"] == 0.001
    (prompt,) = lines(tmp_path / "llm_prompts.jsonl")
    assert prompt["id"] == record.id and prompt["turn"] == "t_1"
    assert prompt["messages"] == [{"role": "user", "content": "hi"}] and prompt["truncated"] is False


def test_benchmark_mode_keeps_its_trace_file_and_format(data, tmp_path):
    meter = Meter()
    bench_trace = tmp_path / "run" / "traces.jsonl"
    bench_trace.parent.mkdir()
    meter.enable(trace_path=str(bench_trace), max_usd=5.0)
    call(meter)
    (trace,) = lines(bench_trace)
    assert set(trace) >= BENCH_FIELDS and set(trace) - BENCH_FIELDS == {"id", "ts", "turn"}
    assert not (data / "llm_trace.jsonl").exists()  # the app trace is only for the app's mode
    assert (data / "llm_prompts.jsonl").exists()


def test_prompt_sidecar_is_capped_per_call(data):
    meter = Meter()
    meter.enable_default()
    huge = [{"role": "system", "content": "S" * 30_000}] + [
        {"role": "user" if i % 2 else "assistant", "content": f"m{i} " + "x" * 9_000} for i in range(40)
    ]
    call(meter, messages=huge)
    raw = (data / "llm_prompts.jsonl").read_text().splitlines()[0]
    assert len(raw.encode()) <= PROMPT_CAP_BYTES
    prompt = json.loads(raw)
    assert prompt["truncated"] is True
    assert prompt["messages"][0]["role"] == "system"
    assert prompt["messages"][-1]["content"].startswith("m39")  # the newest message survives
    # The trace line itself stays small and still reports the real prompt size.
    (trace,) = lines(data / "llm_trace.jsonl")
    assert trace["prompt_chars"] > 300_000 and len(json.dumps(trace)) < 5_000


def test_cap_messages_edge_cases():
    small = [{"role": "user", "content": "hi"}]
    assert cap_messages(small, 1_000) == (small, False)
    blocks = [
        {"role": "system", "content": [{"type": "text", "text": "T" * 5_000, "cache_control": {"type": "ephemeral"}}]}
    ]
    capped, truncated = cap_messages(blocks, 2_000)
    assert truncated and len(json.dumps(capped)) <= 2_000
    # Two messages full of non-content fields: falls back to cut JSON text, still within the cap.
    odd = [
        {"role": "user", "content": "a", "extra": '"' * 5_000},
        {"role": "user", "content": "b", "extra": "y" * 5_000},
    ]
    capped, truncated = cap_messages(odd, 1_000)
    assert truncated and isinstance(capped, str) and len(json.dumps(capped)) <= 1_000


def test_memory_is_capped_without_breaking_mark_since_or_spend(data):
    meter = Meter()
    meter.enable_default()
    meter.max_calls = 3
    first = meter.mark()
    records = [call(meter) for _ in range(5)]
    assert len(meter.calls) == 3
    assert meter.since(first) == records[2:]  # what is left of the window
    mark = meter.mark()
    assert mark == 5
    later = [call(meter), call(meter, module="benchmarks.judge")]
    assert meter.since(mark) == later
    assert meter.since(meter.mark()) == []
    assert meter.spent() == pytest.approx(0.007)
    assert meter.spent(include_judge=False) == pytest.approx(0.006)


def test_trace_writes_never_raise(tmp_path, monkeypatch):
    blocker = tmp_path / "not-a-dir"
    blocker.write_text("x")
    monkeypatch.setenv("OPENPOKE_DATA_DIR", str(blocker))  # every write fails
    meter = Meter()
    meter.enable_default()
    record = call(meter, messages=[{"role": "user", "content": object()}])
    assert meter.calls == [record] and meter.in_flight == 0

    meter.enable(trace_path=str(tmp_path))  # a directory: open() fails
    call(meter)
    assert len(meter.calls) == 2


async def test_execution_tasks_inherit_the_turn_that_spawned_them(data):
    meter = Meter()
    meter.enable_default()
    spawned = []

    async def execution_agent():
        await asyncio.sleep(0.05)  # finishes after the turn that started it
        call(meter, module="server.agents.execution_agent.runtime")

    async def runner(events):
        call(meter)  # the interaction agent's own call
        spawned.append(asyncio.get_running_loop().create_task(execution_agent()))

    event_queue = EventQueue(runner=runner, settle_seconds=0)
    await event_queue.submit(InboundEvent(kind="user", text="email Sam"))
    await asyncio.sleep(0.01)
    await event_queue.submit(InboundEvent(kind="user", text="and Bob"))
    await asyncio.sleep(0.01)
    await asyncio.gather(*spawned)
    await event_queue.close()

    assert current_turn() is None  # the consumer's turn never leaks out
    by_purpose = {}
    for trace in lines(data / "llm_trace.jsonl"):
        by_purpose.setdefault(trace["purpose"], []).append(trace["turn"])
    interaction, execution = by_purpose["interaction"], by_purpose["execution"]
    assert len(set(interaction)) == 2 and None not in interaction  # one id per turn
    assert sorted(execution) == sorted(interaction)  # each agent carries the turn that dispatched it


async def test_request_chat_completion_records_through_the_meter(data, monkeypatch):
    meter = Meter()
    meter.enable_default()
    monkeypatch.setattr(oc, "METER", meter)

    async def fake_post(url, payload, api_key):
        assert payload["usage"] == {"include": True}  # cost is reported when metering
        return RESPONSE

    monkeypatch.setattr(oc, "_post_chat_completion", fake_post)
    with turn_scope("t_x"):
        await oc.request_chat_completion(model="openai/gpt-x", messages=[{"role": "user", "content": "q"}], system="s")
    (trace,) = lines(data / "llm_trace.jsonl")
    assert trace["turn"] == "t_x" and trace["tool_calls"] == [{"name": "wait", "arguments": "{}"}]
    (prompt,) = lines(data / "llm_prompts.jsonl")
    assert [m["role"] for m in prompt["messages"]] == ["system", "user"]


def test_module_meter_is_on_by_default():
    assert metering.METER.enabled
