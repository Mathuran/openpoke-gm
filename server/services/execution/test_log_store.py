"""Execution agent logs: turn and time attributes round-trip; the agent's transcript is unchanged."""

import re

from server.services.execution.log_store import ExecutionAgentLogStore
from server.utils.turn_context import turn_scope


def test_turn_and_time_attributes_do_not_reach_the_transcript(tmp_path):
    store = ExecutionAgentLogStore(tmp_path)
    store.record_request("Alice-invoices", "Reply to Alice")
    with turn_scope("t_9"):
        store.record_action("Alice-invoices", 'Calling GMAIL_REPLY_TO_THREAD with: {"thread_id": "x"}')
        store.record_tool_response("Alice-invoices", "GMAIL_REPLY_TO_THREAD", '{"successful": true}')

    raw = (tmp_path / "alice-invoices.log").read_text()
    assert re.match(r'<agent_request at="\d+\.\d{6}" timestamp="', raw)
    assert '<agent_action turn="t_9" at="' in raw
    records = list(store.iter_records("Alice-invoices"))
    assert [a.get("turn") for _, a, _ in records] == [None, "t_9", "t_9"]

    legacy = ExecutionAgentLogStore(tmp_path / "legacy")
    (tmp_path / "legacy" / "alice-invoices.log").write_text(re.sub(r' (turn|at)="[^"]*"', "", raw))
    assert store.load_transcript("Alice-invoices") == legacy.load_transcript("Alice-invoices")
    assert list(store.iter_entries("Alice-invoices")) == list(legacy.iter_entries("Alice-invoices"))
    assert "turn=" not in store.load_transcript("Alice-invoices")
