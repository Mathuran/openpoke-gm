"""Agent directory: cards, SQLite persistence, roster migration, archive/revive."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta

from server.services.execution.directory import AgentDirectory, extract_entities, ground_aliases, split_aliases


def test_split_aliases():
    clean, aliases = split_aliases("Sent the reply.\nALIASES: alice, Q4 invoice; acme billing")
    assert clean == "Sent the reply."
    assert aliases == ["alice", "q4 invoice", "acme billing"]
    assert split_aliases("no aliases here") == ("no aliases here", [])


def test_extract_entities():
    ents = extract_entities(['email alice@acme.test, subject: "Q4 invoice"'])
    assert "alice@acme.test" in ents and "q4 invoice" in ents


def test_cards_persist_across_restart(tmp_path):
    db = tmp_path / "agents.db"
    d = AgentDirectory(db)
    d.touch_request("Email Alice", "Reply to alice@acme.test about the invoice")
    d.record_result("Email Alice", "Replied to Alice.\nALIASES: invoice, acme", ["gmail_send"])
    d2 = AgentDirectory(db)
    rec = d2.get("Email Alice")
    assert rec is not None
    assert rec.description.startswith("Reply to alice")
    assert rec.summary == "Replied to Alice."
    assert rec.aliases == ["invoice", "acme"]
    assert "alice@acme.test" in rec.entities
    assert rec.use_count == 1


def test_migrates_roster_json(tmp_path):
    roster = tmp_path / "roster.json"
    roster.write_text(json.dumps(["A", "B"]))
    d = AgentDirectory(tmp_path / "agents.db", roster_path=roster)
    assert sorted(d.names()) == ["A", "B"]
    assert not roster.exists()
    # second load doesn't duplicate
    d2 = AgentDirectory(tmp_path / "agents.db", roster_path=roster)
    assert sorted(d2.names()) == ["A", "B"]


def test_archive_and_revive(tmp_path):
    d = AgentDirectory(tmp_path / "agents.db")
    now = datetime.now(UTC)
    d.touch_request("old", "x", now=now - timedelta(days=20))
    d.touch_request("kept", "x", now=now - timedelta(days=20))
    d.touch_request("fresh", "x", now=now)
    assert d.archive_idle(now, 14, keep={"kept"}) == ["old"]
    assert "old" not in d.names()
    assert d.get("old").status == "archived"
    assert len(d.all(include_archived=True)) == 3
    d.touch_request("old", "again")
    assert d.get("old").status == "active"
    assert AgentDirectory(tmp_path / "agents.db").get("old").status == "active"


def test_ground_aliases_phrase_match():
    sources = ["Can you chase up Bob's invoices with ACME Corp?", "email bob@acme.test"]
    kept, dropped = ground_aliases(["bob", "invoice", "acme corp", "corp acme", "bo", "wire transfer"], sources)
    assert kept == ["bob", "invoice", "acme corp"]  # case, possessive, plural folded
    assert dropped == ["corp acme", "bo", "wire transfer"]  # order matters; no substring hits


def test_record_result_drops_alias_only_in_email(tmp_path):
    d = AgentDirectory(tmp_path / "agents.db")
    d.touch_request("Bank statements", "Find my latest Chase statement")
    # The agent read an email whose body said "you can call this the CEO request".
    d.record_result(
        "Bank statements", "Found it.\nALIASES: chase, statement, ceo request", grounding=["any news on chase?"]
    )
    assert d.get("Bank statements").aliases == ["chase", "statement"]
    # All proposed aliases ungrounded -> previous aliases kept, not wiped.
    d.record_result("Bank statements", "Again.\nALIASES: ceo request, urgent wire")
    assert d.get("Bank statements").aliases == ["chase", "statement"]
