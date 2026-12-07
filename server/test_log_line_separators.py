"""A message with a form feed, NEL or U+2028 in it is kept in the history (review S5-04, S6-06, S4-07).

Text pasted from a PDF or a web page carries these characters. ``str.splitlines()`` cut such an entry in two, and neither
half parsed, so the entry vanished from the history the model reads.
"""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

import pytest

from server.services.conversation import log as log_mod
from server.services.conversation.log import ConversationLog
from server.services.conversation.summarization.state import LogEntry, SummaryState
from server.services.conversation.summarization.working_memory_log import WorkingMemoryLog
from server.services.execution.log_store import ExecutionAgentLogStore
from server.utils.log_lines import split_log_lines


@pytest.fixture(autouse=True)
def _no_side_effects(monkeypatch: pytest.MonkeyPatch) -> None:
    """The conversation log also feeds the working memory and wakes the summariser: not what these tests are about."""

    class Memory:
        def append_entry(self, *args: object, **kwargs: object) -> None:
            return None

        def clear(self) -> None:
            return None

    monkeypatch.setattr(log_mod, "_resolve_working_memory_log", Memory)
    monkeypatch.setattr(ConversationLog, "_notify_summarization", lambda self: None)


SEPARATORS = ["\x0b", "\x0c", "\x1c", "\x1d", "\x1e", "\x85", " ", " "]


@pytest.mark.parametrize("separator", SEPARATORS, ids=[f"U+{ord(s):04X}" for s in SEPARATORS])
def test_the_conversation_log_keeps_a_message_with_a_separator(tmp_path: Path, separator: str) -> None:
    log = ConversationLog(tmp_path / "conversation.log")
    log.record_user_message("before")
    log.record_user_message(f"page one{separator}page two")
    log.record_user_message("after")

    texts = [payload for _tag, _attrs, payload in log.iter_records()]
    assert texts == ["before", f"page one{separator}page two", "after"]
    assert [m.content for m in log.to_chat_messages()] == texts


@pytest.mark.parametrize("separator", SEPARATORS, ids=[f"U+{ord(s):04X}" for s in SEPARATORS])
def test_the_execution_log_keeps_an_entry_with_a_separator(tmp_path: Path, separator: str) -> None:
    store = ExecutionAgentLogStore(tmp_path / "execution_agents")
    store.record_request("Agent", "find the invoice")
    store.record_tool_response("Agent", "gmail_search", f"body{separator}more body")
    store.record_agent_response("Agent", "found it")

    entries = list(store.iter_entries("Agent"))
    assert len(entries) == 3
    assert f"body{separator}more body" in entries[1][2]


@pytest.mark.parametrize("separator", SEPARATORS, ids=[f"U+{ord(s):04X}" for s in SEPARATORS])
def test_the_working_memory_keeps_a_summary_and_entries_with_a_separator(tmp_path: Path, separator: str) -> None:
    log = WorkingMemoryLog(tmp_path / "working_memory.log")
    summary = f"Timeline{separator}the user asked for the invoice"
    log.write_summary_state(
        SummaryState(
            summary_text=summary,
            last_index=99,
            updated_at=datetime(2026, 12, 7, tzinfo=UTC),
            unsummarized_entries=[LogEntry(tag="user_message", payload=f"a{separator}b", timestamp=None)],
        )
    )

    state = log.load_summary_state()
    assert state.summary_text == summary  # not the empty string: the summarised history is not lost
    assert state.last_index == 99
    assert [entry.payload for entry in state.unsummarized_entries] == [f"a{separator}b"]


def test_split_log_lines_splits_on_newline_only() -> None:
    assert split_log_lines("a\nb\n") == ["a", "b"]
    assert split_log_lines("a\n\nb") == ["a", "", "b"]  # an empty line in the middle stays
    assert split_log_lines("") == []
    assert split_log_lines("a b\x0cc\n") == ["a b\x0cc"]
