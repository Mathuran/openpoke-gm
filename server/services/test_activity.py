"""Activity feed: a stub turn with one execution agent becomes the expected rows, tied by turn id."""

from __future__ import annotations

import asyncio
import json
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from server.openrouter_client import metering
from server.openrouter_client.metering import Meter
from server.services import activity
from server.services.activity import ActivitySources, CursorError, build_feed, decode_cursor, get_detail
from server.services.conversation import log as log_mod
from server.services.conversation.inbox import InboundEvent, Inbox
from server.services.conversation.log import ConversationLog
from server.services.execution.log_store import ExecutionAgentLogStore
from server.services.mocked_gmail import MockGmail
from server.utils.timezones import resolve_user_timezone

AGENT = "Alice-invoices"


class _Memory:
    def append_entry(self, *args, **kwargs):
        pass

    def clear(self):
        pass


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setattr(log_mod, "_resolve_working_memory_log", lambda: _Memory())
    monkeypatch.setattr(ConversationLog, "_notify_summarization", lambda self: None)
    monkeypatch.setattr(metering, "_data_dir", lambda: tmp_path)
    meter = Meter()
    meter.enable_default()
    mock = MockGmail()
    thread = mock.deliver(frm="Alice Chen <alice@acme.test>", subject="Q4 invoice", text="Can you confirm?")
    conv = ConversationLog(tmp_path / "conversation" / "poke_conversation.log")
    logs = ExecutionAgentLogStore(tmp_path / "execution_agents")
    triggers = []
    sources = ActivitySources(
        conversation=conv,
        exec_logs=logs,
        trace_path=tmp_path / "llm_trace.jsonl",
        prompts_path=tmp_path / "llm_prompts.jsonl",
        mock=mock,
        triggers=lambda: list(triggers),
        agent_names=lambda: [AGENT],
        tz=resolve_user_timezone(),
    )
    return SimpleNamespace(meter=meter, mock=mock, thread_id=thread.thread_id, conv=conv, logs=logs,
                           sources=sources, triggers=triggers, path=tmp_path)


def llm(meter, module, tools=(), cost=0.001, messages=None):
    record = meter.begin("anthropic/claude-haiku-5.5", {"messages": messages or [{"role": "user", "content": "go"}]}, module)
    meter.end(record, {
        "choices": [{"message": {"content": "" if tools else "ok", "tool_calls": [
            {"function": {"name": t, "arguments": "{}"}} for t in tools]}}],
        "usage": {"prompt_tokens": 100, "completion_tokens": 10, "cost": cost},
    })


async def run_stub_turns(env):
    """Turn 1: the user asks; the talker dispatches one agent that replies by mail.
    Turn 2: the agent's result wakes the talker, which tells the user."""

    spawned = []

    async def execution_agent():
        llm(env.meter, "server.agents.execution_agent.runtime", tools=["GMAIL_REPLY_TO_THREAD"])
        args = {"thread_id": env.thread_id, "recipient_email": "alice@acme.test", "message_body": "Confirmed."}
        result = env.mock.execute("GMAIL_REPLY_TO_THREAD", "u1", args)
        env.logs.record_action(AGENT, f"Calling GMAIL_REPLY_TO_THREAD with: {json.dumps(args)[:200]}")
        env.logs.record_tool_response(AGENT, "GMAIL_REPLY_TO_THREAD", json.dumps(result))
        env.logs.record_agent_response(AGENT, "Replied to Alice confirming the Q4 invoice.")
        await inbox.submit(InboundEvent(kind="agent", text=f"[SUCCESS] {AGENT}: Replied to Alice."))

    async def talker(events):
        for event in events:  # what InteractionAgentRuntime._record_inbound does
            if event.kind == "user":
                env.conv.record_user_message(event.text)
            else:
                env.conv.record_agent_message(event.text, source=event.kind)
        if events[0].kind == "user":
            llm(env.meter, "server.agents.interaction_agent.runtime", tools=["send_message_to_agent"],
                messages=[{"role": "system", "content": "talker"}, {"role": "user", "content": events[0].text}])
            env.logs.record_request(AGENT, "Reply to Alice confirming the Q4 invoice")
            spawned.append(asyncio.get_running_loop().create_task(execution_agent()))
            env.conv.record_reply("On it.")
        else:
            llm(env.meter, "server.agents.interaction_agent.runtime", tools=["send_message_to_user"])
            env.conv.record_reply("Done: replied to Alice.")

    inbox = Inbox(runner=talker, settle_seconds=0)
    await inbox.submit(InboundEvent(kind="user", text="confirm Alice's Q4 invoice"))
    for _ in range(100):
        await asyncio.sleep(0.01)
        if spawned and spawned[0].done() and inbox.turns_started == 2 and not inbox.turn_running:
            break
    await inbox.close()


def by_verb(rows):
    return {(r["source"], r["actor"], r["verb"]): r for r in rows}


async def test_stub_turn_with_one_agent_produces_rows_tied_by_turn(env):
    await run_stub_turns(env)
    feed = build_feed(env.sources)
    rows = feed["rows"]
    keyed = by_verb(rows)

    expected = [
        ("chat", "user", "USER_MESSAGE"),
        ("agent", AGENT, "REQUEST"),
        ("gmail", AGENT, "GMAIL_REPLY_TO_THREAD"),
        ("gmail", AGENT, "SENT_EXTERNAL"),
        ("agent", AGENT, "RESPONSE"),
        ("chat", "poke", "REPLY"),
        ("agent", AGENT, "RESULT"),
    ]
    for key in expected:
        assert key in keyed, (key, sorted(keyed))
    assert sum(r["source"] == "llm" for r in rows) == 3
    gmail_rows = [r["verb"] for r in rows if r["source"] == "gmail"]
    # The audit entry folded into the agent's action; Alice has no mock mailbox, so the reply left.
    assert gmail_rows == ["GMAIL_REPLY_TO_THREAD", "SENT_EXTERNAL"]
    wire = keyed[("gmail", AGENT, "SENT_EXTERNAL")]
    assert wire["object"] == '"Re: Q4 invoice"' and "alice@acme.test" in wire["summary"]
    reply = keyed[("gmail", AGENT, "GMAIL_REPLY_TO_THREAD")]
    assert reply["object"] == '"Q4 invoice"' and reply["status"] == "ok"

    # Every row has a turn; the agent's work belongs to the turn that dispatched it.
    turns = {r["turn"] for r in rows}
    assert None not in turns and len(turns) == 2
    first = keyed[("chat", "user", "USER_MESSAGE")]["turn"]
    second = keyed[("agent", AGENT, "RESULT")]["turn"]
    assert first != second
    for key in expected[:5]:
        assert keyed[key]["turn"] == first, key
    llm_turns = sorted((r["actor"], r["turn"] == first) for r in rows if r["source"] == "llm")
    assert llm_turns == [("execution", True), ("interaction", False), ("interaction", True)]

    # Rows are time-ordered, ids unique, every field present.
    assert [r["ts"] for r in rows] == sorted(r["ts"] for r in rows)
    assert len({r["id"] for r in rows}) == len(rows)
    assert all(set(r) == {"id", "ts", "turn", "source", "actor", "verb", "object", "status", "summary"} for r in rows)
    assert rows[0]["verb"] == "USER_MESSAGE"

    rollups = {t["turn"]: t for t in feed["turns"]}
    assert rollups[first]["wake"] == ["user"] and rollups[second]["wake"] == ["agent"]
    assert rollups[first]["llm_calls"] == 2 and rollups[second]["llm_calls"] == 1
    assert rollups[first]["cost_usd"] == pytest.approx(0.002)
    assert rollups[first]["agents"] == [AGENT] and rollups[first]["duration_s"] >= 0


async def test_cursor_returns_only_new_rows(env):
    await run_stub_turns(env)
    feed = build_feed(env.sources)
    again = build_feed(env.sources, after=feed["cursor"])
    assert again["rows"] == [] and again["has_more"] is False

    env.conv.record_user_message("thanks!")
    env.mock.execute("GMAIL_FETCH_EMAILS", "u1", {"query": "from:alice"})  # e.g. the watcher, no agent
    newer = build_feed(env.sources, after=again["cursor"])
    assert [(r["source"], r["verb"]) for r in newer["rows"]] == [("chat", "USER_MESSAGE"), ("gmail", "GMAIL_FETCH_EMAILS")]
    assert newer["rows"][1]["actor"] == "gmail" and newer["rows"][1]["object"] == "from:alice"

    # Paging: a small limit never skips rows; following has_more reaches the same set.
    seen, cursor = [], build_feed(env.sources, limit=1)["cursor"]
    env.conv.record_reply("one")
    env.conv.record_reply("two")
    env.conv.record_reply("three")
    while True:
        page = build_feed(env.sources, after=cursor, limit=2)
        seen.extend(r["summary"] for r in page["rows"])
        cursor = page["cursor"]
        if not page["has_more"]:
            break
    assert seen == ["one", "two", "three"]


async def test_cleared_logs_restart_the_cursor(env):
    await run_stub_turns(env)
    cursor = build_feed(env.sources)["cursor"]
    env.conv.clear()
    env.conv.record_user_message("fresh start")
    rows = build_feed(env.sources, after=cursor)["rows"]
    assert [r["summary"] for r in rows if r["source"] == "chat"] == ["fresh start"]


def test_bad_cursor_is_rejected(env):
    with pytest.raises(CursorError):
        build_feed(env.sources, after="not-a-cursor!!")
    assert decode_cursor(activity.encode_cursor({"chat": (2, "c1-x")})) == {"chat": (2, "c1-x")}


async def test_detail_has_args_result_and_prompt(env):
    await run_stub_turns(env)
    rows = build_feed(env.sources)["rows"]
    keyed = by_verb(rows)

    action = get_detail(keyed[("gmail", AGENT, "GMAIL_REPLY_TO_THREAD")]["id"], env.sources)
    assert action["detail"]["gmail"]["arguments"]["recipient_email"] == "alice@acme.test"
    assert json.loads(action["detail"]["result"])["successful"] is True
    assert action["turn"]["llm_calls"] == 2

    talker = next(r for r in rows if r["source"] == "llm" and r["turn"] == keyed[("chat", "user", "USER_MESSAGE")]["turn"]
                  and r["actor"] == "interaction")
    detail = get_detail(talker["id"], env.sources)["detail"]
    assert detail["call"]["tool_calls"][0]["name"] == "send_message_to_agent"
    assert detail["prompt"]["messages"][0] == {"role": "system", "content": "talker"}

    request = get_detail(keyed[("agent", AGENT, "REQUEST")]["id"], env.sources)
    assert request["detail"]["instructions"] == "Reply to Alice confirming the Q4 invoice"
    assert get_detail("nope", env.sources) is None


def _ts(moment):
    return moment.astimezone(resolve_user_timezone()).strftime("%Y-%m-%d %H:%M:%S")


def test_legacy_lines_get_a_turn_by_time(env):
    """Lines written before turn ids (no attributes) join the turn whose LLM calls span them."""

    start = datetime.now(timezone.utc).replace(microsecond=0) - timedelta(minutes=5)
    env.path.joinpath("llm_trace.jsonl").write_text(
        json.dumps({"id": "llm_a", "ts": start.timestamp() + 0.2, "latency": 3.0, "turn": "t_old",
                    "purpose": "interaction", "model": "m", "tool_calls": [], "reply": "hi", "cost_usd": 0.01}) + "\n"
        + json.dumps({"purpose": "interaction", "model": "m", "started": 1.0, "ended": 2.0}) + "\n"  # pre-id trace line
    )
    env.conv._path.parent.mkdir(parents=True, exist_ok=True)
    env.conv._path.write_text(
        f'<user_message timestamp="{_ts(start)}">hello</user_message>\n'
        f'<agent_message timestamp="{_ts(start + timedelta(seconds=2))}">[FAILED] Bob-cal: no access</agent_message>\n'
        f'<poke_reply timestamp="{_ts(start + timedelta(seconds=3))}">hi</poke_reply>\n'
        f'<poke_reply timestamp="{_ts(start + timedelta(minutes=2))}">much later</poke_reply>\n'
    )
    env.mock.audit.clear()
    rows = build_feed(env.sources)["rows"]
    chat = [r for r in rows if r["source"] in ("chat", "agent")]
    assert [r["turn"] for r in chat] == ["t_old", "t_old", "t_old", None]
    legacy_result = chat[1]
    assert (legacy_result["source"], legacy_result["actor"], legacy_result["status"]) == ("agent", "Bob-cal", "error")
    assert any(r["id"] == "llm:1" for r in rows)  # trace lines without an id still show


def test_watcher_trigger_and_wire_rows(env):
    from server.services.triggers.models import TriggerRecord

    env.conv.record_agent_message("Important: invoice overdue", source="watcher")
    env.conv.record_agent_message("[SUCCESS] Standup-reminder: sent", source="trigger")
    env.conv.record_agent_message("idle 3h", source="heartbeat")
    env.mock.execute("GMAIL_REPLY_TO_THREAD", "u1", {"thread_id": env.thread_id, "recipient_email": "bob@elsewhere.test",
                                                     "message_body": "fwd"})
    env.triggers.append(TriggerRecord(id=7, agent_name="Standup-reminder", payload="remind me at 9", status="active",
                                      next_trigger="2026-12-05T14:00:00Z", recurrence_rule="FREQ=DAILY",
                                      created_at="2026-12-04T12:00:00Z", updated_at="2026-12-04T12:00:00Z"))
    keyed = by_verb(build_feed(env.sources)["rows"])
    assert ("gmail", "watcher", "IMPORTANT_EMAIL") in keyed
    assert ("trigger", "Standup-reminder", "TRIGGER_FIRED") in keyed
    assert ("trigger", "heartbeat", "HEARTBEAT") in keyed
    assert keyed[("trigger", "Standup-reminder", "TRIGGER_SET")]["object"] == "remind me at 9"
    wire = next(r for k, r in keyed.items() if k[2] == "SENT_EXTERNAL")
    assert wire["object"] == '"Re: Q4 invoice"' and "bob@elsewhere.test" in wire["summary"]


def test_new_lines_outside_a_turn_keep_no_turn(env):
    """The importance watcher and startup run outside turns: their rows are not pinned to one by time."""

    from server.utils.turn_context import turn_scope

    with turn_scope("t_busy"):
        env.conv.record_user_message("in a turn")
        llm(env.meter, "server.agents.interaction_agent.runtime")
    env.conv.record_agent_message("Important email from Bob", source="watcher")  # same second, no turn
    llm(env.meter, "server.services.gmail.importance_watcher")
    rows = build_feed(env.sources)["rows"]
    assert {(r["actor"], r["turn"]) for r in rows} == {
        ("user", "t_busy"), ("interaction", "t_busy"), ("watcher", None), ("classifier", None)}
