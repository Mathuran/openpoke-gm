"""Activity feed: a stub turn with one execution agent becomes the expected rows, tied by turn id."""

from __future__ import annotations

import asyncio
import json
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest

from server.openrouter_client import metering
from server.openrouter_client.metering import Meter
from server.services import activity
from server.services.activity import ActivitySources, CursorError, build_feed, decode_cursor, get_detail
from server.services.conversation import log as log_mod
from server.services.conversation.event_queue import EventQueue, InboundEvent
from server.services.conversation.log import ConversationLog
from server.services.execution.log_store import ExecutionAgentLogStore
from server.services.mock_gmail import MockGmail
from server.utils.timezones import resolve_user_timezone

AGENT = "Alice-invoices"


class _Memory:
    def append_entry(self, *args, **kwargs):
        pass

    def clear(self):
        pass


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setattr(log_mod, "_resolve_working_memory_log", _Memory)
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
    return SimpleNamespace(
        meter=meter,
        mock=mock,
        thread_id=thread.thread_id,
        conv=conv,
        logs=logs,
        sources=sources,
        triggers=triggers,
        path=tmp_path,
    )


def llm(meter, module, tools=(), cost=0.001, messages=None):
    record = meter.begin(
        "anthropic/claude-haiku-5.5", {"messages": messages or [{"role": "user", "content": "go"}]}, module
    )
    meter.end(
        record,
        {
            "choices": [
                {
                    "message": {
                        "content": "" if tools else "ok",
                        "tool_calls": [{"function": {"name": t, "arguments": "{}"}} for t in tools],
                    }
                }
            ],
            "usage": {"prompt_tokens": 100, "completion_tokens": 10, "cost": cost},
        },
    )


async def run_stub_turns(env):
    """Turn 1: the user asks; the interaction agent dispatches one agent that replies by mail.
    Turn 2: the agent's result wakes the interaction agent, which tells the user."""

    spawned = []

    async def execution_agent():
        llm(env.meter, "server.agents.execution_agent.runtime", tools=["GMAIL_REPLY_TO_THREAD"])
        args = {"thread_id": env.thread_id, "recipient_email": "alice@acme.test", "message_body": "Confirmed."}
        result = env.mock.execute("GMAIL_REPLY_TO_THREAD", "u1", args)
        env.logs.record_action(AGENT, f"Calling GMAIL_REPLY_TO_THREAD with: {json.dumps(args)[:200]}")
        env.logs.record_tool_response(AGENT, "GMAIL_REPLY_TO_THREAD", json.dumps(result))
        env.logs.record_agent_response(AGENT, "Replied to Alice confirming the Q4 invoice.")
        await event_queue.submit(InboundEvent(kind="execution", text=f"[SUCCESS] {AGENT}: Replied to Alice."))

    async def interaction_runner(events):
        for event in events:  # what InteractionAgentRuntime._record_inbound does
            if event.kind == "user":
                env.conv.record_user_message(event.text)
            else:
                env.conv.record_execution_message(event.text, kind=event.kind)
        if events[0].kind == "user":
            llm(
                env.meter,
                "server.agents.interaction_agent.runtime",
                tools=["send_message_to_agent"],
                messages=[{"role": "system", "content": "interaction"}, {"role": "user", "content": events[0].text}],
            )
            env.logs.record_request(AGENT, "Reply to Alice confirming the Q4 invoice")
            spawned.append(asyncio.get_running_loop().create_task(execution_agent()))
            env.conv.record_reply("On it.")
        else:
            llm(env.meter, "server.agents.interaction_agent.runtime", tools=["send_message_to_user"])
            env.conv.record_reply("Done: replied to Alice.")

    event_queue = EventQueue(runner=interaction_runner, settle_seconds=0)
    await event_queue.submit(InboundEvent(kind="user", text="confirm Alice's Q4 invoice"))
    for _ in range(100):
        await asyncio.sleep(0.01)
        if spawned and spawned[0].done() and event_queue.turns_started == 2 and not event_queue.turn_running:
            break
    await event_queue.close()


def by_verb(rows):
    return {(r["stream"], r["actor"], r["verb"]): r for r in rows}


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
    assert sum(r["stream"] == "llm" for r in rows) == 3
    gmail_rows = [r["verb"] for r in rows if r["stream"] == "gmail"]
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
    llm_turns = sorted((r["actor"], r["turn"] == first) for r in rows if r["stream"] == "llm")
    assert llm_turns == [("execution", True), ("interaction", False), ("interaction", True)]

    # Rows are time-ordered, ids unique, every field present.
    assert [r["ts"] for r in rows] == sorted(r["ts"] for r in rows)
    assert len({r["id"] for r in rows}) == len(rows)
    assert all(
        set(r) == {"id", "ts", "turn", "stream", "actor", "verb", "object", "status", "summary", "background"}
        for r in rows
    )
    assert rows[0]["verb"] == "USER_MESSAGE"

    rollups = {t["turn"]: t for t in feed["turns"]}
    assert rollups[first]["kinds"] == ["user"] and rollups[second]["kinds"] == ["execution"]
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
    assert [(r["stream"], r["verb"]) for r in newer["rows"]] == [("chat", "USER_MESSAGE")]
    assert newer["background"]["rows"] == 1  # the watcher-style poll is hidden, but counted
    with_bg = build_feed(env.sources, after=again["cursor"], background=True)
    assert [(r["stream"], r["verb"]) for r in with_bg["rows"]] == [
        ("chat", "USER_MESSAGE"),
        ("gmail", "GMAIL_FETCH_EMAILS"),
    ]
    assert with_bg["rows"][1]["actor"] == "gmail" and with_bg["rows"][1]["object"] == "from:alice"
    assert with_bg["rows"][1]["background"] is True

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
    assert [r["summary"] for r in rows if r["stream"] == "chat"] == ["fresh start"]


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

    interaction_row = next(
        r
        for r in rows
        if r["stream"] == "llm"
        and r["turn"] == keyed[("chat", "user", "USER_MESSAGE")]["turn"]
        and r["actor"] == "interaction"
    )
    detail = get_detail(interaction_row["id"], env.sources)["detail"]
    assert detail["call"]["tool_calls"][0]["name"] == "send_message_to_agent"
    assert detail["prompt"]["messages"][0] == {"role": "system", "content": "interaction"}

    request = get_detail(keyed[("agent", AGENT, "REQUEST")]["id"], env.sources)
    assert request["detail"]["instructions"] == "Reply to Alice confirming the Q4 invoice"
    assert get_detail("nope", env.sources) is None


def _ts(moment):
    return moment.astimezone(resolve_user_timezone()).strftime("%Y-%m-%d %H:%M:%S")


def test_legacy_lines_get_a_turn_by_time(env):
    """Lines written before turn ids (no attributes) join the turn whose LLM calls span them."""

    start = datetime.now(UTC).replace(microsecond=0) - timedelta(minutes=5)
    env.path.joinpath("llm_trace.jsonl").write_text(
        json.dumps(
            {
                "id": "llm_a",
                "ts": start.timestamp() + 0.2,
                "latency": 3.0,
                "turn": "t_old",
                "purpose": "interaction",
                "model": "m",
                "tool_calls": [],
                "reply": "hi",
                "cost_usd": 0.01,
            }
        )
        + "\n"
        + json.dumps({"purpose": "interaction", "model": "m", "started": 1.0, "ended": 2.0})
        + "\n"  # pre-id trace line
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
    chat = [r for r in rows if r["stream"] in ("chat", "agent")]
    assert [r["turn"] for r in chat] == ["t_old", "t_old", "t_old", None]
    legacy_result = chat[1]
    assert (legacy_result["stream"], legacy_result["actor"], legacy_result["status"]) == ("agent", "Bob-cal", "error")
    assert any(r["id"] == "llm:1" for r in rows)  # trace lines without an id still show


def test_watcher_trigger_and_wire_rows(env):
    from server.services.trigger.records import TriggerRecord

    env.conv.record_execution_message("Important: invoice overdue", kind="watcher")
    env.conv.record_execution_message("[SUCCESS] Standup-reminder: sent", kind="trigger")
    env.conv.record_execution_message("idle 3h", kind="heartbeat")
    env.mock.execute(
        "GMAIL_REPLY_TO_THREAD",
        "u1",
        {"thread_id": env.thread_id, "recipient_email": "bob@elsewhere.test", "message_body": "fwd"},
    )
    env.triggers.append(
        TriggerRecord(
            id=7,
            agent_name="Standup-reminder",
            payload="remind me at 9",
            status="active",
            next_trigger="2026-12-05T14:00:00Z",
            recurrence_rule="FREQ=DAILY",
            created_at="2026-12-04T12:00:00Z",
            updated_at="2026-12-04T12:00:00Z",
        )
    )
    keyed = by_verb(build_feed(env.sources)["rows"])
    assert ("gmail", "watcher", "IMPORTANT_EMAIL") in keyed
    assert ("trigger", "Standup-reminder", "TRIGGER_FIRED") in keyed
    assert ("trigger", "heartbeat", "HEARTBEAT") in keyed
    assert keyed[("trigger", "Standup-reminder", "TRIGGER_SET")]["object"] == "remind me at 9"
    wire = next(r for k, r in keyed.items() if k[2] == "SENT_EXTERNAL")
    assert wire["object"] == '"Re: Q4 invoice"' and "bob@elsewhere.test" in wire["summary"]


def test_new_lines_outside_a_turn_keep_no_turn(env):
    """The important email watcher and startup run outside turns: their rows are not pinned to one by time."""

    from server.utils.turn_context import turn_scope

    with turn_scope("t_busy"):
        env.conv.record_user_message("in a turn")
        llm(env.meter, "server.agents.interaction_agent.runtime")
    env.conv.record_execution_message("Important email from Bob", kind="watcher")  # same second, no turn
    llm(env.meter, "server.services.gmail.importance_classifier")
    rows = build_feed(env.sources, background=True)["rows"]
    assert {(r["actor"], r["turn"]) for r in rows} == {
        ("user", "t_busy"),
        ("interaction", "t_busy"),
        ("watcher", None),
        ("classifier", None),
    }
    # The watcher's alert is shown; its classifier call is background.
    assert {r["actor"] for r in build_feed(env.sources)["rows"]} == {"user", "interaction", "watcher"}


# ---- Gmail calls made by agents: one row each, under the agent ---------------------------
@pytest.fixture
def real_tools(env, monkeypatch):
    """The production Gmail tool and its log lines, wired to the test's mock and logs."""

    from server.agents.execution_agent.tools import gmail as gmail_tools
    from server.services.gmail import client as gmail_client
    from server.services.mock_gmail import MockComposio

    monkeypatch.setattr(gmail_tools, "_LOG_STORE", env.logs)
    monkeypatch.setattr(gmail_client, "_CLIENT", MockComposio(env.mock))
    previous = gmail_client.get_active_gmail_user_id()
    gmail_client._set_active_gmail_user_id("u1")
    gmail_client._clear_cached_profile()
    yield gmail_tools
    gmail_client._set_active_gmail_user_id(previous)
    gmail_client._clear_cached_profile()


def agent_tool_call(env, agent, tool, args, run):
    """What ExecutionAgentRuntime does: run the tool, then log 'Calling … with: …'."""

    result = run()
    env.logs.record_action(agent, f"Calling {tool} with: {json.dumps(args)[:200]}")
    env.logs.record_tool_response(agent, tool, json.dumps(result))
    return result


def test_one_reply_is_one_row_whose_actor_is_the_agent(env, real_tools):
    from server.utils.turn_context import turn_scope

    agent = "Acme Q4 Wire Approval"
    args = {"thread_id": env.thread_id, "recipient_email": "alice@acme.test", "message_body": "Approved."}
    with turn_scope("t_reply"):
        env.logs.record_request(agent, "Reply to Alice approving the wire")
        llm(env.meter, "server.agents.execution_agent.runtime", tools=["gmail_reply_to_thread"])
        agent_tool_call(env, agent, "gmail_reply_to_thread", args, lambda: real_tools.gmail_reply_to_thread(**args))
        env.logs.record_agent_response(agent, "Replied.")
    env.sources.agent_names = lambda: [agent]

    feed = build_feed(env.sources, background=True)  # nothing may hide behind the filter either
    replies = [r for r in feed["rows"] if "reply" in r["verb"].lower()]
    assert len(replies) == 1, replies
    (reply,) = replies
    assert (reply["stream"], reply["actor"], reply["verb"], reply["status"]) == (
        "gmail",
        agent,
        "GMAIL_REPLY_TO_THREAD",
        "ok",
    )
    assert reply["object"] == '"Q4 invoice"' and reply["turn"] == "t_reply" and reply["background"] is False
    assert all(r["actor"] != "gmail-execution-agent" for r in feed["rows"])
    detail = get_detail(reply["id"], env.sources)["detail"]
    assert detail["gmail"]["arguments"]["message_body"] == "Approved."
    assert any("GMAIL_REPLY_TO_THREAD succeeded" in line for line in detail["tool_log"])


def test_a_failed_gmail_call_makes_the_agent_row_an_error(env, real_tools):
    from server.utils.turn_context import turn_scope

    agent = "Acme Q4 Wire Approval"
    args = {"thread_id": "no-such-thread", "recipient_email": "alice@acme.test", "message_body": "x"}
    with turn_scope("t_fail"):
        env.logs.record_request(agent, "Reply")
        agent_tool_call(env, agent, "gmail_reply_to_thread", args, lambda: real_tools.gmail_reply_to_thread(**args))
    env.sources.agent_names = lambda: [agent]
    rows = [r for r in build_feed(env.sources, background=True)["rows"] if "REPLY" in r["verb"].upper()]
    assert [(r["actor"], r["status"]) for r in rows] == [(agent, "error")]


# The second spelling is the tool's name before the wire rename: logs written then still read.
@pytest.mark.parametrize("tool", ["search_email", "task_email_search"])
def test_search_task_fetches_nest_under_it(env, tool):
    from server.utils.turn_context import turn_scope

    agent = "Invoice finder"
    with turn_scope("t_search"):
        env.logs.record_request(agent, "Find Alice's invoices")
        # What the search tool does: log its queries and fetch, possibly several times.
        for query in ("from:alice invoice", "subject:Q4"):
            env.logs.record_action(tool, f"{tool} search | query={query} | max_results=10")
            env.mock.execute("GMAIL_FETCH_EMAILS", "u1", {"query": query})
        env.logs.record_action(tool, f"{tool} completed | queries=2 | emails=1")
        env.logs.record_action(agent, f'Calling {tool} with: {{"search_query": "Alice invoices"}}')
        env.logs.record_tool_response(agent, tool, '{"emails": []}')
    env.mock.execute("GMAIL_FETCH_EMAILS", "u1", {"query": "label:INBOX"})  # the watcher, after the turn
    env.sources.agent_names = lambda: [agent]

    feed = build_feed(env.sources)
    gmail = [r for r in feed["rows"] if r["stream"] == "gmail"]
    assert [(r["actor"], r["verb"]) for r in gmail] == [(agent, tool)]
    assert gmail[0]["turn"] == "t_search" and "2 Gmail call(s)" in gmail[0]["summary"]
    detail = get_detail(gmail[0]["id"], env.sources)["detail"]
    assert [c["arguments"]["query"] for c in detail["gmail_calls"]] == ["from:alice invoice", "subject:Q4"]
    assert len(detail["tool_log"]) == 3
    assert feed["background"]["gmail_calls"] == 1  # the watcher poll, hidden
    shown = build_feed(env.sources, background=True)["rows"]
    assert [r["object"] for r in shown if r["background"]] == ["label:INBOX"]


@pytest.mark.parametrize("tool", ["create_trigger", "createTrigger"])
def test_trigger_tool_log_folds_into_the_agents_call(env, tool):
    from server.utils.turn_context import turn_scope

    agent = "Standup reminder"
    with turn_scope("t_trig"):
        env.logs.record_request(agent, "Remind me daily at 9")
        env.logs.record_action(agent, f"{tool} succeeded | trigger_id=3")  # written by the tool
        env.logs.record_action(agent, f'Calling {tool} with: {{"payload": "standup"}}')
    env.sources.agent_names = lambda: [agent]
    rows = [r for r in build_feed(env.sources)["rows"] if "trigger" in r["verb"].lower()]
    assert [(r["actor"], r["verb"], r["stream"]) for r in rows] == [(agent, tool, "trigger")]
