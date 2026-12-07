"""Golden snapshot of everything the LLMs are shown: prompts, tool schemas, event blocks, log renderings.

Wording is behaviour here. Renames of code (Gate 2 of the naming work) must leave this snapshot byte-identical;
renames of the wire layer (prompt wording, tags, tool names) change it only by the substitutions listed in
docs/NAMING.md, section C, checked by the mapping proof in test_wire_mapping.py.

Regenerate on purpose with:  UPDATE_GOLDEN=1 pytest server/test_golden_llm_text.py
"""

from __future__ import annotations

import json
import os
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from server.agents.execution_agent import agent as execution_agent
from server.agents.execution_agent.tasks.search_email import schemas as search_schemas
from server.agents.execution_agent.tasks.search_email import system_prompt as search_prompt
from server.agents.execution_agent.tools import registry as execution_tools
from server.agents.interaction_agent import agent as interaction_agent
from server.agents.interaction_agent import runtime as interaction_runtime
from server.agents.interaction_agent import tools as interaction_tools
from server.services.conversation import core_memory
from server.services.conversation import log as conversation_log_module
from server.services.conversation.event_queue import InboundEvent
from server.services.conversation.summarization import prompt_builder
from server.services.conversation.summarization.state import LogEntry, SummaryState
from server.services.conversation.summarization.working_memory_log import WorkingMemoryLog
from server.services.execution import history_search
from server.services.execution.directory import AgentRecord
from server.services.gmail import importance_classifier

GOLDEN = Path(__file__).parent / "testdata" / "golden_llm_text.json"
NOW = datetime(2026, 12, 4, 12, 0, tzinfo=UTC)


class _Memory:
    """Stands in for the working memory log, so recording does not touch disk."""

    def append_entry(self, *args: Any, **kwargs: Any) -> None:
        pass


def _records() -> list[AgentRecord]:
    return [
        AgentRecord(
            name="Email Alice",
            description="reply to alice@acme.test about the invoice",
            summary="Sent the reply",
            entities=["alice@acme.test", "Invoice 42"],
            aliases=["invoice"],
            created_at=NOW - timedelta(days=9),
            last_used_at=NOW - timedelta(days=9),
            use_count=3,
        ),
        AgentRecord(
            name="Weekly digest",
            description="send the digest every Monday",
            created_at=NOW - timedelta(days=2),
            last_used_at=NOW - timedelta(hours=5),
            use_count=1,
        ),
    ]


def _conversation_transcript(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> str:
    monkeypatch.setattr(conversation_log_module, "_resolve_working_memory_log", _Memory)
    monkeypatch.setattr(conversation_log_module, "now_in_user_timezone", lambda fmt=None, **_: "2026-12-04 12:00:00")
    log = conversation_log_module.ConversationLog(tmp_path / "conversation.log")
    monkeypatch.setattr(log, "_notify_summarization", lambda: None)
    log.record_user_message("email Sam about <the> plan & budget")
    log.record_execution_message("[SUCCESS] Email Sam: drafted", kind="execution")
    log.record_execution_message("Trigger fired", kind="trigger")
    log.record_execution_message("Important email watcher notification:\nfrom Sam", kind="watcher")
    log.record_reply("On it.\nI will tell you when it is sent.")
    log.record_wait("nothing new")
    return log.load_transcript()


def _execution_history(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    from server.services.execution import log_store as log_store_module
    from server.services.execution.log_store import ExecutionAgentLogStore

    monkeypatch.setattr(log_store_module, "now_in_user_timezone", lambda fmt=None, **_: "2026-12-04 12:00:00")
    store = ExecutionAgentLogStore(tmp_path / "execution_agents")
    name = "Email Alice"
    store.record_request(name, "reply to alice about invoice 42")
    store.record_action(name, 'Calling gmail_fetch_emails with: {"query": "from:alice"}')
    store.record_tool_response(name, "gmail_fetch_emails", '{"messages": []}')
    store.record_agent_response(name, "Sent the reply.")
    monkeypatch.setattr(execution_agent, "get_execution_agent_log_store", lambda: store)
    monkeypatch.setattr(execution_agent, "get_agent_directory", lambda: _FakeDirectory(_records()))
    agent = execution_agent.ExecutionAgent(name, history_tokens=0)
    return {
        "system_prompt": agent.build_system_prompt(),
        "system_prompt_with_history": agent.build_system_prompt_with_history(),
        "messages": agent.build_messages_for_llm("do the thing"),
        "log_transcript": store.load_transcript(name),
    }


class _FakeDirectory:
    def __init__(self, records: list[AgentRecord]):
        self._by_name = {r.name: r for r in records}

    def get(self, name: str) -> AgentRecord | None:
        return self._by_name.get(name)


def _classifier(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    from server.services.gmail.processing import ProcessedEmail

    email = ProcessedEmail(
        id="m1",
        thread_id="t1",
        query="",
        subject="Invoice 42",
        sender="alice@acme.test",
        recipient="me@example.test",
        timestamp=NOW,
        label_ids=["INBOX", "UNREAD"],
        has_attachments=True,
        attachment_count=1,
        attachment_filenames=["invoice.pdf"],
        clean_text="Please pay by Friday.",
    )
    return {
        "system_prompt": importance_classifier._SYSTEM_PROMPT,
        "tool_schema": importance_classifier._TOOL_SCHEMA,
        "email_payload": importance_classifier._format_email_payload(email),
    }


async def _history_search_prompt(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    seen: dict[str, Any] = {}

    async def fake_ask(content: str) -> dict[str, Any]:
        seen["content"] = content
        return {"choices": [{"message": {"content": "1"}}]}

    monkeypatch.setattr(history_search, "_ask", fake_ask)
    monkeypatch.setattr(
        history_search,
        "candidates",
        lambda proposed, request: [
            ("Weekly digest", "send the digest every Monday", []),
            ("Email Alice", "Sent the reply | aka invoice", ["Sent the reply."]),
        ],
    )
    await history_search.resolve_helper("Email Alice", "send the digest")
    return {"system_prompt": history_search.SYSTEM, "request": seen.get("content", "")}


async def collect(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    transcript = _conversation_transcript(tmp_path, monkeypatch)
    events = [
        InboundEvent(kind=kind, text=f"{'agent' if kind == 'execution' else kind} <text> & more")
        for kind in ("user", "execution", "trigger", "watcher", "heartbeat")
    ]
    working_set = interaction_agent.render_working_set(_records(), "alice invoice", NOW, pinned=["Weekly digest"])
    monkeypatch.setattr(search_prompt, "datetime", _FrozenDatetime)

    memory = core_memory.CoreMemory(tmp_path / "core_memory.md", identity_check=lambda anchor, proposed: None)

    wm = WorkingMemoryLog(tmp_path / "working_memory.log")
    wm.write_summary_state(
        SummaryState(
            summary_text="Timeline & Commitments:\n- 2026-12-05 09:00 call with Sam",
            last_index=3,
            updated_at=NOW,
            unsummarized_entries=[LogEntry(tag="user_message", payload="hi", timestamp="2026-12-04 12:00:00")],
        )
    )
    entries = [
        LogEntry(tag="user_message", payload="email Sam", index=4),
        LogEntry(tag="execution_message", payload="[SUCCESS] Email Sam: sent", index=5),
        LogEntry(tag="assistant_reply", payload="Sent.", index=6),
        LogEntry(tag="wait", payload="", index=7),
    ]
    summary_prompt = prompt_builder.build_summarization_prompt("Old summary", entries)

    return {
        "interaction.system_prompt": interaction_agent.SYSTEM_PROMPT,
        "interaction.tool_schemas": interaction_tools.build_tool_schemas(),
        "interaction.failure_notice": interaction_runtime.FAILURE_NOTICE,
        "interaction.event_blocks": interaction_runtime.render_event_blocks(events),
        "interaction.working_set": working_set,
        "interaction.message_user_turn": interaction_agent.prepare_message_with_history(
            "email Sam", transcript, "user", working_set=working_set
        ),
        "interaction.message_agent_turn": interaction_agent.prepare_message_with_history(
            "[SUCCESS] Email Sam: sent", transcript, "execution", working_set="None"
        ),
        "interaction.message_grouped_turn": interaction_agent.prepare_message_with_history(
            "", transcript, working_set="None", current_turn=interaction_runtime.render_event_blocks(events)
        ),
        "interaction.core_memory": memory.render(),
        "conversation_log.transcript": transcript,
        "working_memory.transcript": wm.render_transcript(),
        "summarizer.system_prompt": summary_prompt.system_prompt,
        "summarizer.messages": summary_prompt.messages,
        "execution.tool_schemas": execution_tools.build_tool_schemas(),
        "execution.agent": _execution_history(tmp_path, monkeypatch),
        "search_email.system_prompt": search_prompt.build_system_prompt(),
        "search_email.schemas": search_schemas.build_schemas(),
        "importance_classifier": _classifier(monkeypatch),
        "history_search": await _history_search_prompt(monkeypatch),
        "constants": {
            "execution.system_prompt_template": execution_agent.SYSTEM_PROMPT_TEMPLATE,
            "execution.aliases_instruction": execution_agent.ALIASES_INSTRUCTION,
        },
    }


class _FrozenDatetime(datetime):
    @classmethod
    def now(cls, tz: Any = None) -> datetime:  # type: ignore[override]
        return NOW


async def test_llm_facing_text_matches_the_golden_snapshot(tmp_path, monkeypatch):
    actual = json.loads(json.dumps(await collect(tmp_path, monkeypatch), default=str))
    if os.environ.get("UPDATE_GOLDEN") == "1":
        GOLDEN.parent.mkdir(parents=True, exist_ok=True)
        GOLDEN.write_text(json.dumps(actual, indent=2, ensure_ascii=False, sort_keys=True) + "\n", encoding="utf-8")
    expected = json.loads(GOLDEN.read_text(encoding="utf-8"))
    changed = sorted(key for key in expected.keys() | actual.keys() if expected.get(key) != actual.get(key))
    assert not changed, f"LLM-facing text changed in: {changed} (UPDATE_GOLDEN=1 regenerates; review the diff)"
