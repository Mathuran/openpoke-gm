"""Core memory: seeding, both sections, ops, caps, atomic save, audit log."""

from __future__ import annotations

import json

import pytest

from server.services.conversation.core_memory import CoreMemory, MemoryError


@pytest.fixture
def mem(tmp_path):
    return CoreMemory(tmp_path / "core_memory.md")


def test_identity_seeded_from_prompt(mem, tmp_path):
    assert "witty" in mem.get("identity")
    assert mem.get("user") == ""
    assert "## Identity" in (tmp_path / "core_memory.md").read_text()


def test_add_replace_remove_and_reload(mem, tmp_path):
    mem.update("user", "add", "Prefers lowercase texts", "user said so twice")
    mem.update("user", "add", "Lives in Toronto", "stated as fact")
    mem.update("user", "replace", "Toronto => Montreal", "user moved")
    mem.update("user", "remove", "- Prefers lowercase texts", "user changed mind")
    assert mem.get("user") == "- Lives in Montreal"
    again = CoreMemory(tmp_path / "core_memory.md")
    assert again.get("user") == "- Lives in Montreal"
    assert "witty" in again.get("identity")
    log = [json.loads(l) for l in (tmp_path / "core_memory.log").read_text().splitlines()]
    assert [e["op"] for e in log] == ["add", "add", "replace", "remove"]
    assert log[2]["reason"] == "user moved"


def test_identity_edit(mem):
    mem.update("identity", "add", "I push back on vague deadlines", "learned the user likes it")
    assert "vague deadlines" in mem.get("identity")


def test_caps(mem):
    with pytest.raises(MemoryError):
        mem.update("user", "add", "x" * 2100, "too big")
    with pytest.raises(MemoryError):
        mem.update("identity", "add", "y" * 1100, "too big")
    assert "x" * 50 not in mem.get("user")


@pytest.mark.parametrize(
    "args",
    [
        ("nope", "add", "t", "r"),
        ("user", "edit", "t", "r"),
        ("user", "add", "", "r"),
        ("user", "add", "t", ""),
        ("user", "replace", "no arrow", "r"),
        ("user", "remove", "missing", "r"),
    ],
)
def test_rejects_bad_edits(mem, args):
    with pytest.raises(MemoryError):
        mem.update(*args)


def test_no_temp_files_left(mem, tmp_path):
    mem.update("user", "add", "a", "b")
    assert [p.name for p in tmp_path.iterdir() if p.name.endswith(".tmp")] == []
