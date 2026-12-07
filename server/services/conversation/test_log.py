"""Conversation log: source and turn attributes round-trip; what the interaction agent sees does not change."""

import re

import pytest

from server.services.conversation import log as log_mod
from server.services.conversation.log import ConversationLog
from server.utils.turn_context import turn_scope


class FakeWorkingMemory:
    def __init__(self):
        self.entries = []

    def append_entry(self, tag, payload, timestamp=None):
        self.entries.append((tag, payload, timestamp))

    def clear(self):
        self.entries.clear()


@pytest.fixture
def log(tmp_path, monkeypatch):
    memory = FakeWorkingMemory()
    monkeypatch.setattr(log_mod, "_resolve_working_memory_log", lambda: memory)
    monkeypatch.setattr(ConversationLog, "_notify_summarization", lambda self: None)
    conv = ConversationLog(tmp_path / "conversation" / "poke_conversation.log")
    conv.memory = memory
    return conv


def test_source_is_written_as_an_attribute_and_round_trips(log):
    log.record_execution_message("[SUCCESS] Alice-invoices: replied", kind="execution")
    log.record_execution_message("Important email from Bob", kind="watcher")
    log.record_execution_message("no source given")

    lines = log._path.read_text().splitlines()
    assert re.match(r'<execution_message source="execution" at="\d+\.\d{6}" timestamp="[^"]+">', lines[0])
    assert re.match(r'<execution_message source="watcher" at="[\d.]+" timestamp="', lines[1])
    assert re.match(r'<execution_message at="[\d.]+" timestamp="', lines[2])

    records = list(log.iter_records())
    assert [attrs.get("source") for _, attrs, _ in records] == ["execution", "watcher", None]
    assert [payload for _, _, payload in records][1] == "Important email from Bob"
    # iter_entries keeps its 3-tuple shape for every existing caller.
    assert [(tag, payload) for tag, _, payload in log.iter_entries()] == [
        ("execution_message", "[SUCCESS] Alice-invoices: replied"),
        ("execution_message", "Important email from Bob"),
        ("execution_message", "no source given"),
    ]
    # The working memory log (summarizer input) gets the same entries as before.
    assert [(t, p) for t, p, _ in log.memory.entries] == [(t, p) for t, _, p in log.iter_entries()]


def test_turn_id_is_recorded_inside_a_turn_only(log):
    log.record_user_message("outside")
    with turn_scope("t_abc") as tid:
        log.record_user_message("inside")
        log.record_execution_message("result", kind="trigger")
    attrs = [a for _, a, _ in log.iter_records()]
    assert "turn" not in attrs[0]
    assert attrs[1]["turn"] == tid == "t_abc"
    assert attrs[2] == {**attrs[2], "turn": "t_abc", "source": "trigger"}


def test_legacy_lines_without_attributes_still_parse(log):
    log._path.parent.mkdir(parents=True, exist_ok=True)
    log._path.write_text(
        '<user_message timestamp="2026-12-01 09:00:00">hi &amp; hello</user_message>\n'
        '<agent_message timestamp="2026-12-01 09:00:05">[SUCCESS] A: done\\nline 2</agent_message>\n'
        "<poke_reply>no timestamp</poke_reply>\n"
        "garbage line\n"
    )
    assert list(log.iter_entries()) == [
        ("user_message", "2026-12-01 09:00:00", "hi & hello"),
        ("execution_message", "2026-12-01 09:00:05", "[SUCCESS] A: done\nline 2"),
        ("assistant_reply", "", "no timestamp"),
    ]
    assert [m.content for m in log.to_chat_messages()] == ["hi & hello", "no timestamp"]


def test_transcript_rendering_is_byte_identical_with_and_without_attributes(tmp_path, log, monkeypatch):
    with turn_scope():
        log.record_user_message("email <Sam> about Q4")
        log.record_execution_message('[SUCCESS] Sam-email: sent "Q4"', kind="execution")
        log.record_reply("Done & dusted")
        log.record_wait("waiting on agent")
    tagged = log.load_transcript()

    # The same entries written the old way (no source, no turn).
    legacy = ConversationLog(tmp_path / "legacy.log")
    stripped = re.sub(r' (source|turn|at)="[^"]*"', "", log._path.read_text())
    legacy._path.write_text(stripped)
    assert re.search(r" (source|turn|at)=", legacy._path.read_text()) is None
    assert legacy.load_transcript() == tagged
    assert re.search(r" (source|turn|at)=", tagged) is None
    assert tagged.splitlines()[1].startswith('<execution_message timestamp="')
